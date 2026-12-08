"""외부 실시간 자료(질의형 뉴스 검색)와 외부 전송 통제 (SECURITY 4절·7절, PRD 완료 기준 5·6).

나가는 요청은 모두 가짜 transport로 가로채 검사한다 (실제 외부 연결 없음).
"""

from __future__ import annotations

import json
import logging
import socket
import urllib.parse
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from satsat.security.keys import InMemoryKeyProvider
from satsat.store.storage import Storage

from prep.agent.checkpoint import apply_answers
from prep.agent.external import consent_question, visible_external
from prep.agent.pipeline import Job, new_job, run_job
from prep.config import REPO_ROOT, ExternalKeys
from prep.deckstore import DeckStore
from prep.sources.http import ExternalError, ExternalHttp
from prep.sources.live import ExternalSources
from prep.sources.query import build_query
from prep.templates import load_templates
from test_deck_flow import FIRE, OV, SLOTS, FakeSatsat, RuleModel, pool

DIS = load_templates(REPO_ROOT / "templates")["disaster-meeting"]
KEYS = ExternalKeys(naver_id="id-x", naver_secret="secret-x")
NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
NEWS_MARK = "뉴스표식ZQ"  # 뉴스 결과에만 있는 글자 → LLM 입력에 나오면 안 됨


class FakeWeb:
    """외부 요청 가로채기: 나간 URL·머리글을 모두 남긴다."""

    def __init__(self, status: int = 200) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.status = status

    def __call__(self, url: str, headers: dict, timeout: float) -> tuple[int, bytes]:
        self.calls.append((url, dict(headers)))
        sent = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["query"][0]
        items = [
            {"title": f"<b>태풍</b> 북상 {NEWS_MARK}", "originallink": "https://news.example/a",
             "link": "https://n.news.example/a",
             "description": f"{sent} 설명 &quot;{NEWS_MARK}&quot;",
             "pubDate": "Fri, 04 Dec 2026 20:00:00 +0900"},
            {"title": "링크 없는 기사", "originallink": "javascript:alert(1)", "link": ""},
        ]  # fmt: skip
        return self.status, json.dumps({"items": items}).encode()

    @property
    def queries(self) -> list[str]:
        return [urllib.parse.parse_qs(urllib.parse.urlsplit(u).query)["query"][0]
                for u, _ in self.calls]  # fmt: skip


class DisModel(RuleModel):
    """재난 틀 칸 추출 + 모든 LLM 입력을 기록 (뉴스 결과가 들어가는지 검사)."""

    def __init__(self, slots: dict[str, str]) -> None:
        super().__init__()
        self.slots = slots
        self.inputs: list[str] = []

    def generate_json(self, system: str, user: str, schema: dict) -> dict:
        self.inputs.append(system + "\n" + user)
        if "disaster_kind" in schema["properties"]:
            return dict(self.slots)
        if "place" in schema["properties"]:
            return dict(self.slots)
        return super().generate_json(system, user, schema)


DIS_OV = "태풍 '도래솔'이 누리도 바다솔시 한울동 12-3 쪽으로 북상, 담당 010-1234-5678, 내일 회의"
DIS_SLOTS = {"disaster_name": "태풍 '도래솔'", "disaster_kind": "태풍",
             "region": "누리도 바다솔시 한울동 12-3", "stage": ""}  # fmt: skip


def _sources(web: FakeWeb, allow: tuple[str, ...] = ("naver_news",)) -> ExternalSources:
    return ExternalSources(allow, KEYS, transport=web, now=lambda: NOW)


def _run(t, ov, model, web, allow=("naver_news",), fake=None, **kw) -> Job:
    job = new_job(t, ov)
    run_job(job, t, model=model, pool=pool(fake or FakeSatsat()), user="kim",
            sources=_sources(web, allow), **kw)  # fmt: skip
    return job


# ───────── 질의어 ─────────


def test_query_uses_public_slots_only_and_scrubs() -> None:
    q = build_query(DIS, DIS_SLOTS | {"stage": "1단계"})
    assert (
        q == "태풍 '도래솔' 누리도 바다솔시"
    )  # 동·번지 빠짐, 대응 단계(공개 아님) 빠짐, 반복 낱말 하나
    q = build_query(FIRE, SLOTS | {"product": "김치냉장고 010-9999-8888", "ignition": "비밀부위"})
    assert q == "아파트 주방 김치냉장고 화재" and "비밀부위" not in q  # 공개 아닌 칸은 안 나감
    assert (
        build_query(FIRE, {"place": "", "region": "", "product": ""}) is None
    )  # 칸이 없으면 안 보냄


def test_http_allowlist_blocks_everything_else() -> None:
    web = FakeWeb()
    http = ExternalHttp({"naver_news"}, web)
    for src, url in [
        ("kma_warning", "https://apis.data.go.kr/x"),  # 허용 목록 밖 출처
        ("naver_news", "https://evil.example/search"),  # 출처의 호스트가 아님
        ("naver_news", "http://naverapihub.apigw.ntruss.com/search"),  # https 아님
        ("naver_news", "https://u:p@naverapihub.apigw.ntruss.com/"),
        ("unknown", "https://naverapihub.apigw.ntruss.com/"),
    ]:
        with pytest.raises(ExternalError, match="blocked"):
            http.get(src, url)
    assert web.calls == []
    assert ExternalSources(("naver_news",), ExternalKeys()).allowed == ()  # 키가 없으면 안 엶


