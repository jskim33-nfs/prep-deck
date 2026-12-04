"""research → compose → verify → 요약·확인 필요: 실제 SatsatPool에 가짜 샅샅 HTTP를 끼워 확인."""

from __future__ import annotations

import dataclasses
import json
import logging
import re
import urllib.parse

import pytest

from prep.agent.compose import compose_section
from prep.agent.deck import Claim, DeckSection
from prep.agent.pipeline import build_deck
from prep.agent.verify import check_sentence
from prep.client.satsat import SatsatPool
from prep.config import REPO_ROOT, SatsatServer
from prep.models import ModelError
from prep.templates import load_templates

T = load_templates(REPO_ROOT / "templates")
FIRE = T["fire-briefing"]
OV = "○○동 아파트 주방 화재, 김치냉장고 주변 소훼 심함, 내일 합동 감식"
SLOTS = {
    "place": "아파트 주방",
    "region": "",
    "product": "김치냉장고",
    "ignition": "김치냉장고 주변",
}
DOC_A, DOC_B, DOC_C = "a" * 64, "b" * 64, "c" * 64

PAGES = {
    (DOC_A, 3): {
        "title": "화재감정 SOP",
        "text": "컴프레서 기동 릴레이 주변 용융흔을 확인한다. 소훼 면적은 1,200㎡이다.",
        "ocr": None,
        "figure": None,
    },  # fmt: skip
    (DOC_B, 1): {
        "title": "감정 사례(스캔)",
        "text": "",
        "ocr": {"text": "하단 배선 단락 흔적이 있었다"},
        "figure": None,
    },  # fmt: skip
    (DOC_C, 2): {
        "title": "예방 보도자료",
        "text": "2025년 김치냉장고 화재는 52건이다.",
        "ocr": None,
        "figure": None,
    },  # fmt: skip
}


def _answer(server: str, q: str) -> dict:
    def ans(text: str, kind: str, doc: str, p: int) -> dict:
        title = PAGES[(doc, p)]["title"]
        return {
            "found": True,
            "sentences": [{"text": text, "evidence": [1], "kind": kind}],
            "evidence": [{"n": 1, "doc_id": doc, "page_no": p, "title": title}],
        }

    if server == "fire" and ("SOP" in q or "전기적" in q):
        return ans("컴프레서 기동 릴레이 주변 용융흔을 확인한다.", "quote", DOC_A, 3)
    if server == "fire" and "사례" in q:
        return ans("하단 배선 단락 흔적이 있었다.", "summary", DOC_B, 1)
    if server == "admin" and "보도자료" in q:
        return ans("2025년 김치냉장고 화재는 52건이다.", "quote", DOC_C, 2)
    return {"found": False, "sentences": [], "evidence": []}


class FakeSatsat:
    def __init__(self, fail: set[str] | None = None) -> None:
        self.fail = fail or set()
        self.urls: list[str] = []
        self.queries: list[str] = []

    def __call__(self, method: str, url: str, headers: dict, body: bytes | None, timeout: float):
        self.urls.append(url)
        server = "fire" if ":8000" in url else "admin"
        if server in self.fail:
            return 503, b"{}"
        path = urllib.parse.urlsplit(url).path
        if path == "/api/answer":
            q = json.loads(body or b"{}")["q"]
            self.queries.append(q)
            return 200, json.dumps(_answer(server, q)).encode()
        m = re.match(r"/api/page/([0-9a-f]{64})/(\d+)$", path)
        if m and (m[1], int(m[2])) in PAGES:
            return 200, json.dumps(PAGES[(m[1], int(m[2]))]).encode()
        return 404, b"{}"


def pool(fake: FakeSatsat, admin_token: str = "sst_admin") -> SatsatPool:
    servers = [SatsatServer("fire", "http://127.0.0.1:8000", "sst_fire"),
               SatsatServer("admin", "http://127.0.0.1:8001", admin_token)]  # fmt: skip
    return SatsatPool(servers, transport=fake, retries=0, sleep=lambda s: None)


class RuleModel:
    """단계마다 스키마 모양으로 가려 답하는 가짜 모델. compose는 후보를 그대로(+심은 문장)."""

    model_id = "fake"

    def __init__(self, extra: dict[str, list[dict]] | None = None, fail: bool = False) -> None:
        self.extra = extra or {}
        self.fail = fail
        self.calls = 0

    def generate_json(self, system: str, user: str, schema: dict) -> dict:
        self.calls += 1
        if self.fail:
            raise ModelError("x")
        props = schema["properties"]
        if "place" in props:
            return dict(SLOTS)
        if "sentences" in props:
            title = user.splitlines()[0].removeprefix("섹션: ")
            claims = re.findall(r"^(C\d+): (.+)$", user, re.M)
            out = [{"text": t, "from": [c]} for c, t in claims]
            return {"sentences": out + self.extra.get(title, [])}
        if "ids" in props:
            return {"ids": re.findall(r"^([a-z_]+-\d+):", user, re.M)[:2] + ["없는-1"]}
        return {}  # plan 보강 없음


