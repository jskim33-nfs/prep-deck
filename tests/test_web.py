"""웹: 로그인 없이 0건 · CSRF · 만든 사람만 · 덱 만들기 → 진행(SSE) → 덱 보기."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from satsat.security import auth
from satsat.security.keys import InMemoryKeyProvider
from satsat.store.storage import Storage

from prep.config import REPO_ROOT, Settings
from prep.deckstore import DeckStore
from prep.templates import load_templates
from prep.web.app import PrepContext, create_app, split_templates
from prep.web.runner import DeckRunner
from test_deck_flow import OV, FakeSatsat, RuleModel, pool

PW = "correct-horse-battery-9"
H = {"X-Prep": "1"}


@pytest.fixture
def ctx(tmp_path: Path):
    storage = Storage(tmp_path / "data", InMemoryKeyProvider(), require_encrypted_workdir=False)
    settings = Settings(data_dir=tmp_path / "data")
    templates = load_templates(REPO_ROOT / "templates")
    store = DeckStore(storage)
    runner = DeckRunner(store, templates, model_factory=RuleModel, pool=pool(FakeSatsat()))
    c = PrepContext(settings, storage.connect(), store, templates, runner, start_worker=False)
    auth.ensure_schema(c.conn)
    for name in ("kim", "lee"):
        auth.add_user(c.conn, name, PW)
    yield c
    store.close()


def client(ctx: PrepContext, user: str | None = None) -> TestClient:
    c = TestClient(create_app(ctx), base_url="https://testserver")
    if user:
        r = c.post("/api/login", json={"username": user, "password": PW}, headers=H)
        assert r.status_code == 200
    return c


def make_deck(ctx: PrepContext, c: TestClient, user: str = "kim") -> str:
    r = c.post("/api/decks", json={"template": "fire-briefing", "overview": OV}, headers=H)
    assert r.status_code == 200, r.text
    did = r.json()["id"]
    ctx.runner.run_one(did, user)  # 일꾼 대신 바로 실행
    return did


def test_every_route_needs_login(ctx: PrepContext) -> None:
    anon = client(ctx)
    did = make_deck(ctx, client(ctx, "kim"))
    for path in ("/api/me", "/api/decks", f"/api/decks/{did}", f"/api/decks/{did}/events"):
        assert anon.get(path).status_code == 401, path
    assert anon.delete(f"/api/decks/{did}", headers=H).status_code == 401
    assert anon.post("/api/decks", json={"template": "fire-briefing", "overview": OV},
                     headers=H).status_code == 401  # fmt: skip
    for path in ("/", f"/deck?id={did}"):
        r = anon.get(path, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/login"
    # 등록되지 않은 경로도 막힌다 (기본 거부)
    assert anon.get("/api/whatever").status_code == 401
    assert anon.get("/login").status_code == 200
    assert anon.get("/static/app.css").status_code == 200


def test_csrf_header_required(ctx: PrepContext) -> None:
    c = client(ctx, "kim")
    r = c.post("/api/decks", json={"template": "fire-briefing", "overview": OV})
    assert r.status_code == 403
    r = c.post("/api/login", json={"username": "kim", "password": PW})
    assert r.status_code == 403


def test_cookie_flags_and_security_headers(ctx: PrepContext) -> None:
    c = TestClient(create_app(ctx), base_url="https://testserver")
    r = c.post("/api/login", json={"username": "kim", "password": PW}, headers=H)
    cookie = r.headers["set-cookie"].lower()
    for flag in ("httponly", "secure", "samesite=strict"):
        assert flag in cookie
    r = c.get("/api/me")
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["cache-control"] == "no-store"
    assert c.get("/docs").status_code in (401, 404) and c.get("/openapi.json").status_code in (
        401,
        404,
    )


def test_create_and_view_deck(ctx: PrepContext) -> None:
    c = client(ctx, "kim")
    me = c.get("/api/me").json()
    assert {t["name"] for t in me["templates"]} == {"fire-briefing", "disaster-meeting"}
    did = make_deck(ctx, c)
    d = c.get(f"/api/decks/{did}").json()
    assert d["status"] == "done" and d["overview"] == OV and d["created_at"]
    sents = [x for s in d["sections"] for x in s["sentences"]]
    assert sents and all(x["evidence"] for x in sents)
    nums = {e["id"]: e["n"] for e in d["evidence"]}
    assert sorted(nums.values()) == list(range(1, len(nums) + 1))
    assert all(e["url"].startswith("http://127.0.0.1:") for e in d["evidence"])
    assert "claims" not in json.dumps(d)  # 샅샅 후보 원문은 화면에 보내지 않음
    assert d["summary"] and any(c["kind"] == "자료 없음" for c in d["check"])
    lst = c.get("/api/decks").json()["decks"]
    assert [x["id"] for x in lst] == [did] and lst[0]["status"] == "done"
    # 끝난 덱의 진행 스트림은 done 하나로 닫힌다
    ev = c.get(f"/api/decks/{did}/events")
    assert ev.headers["content-type"].startswith("text/event-stream")
    assert '"stage": "done"' in ev.text


def test_progress_events_stream_until_done(ctx: PrepContext) -> None:
    c = client(ctx, "kim")
    did = make_deck(ctx, c)
    events, finished = ctx.runner.events_since(did, 0, 0.1)
    stages = [e["stage"] for e in events]
    assert stages[0] == "queued" and stages[-1] == "done" and finished
    assert "research" in stages and "compose" in stages
    research = [e for e in events if e["stage"] == "research" and e["section"]]
    assert research and research[0]["section"] == "확인할 발화 가설과 볼 것"  # 틀 제목만
    assert all(set(e) <= {"stage", "section", "i", "n", "waiting"} for e in events)
    # 다시 만들기(질문 답)는 진행 기록을 새로 시작 — 지난번 done이 남아 화면이 곧바로 끝난 줄
    # 알고 되풀이해 불러오다 멈춘 적이 있다
    ctx.runner.submit(did, "kim")
    events, finished = ctx.runner.events_since(did, 0, 0.01)
    assert [e["stage"] for e in events] == ["queued"] and not finished


def test_other_user_gets_404(ctx: PrepContext) -> None:
    did = make_deck(ctx, client(ctx, "kim"))
    lee = client(ctx, "lee")
    assert lee.get(f"/api/decks/{did}").status_code == 404
    assert lee.get(f"/api/decks/{did}/events").status_code == 404
    assert lee.delete(f"/api/decks/{did}", headers=H).status_code == 404
    assert lee.get("/api/decks").json()["decks"] == []
    kim = client(ctx, "kim")
    assert kim.get(f"/api/decks/{did}").status_code == 200
    assert kim.delete(f"/api/decks/{did}", headers=H).status_code == 200
    assert kim.get(f"/api/decks/{did}").status_code == 404


@pytest.mark.parametrize("bad", ["x", "../../etc", "A" * 32, "0" * 33])
def test_bad_deck_id(ctx: PrepContext, bad: str) -> None:
    assert client(ctx, "kim").get(f"/api/decks/{bad}").status_code == 404


def test_input_validation_and_rate_limit(ctx: PrepContext) -> None:
    c = client(ctx, "kim")
    assert (
        c.post("/api/decks", json={"template": "nope", "overview": OV}, headers=H).status_code
        == 400
    )
    assert c.post("/api/decks", json={"template": "fire-briefing", "overview": "ab"},
                  headers=H).status_code == 422  # fmt: skip
    assert c.post("/api/decks", json={"template": "fire-briefing", "overview": "가" * 1001},
                  headers=H).status_code == 422  # fmt: skip
    codes = [c.post("/api/decks", json={"template": "fire-briefing", "overview": OV},
                    headers=H).status_code for _ in range(6)]  # fmt: skip
    assert codes[-1] == 429


def test_failed_deck_is_marked(ctx: PrepContext) -> None:
    c = client(ctx, "kim")
    r = c.post("/api/decks", json={"template": "fire-briefing", "overview": OV}, headers=H)
    did = r.json()["id"]
    ctx.runner.templates = {}  # 틀이 사라진 경우
    ctx.runner.run_one(did, "kim")
    assert c.get(f"/api/decks/{did}").json()["status"] == "failed"


def test_audit_and_logs_have_ids_not_content(
    ctx: PrepContext, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        did = make_deck(ctx, client(ctx, "kim"))
    rows = ctx.conn.execute(
        "SELECT action, target FROM audit_log WHERE action LIKE 'deck%'"
    ).fetchall()
    assert rows == [("deck_create", did)]
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "김치냉장고" not in text and "용융흔" not in text


def test_static_pages_have_no_external_resources() -> None:
    static = REPO_ROOT / "src" / "prep" / "web" / "static"
    for f in static.iterdir():
        text = f.read_text(encoding="utf-8")
        assert (
            "http://" not in text.replace("http://www.w3.org/2000/svg", "")
            and "https://" not in text
        ), f.name
        if f.suffix == ".js":
            assert "innerHTML" not in text, f.name  # 자료 글은 textContent로만


class NoProduct(RuleModel):
    def generate_json(self, system: str, user: str, schema: dict) -> dict:
        if "place" in schema["properties"]:
            from test_deck_flow import SLOTS

            return {**SLOTS, "product": ""}
        return super().generate_json(system, user, schema)


def test_question_cards_answer_and_all_default(ctx: PrepContext) -> None:
    ctx.runner.model_factory = NoProduct
    c = client(ctx, "kim")
    did = make_deck(ctx, c)
    d = c.get(f"/api/decks/{did}").json()
    q = next(q for q in d["questions"] if q["kind"] == "부족")
    assert q["status"] == "open" and q["free_text"] and d["ask"] is True
    # 다른 사람은 답할 수 없다
    lee = client(ctx, "lee")
    r = lee.post(f"/api/decks/{did}/answers", json={"answers": {q["id"]: "x"}}, headers=H)
    assert r.status_code == 404
    # 답 → 일꾼이 다시 만든다
    r = c.post(f"/api/decks/{did}/answers", json={"answers": {q["id"]: "김치냉장고"}}, headers=H)
    assert r.status_code == 200 and c.get(f"/api/decks/{did}").json()["status"] == "running"
    ctx.runner.run_one(did, "kim")
    d = c.get(f"/api/decks/{did}").json()
    assert d["status"] == "done"
    q2 = next(x for x in d["questions"] if x["id"] == q["id"])
    assert q2["status"] == "answered" and q2["answer"] == "김치냉장고"
    assert any(h["by"] == "사용자 선택" and "김치냉장고" in h["text"] for h in d["history"])
    recall = next(s for s in d["sections"] if s["key"] == "recall")
    assert recall["status"] != "blocked"
    rows = ctx.conn.execute(
        "SELECT target FROM audit_log WHERE action='answer_question'"
    ).fetchall()
    assert rows == [(f"{did}:부족",)]  # 답 내용은 남기지 않음
    # 남은 질문(지역)은 모두 기본값으로 → 그다음엔 답할 질문이 없어 400
    r = c.post(f"/api/decks/{did}/answers", json={"all_default": True}, headers=H)
    assert r.status_code == 200
    ctx.runner.run_one(did, "kim")
    r = c.post(f"/api/decks/{did}/answers", json={"all_default": True}, headers=H)
    assert r.status_code == 400


def test_no_ask_mode_puts_questions_in_check(ctx: PrepContext) -> None:
    ctx.runner.model_factory = NoProduct
    c = client(ctx, "kim")
    r = c.post("/api/decks", json={"template": "fire-briefing", "overview": OV, "ask": False},
               headers=H)  # fmt: skip
    did = r.json()["id"]
    ctx.runner.run_one(did, "kim")
    d = c.get(f"/api/decks/{did}").json()
    assert d["ask"] is False and d["questions"]
    assert all(q["status"] == "defaulted" for q in d["questions"])
    assert any(x["kind"] == "기본값 적용" for x in d["check"])


def test_all_default_closes_open_questions(ctx: PrepContext) -> None:
    ctx.runner.model_factory = NoProduct
    c = client(ctx, "kim")
    did = make_deck(ctx, c)
    r = c.post(f"/api/decks/{did}/answers", json={"all_default": True}, headers=H)
    assert r.status_code == 200
    ctx.runner.run_one(did, "kim")
    d = c.get(f"/api/decks/{did}").json()
    assert all(q["status"] == "defaulted" for q in d["questions"])
    assert any(x["kind"] == "기본값 적용" for x in d["check"])


class FigSatsat(FakeSatsat):
    """가짜 샅샅 + 근거 쪽 하나에 그림(설명·이미지)."""

    def __call__(self, method: str, url: str, headers: dict, body: bytes | None, timeout: float):
        import io
        import json as _json
        import urllib.parse as _up

        from PIL import Image

        from test_deck_flow import DOC_A, PAGES

        path = _up.urlsplit(url).path
        if path == f"/api/page/{DOC_A}/3":
            self.urls.append(url)
            page = PAGES[(DOC_A, 3)] | {"figure": "컴프레서 기동 릴레이 용융흔 사진",
                                         "image": "/img/figA0001"}  # fmt: skip
            return 200, _json.dumps(page).encode()
        if path == "/img/figA0001":
            self.urls.append(url)
            buf = io.BytesIO()
            Image.new("RGB", (40, 30), "red").save(buf, format="WEBP")
            return 200, buf.getvalue()
        return super().__call__(method, url, headers, body, timeout)


def test_deck_view_shows_chosen_figures(ctx: PrepContext) -> None:
    """참고 그림(P-37): 덱을 만들 때 골라 두고 화면에서 본다.
    만든 사람만, 문장을 빼면 그림도 빠짐."""
    ctx.runner.pool = pool(FigSatsat())
    c = client(ctx, "kim")
    did = make_deck(ctx, c)
    d = c.get(f"/api/decks/{did}").json()
    assert d["heading"].endswith("화재 감식 준비 자료") and d["heading"] != d["overview"]
    figs = {s["key"]: s["figures"] for s in d["sections"] if s["figures"]}
    assert len(figs) == 1
    ((key, [fig]),) = figs.items()
    eid = fig["id"]
    assert fig["n"] and fig["page"] == 3 and fig["title"] == "화재감정 SOP"
    r = c.get(f"/api/decks/{did}/figure/{eid}")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert r.content.startswith(b"\x89PNG") and "no-store" in r.headers["cache-control"]
    # 다른 사람·로그인 안 함·고르지 않은 근거·이상한 id
    assert client(ctx, "lee").get(f"/api/decks/{did}/figure/{eid}").status_code == 404
    assert client(ctx).get(f"/api/decks/{did}/figure/{eid}").status_code == 401
    assert c.get(f"/api/decks/{did}/figure/E999").status_code == 404
    assert c.get(f"/api/decks/{did}/figure/x1").status_code == 404
    # 그 근거를 쓴 문장을 빼면 그림도 화면에서 빠진다
    sec = next(s for s in d["sections"] if s["key"] == key)
    gone = [x["id"] for x in sec["sentences"] if eid in x["evidence"]]
    r = c.post(f"/api/decks/{did}/edit", json={"section": key, "remove": gone}, headers=H)
    assert r.status_code == 200, r.text
    d = c.get(f"/api/decks/{did}").json()
    assert not any(s["figures"] for s in d["sections"])
    assert c.get(f"/api/decks/{did}/figure/{eid}").status_code == 404


def test_satsat_off_hides_fire_template_and_old_decks(ctx: PrepContext, tmp_path: Path) -> None:
    """PREP_SATSAT_OFF=fire (공개 주소에서 화재 자료 막기): 화재 틀은 목록·새 덱에서 빠지고,
    이미 만든 화재 덱도 보기·진행·내려받기·그림·답·다듬기·다시 만들기가 모두 404."""
    c = client(ctx, "kim")
    did = make_deck(ctx, c)
    off = Settings(data_dir=tmp_path / "data", satsat_off=("fire",))
    ctx.templates, ctx.disabled = split_templates(off)
    c = client(ctx, "kim")
    me = c.get("/api/me").json()
    assert [t["name"] for t in me["templates"]] == ["disaster-meeting"]
    # 꺼 둔 틀은 이름과 '보안상 비활성화' 문구만 (고를 수 없음)
    [d] = me["disabled_templates"]
    assert d["name"] == "fire-briefing" and "보안상" in d["notice"] and "description" not in d
    assert did not in {d["id"] for d in c.get("/api/decks").json()["decks"]}
    r = c.post("/api/decks", json={"template": "fire-briefing", "overview": OV}, headers=H)
    assert r.status_code == 403 and "보안상" in r.json()["detail"]
    for path in (f"/api/decks/{did}", f"/api/decks/{did}/events",
                 f"/api/decks/{did}/export/hwpx", f"/api/decks/{did}/figure/E1"):  # fmt: skip
        assert c.get(path).status_code == 404, path
    posts = {"answers": {"all_default": True}, "edit": {"section": "summary", "remove": []},
             "rebuild": {"section": "summary"}}  # fmt: skip
    for name, body in posts.items():
        assert c.post(f"/api/decks/{did}/{name}", json=body, headers=H).status_code == 404, name
    # 지운 것은 아님 — 설정을 되돌리면 다시 열린다
    ctx.templates, ctx.disabled = load_templates(REPO_ROOT / "templates"), {}
    assert client(ctx, "kim").get(f"/api/decks/{did}").status_code == 200