# ───────── 재난 회의 (auto) ─────────


def test_auto_sends_public_words_and_never_internal_content(
    caplog: pytest.LogCaptureFixture,
) -> None:
    web, fake, model = FakeWeb(), FakeSatsat(), DisModel(DIS_SLOTS)
    with caplog.at_level(logging.DEBUG):
        job = _run(DIS, DIS_OV, model, web, fake=fake)
    deck = job.deck
    assert web.queries == ["태풍 '도래솔' 누리도 바다솔시"]
    sent = " ".join(u + json.dumps(h, ensure_ascii=False) for u, h in web.calls)
    sent = urllib.parse.unquote_plus(sent)
    # 개인정보 패턴·세부 주소·샅샅 결과·질의가 나가지 않음
    for bad in ("010-1234-5678", "한울동", "12-3", *fake.queries,
                *(c.text for s in deck.sections for c in s.claims)):  # fmt: skip
        assert bad not in sent
    # 결과는 받은 그대로 저장, 링크 없는(위험한) 항목은 버림
    assert [x.title for x in deck.external] == [f"<b>태풍</b> 북상 {NEWS_MARK}"]
    x = deck.external[0]
    assert x.tier == "R4" and x.expires_at == (NOW + timedelta(days=21)).isoformat()
    # 뉴스 결과는 어떤 LLM 입력에도 들어가지 않는다 (P-09)
    assert not any(NEWS_MARK in s for s in model.inputs)
    assert NEWS_MARK not in " ".join(x.text for x in deck.all_sentences)
    # R4 정책 ask → '넣을까요?' 질문, 기본은 넣지 않음
    q = next(q for q in deck.questions if q.kind == "신뢰" and q.item == "R4")
    assert q.default == "exclude" and visible_external(DIS, deck) == []
    stage, _ = apply_answers(DIS, deck, job.plan, {q.id: "include"}, None)
    assert stage is None and [x.id for x in visible_external(DIS, deck)] == ["X1"]
    # 앱 로그에 보낸 낱말 없음
    assert "도래솔" not in "\n".join(r.getMessage() for r in caplog.records)


def test_not_allowlisted_means_zero_requests() -> None:
    web = FakeWeb()
    job = _run(DIS, DIS_OV, DisModel(DIS_SLOTS), web, allow=())
    assert web.calls == [] and job.deck.external == [] and job.deck.external_queries == []


def test_external_error_goes_to_check() -> None:
    job = _run(DIS, DIS_OV, DisModel(DIS_SLOTS), FakeWeb(status=401))
    (eq,) = job.deck.external_queries
    assert eq.status == "error" and eq.error == "http"
    assert any(c.kind == "외부 자료 오류" for c in job.deck.check)


# ───────── 화재 감식 브리핑 (confirm) ─────────


def test_confirm_template_sends_nothing_without_consent() -> None:
    web, model = FakeWeb(), RuleModel()
    audit: list[tuple[str, str]] = []
    job = _run(FIRE, OV, model, web, on_query=lambda s, t: audit.append((s, t)))
    deck = job.deck
    assert web.calls == [] and audit == []  # 확인 없이 외부 질의 0건
    q = consent_question(deck, "naver_news")
    assert q is not None and q.default == "no" and q.answer == "no"
    assert "아파트 주방 김치냉장고 화재" in q.prompt  # 보낼 낱말을 보여 준다
    assert deck.external_queries[0].status == "pending"
    # '묻지 말고 진행'이어도 보내지 않는다
    job2 = new_job(FIRE, OV, ask=False)
    run_job(job2, FIRE, model=RuleModel(), pool=pool(FakeSatsat()), user="kim",
            sources=_sources(web))  # fmt: skip
    assert web.calls == [] and consent_question(job2.deck, "naver_news").status == "defaulted"

    # 허락하면 그때 보내고, 결과를 넣는다(허락 = 포함)
    stage, job.plan = apply_answers(FIRE, deck, job.plan, {q.id: "send"}, model)
    assert stage == "external"
    job.stage = stage
    run_job(job, FIRE, model=model, pool=pool(FakeSatsat()), user="kim", sources=_sources(web),
            on_query=lambda s, t: audit.append((s, t)))  # fmt: skip
    assert web.queries == ["아파트 주방 김치냉장고 화재"]
    assert audit == [("naver_news", "아파트 주방 김치냉장고 화재")]
    assert len(visible_external(FIRE, deck)) == 1
    # 다시 만들어도 같은 낱말을 또 보내지 않는다
    job.stage = "external"
    run_job(job, FIRE, model=model, pool=pool(FakeSatsat()), user="kim", sources=_sources(web))
    assert len(web.calls) == 1