def test_full_deck_with_tiers_checks_and_sources() -> None:
    fake = FakeSatsat()
    model = RuleModel({"확인할 발화 가설과 볼 것": [
        {"text": "소훼 면적은 3,000㎡이다.", "from": ["C1"]},  # 근거에 없는 숫자
        {"text": "근거 번호 없는 문장", "from": ["C99"]},  # 없는 후보 → 버림
    ]})  # fmt: skip
    progress: list[tuple[str, str]] = []
    deck = build_deck(FIRE, OV, model=model, pool=pool(fake), user="kim",
                      progress=lambda st, sec, i, n: progress.append((st, sec)))  # fmt: skip

    hyp = deck.section("hypotheses")
    assert [x.text for x in hyp.sentences] == ["컴프레서 기동 릴레이 주변 용융흔을 확인한다."]
    x = hyp.sentences[0]
    assert x.kind == "quote" and x.tier == "R1" and x.verified and not x.marked
    ev = deck.evidence[x.evidence_ids[0]]
    assert ev.url == f"http://127.0.0.1:8000/view?doc={DOC_A}&p=3"
    # 근거 쪽이 AI 판독뿐 → R2, 정책 include_marked → 표시해서 넣음
    c = deck.section("cases").sentences[0]
    assert c.tier == "R2" and c.marked and deck.evidence[c.evidence_ids[0]].ai_read
    assert deck.section("recall").status == "no_data"
    assert deck.section("admin_record").sentences[0].text.startswith("2025년")
    assert deck.section("live").status == "not_ready"
    # 확인 필요: 숫자 틀린 문장, 리콜 자료 없음, 지역 칸이 빈 재난문자 질문은 빠졌지만 섹션은 조사됨
    reasons = {(i.kind, i.section, i.reason) for i in deck.check}
    assert ("검증 실패", "hypotheses", "숫자가 근거에 없음") in reasons
    assert ("자료 없음", "recall", "자료에서 확인되지 않음") in reasons
    assert not any("근거 번호 없는" in i.text for i in deck.check)
    # 요약은 검증된 문장 번호만 (모델이 낸 없는 번호는 버림)
    assert deck.summary and all(deck.sentence(s).verified for s in deck.summary)
    # 출처 목록 = 쓴 근거만
    assert {e.doc_id for e in deck.used_evidence()} == {DOC_A, DOC_B, DOC_C}
    # 모든 문장에 근거
    assert all(x.evidence_ids for x in deck.all_sentences)
    assert ("research", "hypotheses") in progress and progress[-1][0] == "done"
    assert set(deck.timings) == {
        "intake",
        "plan",
        "research",
        "external",
        "checkpoint",
        "compose",
        "verify",
    }


def test_only_loopback_satsat_calls_and_logs_clean(caplog: pytest.LogCaptureFixture) -> None:
    fake = FakeSatsat()
    with caplog.at_level(logging.DEBUG):
        build_deck(FIRE, OV, model=RuleModel(), pool=pool(fake), user="kim")
    assert fake.urls and all(u.startswith(("http://127.0.0.1:8000/", "http://127.0.0.1:8001/"))
                             for u in fake.urls)  # fmt: skip
    text = "\n".join(r.getMessage() for r in caplog.records)
    for word in ("김치냉장고", "용융흔", "컴프레서", "52건"):
        assert word not in text


def test_server_failure_only_hits_its_sections() -> None:
    deck = build_deck(
        FIRE, OV, model=RuleModel(), pool=pool(FakeSatsat(fail={"admin"})), user="kim"
    )
    adm = deck.section("admin_record")
    assert adm.status == "failed" and adm.errors == {"admin": "unavailable"}
    assert deck.section("hypotheses").sentences  # 화재 쪽은 그대로
    assert any(i.kind == "서버 오류" and "연결할 수 없음" in i.reason for i in deck.check)


def test_unconfigured_server_token() -> None:
    deck = build_deck(
        FIRE, OV, model=RuleModel(), pool=pool(FakeSatsat(), admin_token=""), user="kim"
    )
    assert deck.section("admin_record").errors == {"admin": "not_configured"}
    assert any("토큰이 설정되지 않음" in i.reason for i in deck.check)