def test_declining_hides_results() -> None:
    web = FakeWeb()
    job = _run(FIRE, OV, RuleModel(), web)
    q = consent_question(job.deck, "naver_news")
    stage, _ = apply_answers(FIRE, job.deck, job.plan, {q.id: "no"}, None)
    assert stage is None and job.deck.external_queries[0].status == "declined"
    assert web.calls == []


# ───────── 보관 기간 (네이버 21일, P-09) ─────────


def test_news_results_deleted_after_21_days_but_deck_kept(tmp_path: Path) -> None:
    clock = {"now": NOW}
    store = DeckStore(Storage(tmp_path / "d", InMemoryKeyProvider()), now=lambda: clock["now"])
    job = _run(DIS, DIS_OV, DisModel(DIS_SLOTS), FakeWeb())
    did = store.create("kim", job)
    store.save(did, job)
    clock["now"] = NOW + timedelta(days=20)
    store.purge_expired()
    assert len(store.get(did, "kim").deck.external) == 1
    clock["now"] = NOW + timedelta(days=21, seconds=1)
    store.purge_expired()
    left = store.get(did, "kim").deck
    assert left.external == [] and left.external_queries[0].purged
    assert left.external_queries[0].text  # 보낸 낱말 기록은 덱과 함께 남음
    store.close()
    raw = b"".join(p.read_bytes() for p in (tmp_path / "d").rglob("*") if p.is_file())
    assert NEWS_MARK.encode() not in raw  # 디스크 평문 없음


# ───────── 소켓 수준: 외부 출처가 꺼지면 연결 0건 ─────────


def test_no_external_socket_when_sources_off(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[object] = []
    real = socket.socket.connect

    def spy(self: socket.socket, addr: object) -> object:
        opened.append(addr)
        return real(self, addr)

    monkeypatch.setattr(socket.socket, "connect", spy)
    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: opened.append(a) or 1 / 0)
    # 실제 urllib transport를 쓰되 허용 목록이 비어 있음
    src = ExternalSources((), KEYS)
    for t, model in ((DIS, DisModel(DIS_SLOTS)), (FIRE, RuleModel())):
        job = new_job(t, DIS_OV if t is DIS else OV)
        run_job(job, t, model=model, pool=pool(FakeSatsat()), user="kim", sources=src)
    assert opened == []


# ───────── 웹: 허락 카드 → 보내기 → 감사 로그 · 실시간 구획 ─────────


def test_web_consent_card_audit_and_live_view(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient
    from satsat.security import auth

    from prep.config import Settings
    from prep.web.app import PrepContext, create_app
    from prep.web.runner import DeckRunner
    from test_web import PW, H

    storage = Storage(tmp_path / "data", InMemoryKeyProvider(), require_encrypted_workdir=False)
    templates = load_templates(REPO_ROOT / "templates")
    store = DeckStore(storage)
    conn = storage.connect()
    web = FakeWeb()

    def audit(user: str, action: str, target: str) -> None:
        auth.audit(conn, user, action, target, "server")

    runner = DeckRunner(store, templates, model_factory=RuleModel, pool=pool(FakeSatsat()),
                        sources=_sources(web), audit=audit)  # fmt: skip
    ctx = PrepContext(Settings(data_dir=tmp_path / "data"), conn, store, templates, runner,
                      start_worker=False)  # fmt: skip
    auth.ensure_schema(conn)
    auth.add_user(conn, "kim", PW)
    c = TestClient(create_app(ctx), base_url="https://testserver")
    c.post("/api/login", json={"username": "kim", "password": PW}, headers=H)
    did = c.post("/api/decks", json={"template": "fire-briefing", "overview": OV},
                 headers=H).json()["id"]  # fmt: skip
    runner.run_one(did, "kim")

    d = c.get(f"/api/decks/{did}").json()
    q = next(q for q in d["questions"] if q["kind"] == "외부")
    assert (
        q["status"] == "open"
        and q["default"] == "no"
        and q["section"] == "외부 공개 자료(리콜·뉴스)"
    )
    assert d["live"]["queries"][0]["status"] == "pending" and d["live"]["items"] == []
    assert web.calls == []

    c.post(f"/api/decks/{did}/answers", json={"answers": {q["id"]: "send"}}, headers=H)
    runner.run_one(did, "kim")
    d = c.get(f"/api/decks/{did}").json()
    live = d["live"]
    assert live["queries"][0]["status"] == "sent" and live["queries"][0]["count"] == 1
    (item,) = live["items"]
    assert item["tier"] == "R4" and item["source"] == "네이버 뉴스 검색 결과"
    assert item["url"] == "https://news.example/a" and item["fetched_at"]
    assert any(h["text"] == "외부 검색: 보냄" for h in d["history"])
    rows = conn.execute("SELECT username, action, target FROM audit_log "
                        "WHERE action='external_query'").fetchall()  # fmt: skip
    assert rows == [("kim", "external_query", f"{did}:naver_news:아파트 주방 김치냉장고 화재")]
    store.close()