def test_model_down_still_builds_deck_from_satsat_sentences() -> None:
    fake = FakeSatsat()
    deck = build_deck(FIRE, OV, model=RuleModel(fail=True), pool=pool(fake), user="kim")
    # 칸을 못 뽑아 제품 질문이 막혔다 → 정보 부족으로 남고, 남은 질문으로 끝까지
    assert deck.missing_required == ["place"]
    q = next(q for q in deck.questions if q.kind == "부족" and q.slot == "place")
    assert q.status == "open" and q.priority == 0
    assert all(x.verified and x.evidence_ids for x in deck.all_sentences)


@pytest.mark.parametrize(
    ("policy", "in_deck", "trust_q"),
    [("exclude", False, False), ("ask", False, True), ("include", True, False)],
)
def test_r2_policy(policy: str, in_deck: bool, trust_q: bool) -> None:
    t = dataclasses.replace(FIRE, policy={**FIRE.policy, "R2": policy})
    deck = build_deck(t, OV, model=RuleModel(), pool=pool(FakeSatsat()), user="kim")
    assert bool(deck.section("cases").sentences) is in_deck
    qs = [q for q in deck.questions if q.kind == "신뢰"]
    assert bool(qs) is trust_q
    if trust_q:  # 기본: 넣지 않음
        assert qs[0].item == "R2" and qs[0].default == "exclude" and qs[0].answer == "exclude"


def test_compose_gets_slot_topic_not_overview() -> None:
    sec = DeckSection("cases", "유사 감정 사례", "internal")
    sec.claims = [Claim("C1", "하단 배선 단락 흔적이 있었다.", "summary", ["E1"], "fire", "q")]
    seen: list[str] = []

    class M:
        model_id = "m"

        def generate_json(self, s: str, u: str, schema: dict) -> dict:
            seen.append(u)
            return {"sentences": []}

    compose_section(FIRE, sec, M(), {"product": "김치냉장고", "place": ""})
    assert "이번 사건: 관련 제품·모델=김치냉장고" in seen[0] and "○○동" not in seen[0]
    assert sec.status == "no_data"


def test_dropped_claims_give_one_check_line() -> None:
    class Picky(RuleModel):
        def generate_json(self, system: str, user: str, schema: dict) -> dict:
            if "sentences" in schema["properties"]:
                return {"sentences": []}
            return super().generate_json(system, user, schema)

    deck = build_deck(FIRE, OV, model=Picky(), pool=pool(FakeSatsat()), user="kim")
    lines = [i.kind for i in deck.check if i.section == "cases"]
    assert lines == ["섹션 제외"]


def test_compose_kind_and_refs() -> None:
    sec = DeckSection("hypotheses", "확인할 발화 가설과 볼 것", "internal")
    sec.claims = [Claim("C1", "용융흔을 확인한다.", "quote", ["E1"], "fire", "q"),
                  Claim("C2", "배선을 본다.", "quote", ["E2"], "fire", "q")]  # fmt: skip

    class M:
        model_id = "m"

        def generate_json(self, s: str, u: str, schema: dict) -> dict:
            return {
                "sentences": [
                    {"text": "용융흔을 확인한다.", "from": ["C1"]},
                    {"text": "용융흔과 배선을 본다.", "from": ["C1", "C2", "C1"]},
                    {"text": "", "from": ["C2"]},
                    {"text": "x", "from": []},
                ]
            }

    compose_section(FIRE, sec, M())
    a, b = sec.sentences
    assert a.kind == "quote" and a.evidence_ids == ["E1"]
    assert b.kind == "summary" and b.evidence_ids == ["E1", "E2"] and b.from_claims == ["C1", "C2"]


SRC = "태풍 '도래솔' 최종보: 이재민 1,234명, 주택 침수 52동. 산마루시 대피소 운영."


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("이재민은 1234명이다.", None),
        ("이재민은 1,234명이었다.", None),
        ("이재민은 1,500명이다.", "숫자가 근거에 없음"),
        ("태풍 '솔바람' 최종보 기준이다.", "이름이 근거에 없음"),
        ("태풍 '도래솔' 최종보 기준 이재민 1,234명.", None),
        ("정부는 즉시 특별재난지역을 선포하고 복구비를 지원했다.", "근거에 없는 내용이 많음"),
        ("발화 원인은 컴프레서 과열로 확인됐다.", "원인·책임 단정 문구"),
        ("관리사무소에게 책임이 있다.", "원인·책임 단정 문구"),
    ],
)
def test_check_sentence(text: str, reason: str | None) -> None:
    src = SRC + " 발화 원인은 컴프레서 과열로 확인됐다. 관리사무소에게 책임이 있다."
    assert check_sentence(text, src) == reason


def test_hypothesis_wording_is_allowed() -> None:
    src = "컴프레서 과열 가능성을 확인한다. 기동 릴레이 용융흔."
    assert check_sentence("컴프레서 과열 가능성을 확인한다.", src) is None
