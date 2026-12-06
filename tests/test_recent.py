"""'현재 상황'에 지난 사건 보고를 쓰지 않기 (틀 섹션 recent_days + 샅샅 문서 날짜, 샅샅 D-46).

같은 지역 지난 사건 보고(예: 1년 전 누출 최종보)를 이번 사건 일처럼 쓰면 회의에서 틀린 사실이
된다. 최근 N일보다 오래된 문서만 근거인 문장은 후보에서 빼고, 섹션이 비면 이유를 알린다.
"""

from __future__ import annotations

import json
import urllib.parse
from datetime import date

import pytest

from prep.agent.deck import DeckSection, deck_from_dict, deck_to_dict, no_data_reason
from prep.agent.plan import Plan, SectionPlan, SubQuery, plan_from_dict, plan_to_dict
from prep.agent.research import EvidenceRegistry, period_end, research_section
from prep.client.satsat import SatsatPool, SatsatServer, _date
from prep.config import REPO_ROOT
from prep.templates import TemplateError, load_templates

TODAY = date(2026, 12, 6)
OLD, NEW, MONTH, NODATE = "a" * 64, "b" * 64, "c" * 64, "d" * 64


class DatedSatsat:
    """답변 근거마다 샅샅 문서 날짜를 붙여 주는 가짜 샅샅."""

    def __init__(self, sentences: list[tuple[str, list[int]]], evidence: list[dict]) -> None:
        self.sentences, self.evidence = sentences, evidence

    def __call__(self, method: str, url: str, headers: dict, body: bytes | None, timeout: float):
        if urllib.parse.urlsplit(url).path != "/api/answer":
            return 404, b"{}"
        q = json.loads(body or b"{}")["q"]
        sents = [{"text": t, "evidence": ev, "kind": "quote"} for t, ev in self.sentences]
        return 200, json.dumps({"query": q, "found": True, "sentences": sents,
                                "evidence": self.evidence}).encode()  # fmt: skip


def _ev(n: int, doc: str, title: str, doc_date: object) -> dict:
    return {"n": n, "doc_id": doc, "page_no": 1, "title": title, "doc_date": doc_date}


EVIDENCE = [
    _ev(1, OLD, "지난 사건 상황보고(최종보)", "2025-11-05"),
    _ev(2, NEW, "이번 사건 상황보고(1보)", "2026-12-05"),
    _ev(3, MONTH, "이번 달 집계", "2026-11"),  # 월까지만 → 그달 말일로 봄 → 14일 안
    _ev(4, NODATE, "날짜 없는 스캔", None),  # 모르면 기간 밖으로 (P-32)
]
SENTENCES = [
    ("지난 사건 누출량은 820kg이었다.", [1]),
    ("이번 사건은 1보 기준 접수 중이다.", [2]),
    ("주민 대피는 두 보고 모두에 있다.", [1, 2]),  # 섞이면 지금 근거만 남김
    ("이번 달 집계는 진행 중이다.", [3]),
    ("스캔 문서 내용이다.", [4]),
]


def _pool(fake: DatedSatsat) -> SatsatPool:
    srv = [SatsatServer("admin", "http://127.0.0.1:8001", "sst_admin")]
    return SatsatPool(srv, transport=fake, retries=0, sleep=lambda s: None)


def _plan(days: int) -> SectionPlan:
    q = [SubQuery("가람특별시 화학물질 누출 상황보고", "template")]
    return SectionPlan("current", "현재 상황(내부 보고)", "internal", ("admin",), q, [], days)


def test_old_documents_dropped_only_in_recent_sections() -> None:
    pool = _pool(DatedSatsat(SENTENCES, EVIDENCE))
    reg = EvidenceRegistry(pool)
    sec = research_section(_plan(14), pool, reg, user="kim", today=TODAY)
    texts = [c.text for c in sec.claims]
    assert "지난 사건 누출량은 820kg이었다." not in texts
    assert texts == [t for t, _ in SENTENCES[1:4]]
    mixed = next(c for c in sec.claims if c.text.startswith("주민 대피"))
    assert [reg.items[e].doc_id for e in mixed.evidence_ids] == [NEW]  # 지난 근거는 떼어 냄
    assert sec.stale == 2 and sec.recent_days == 14 and sec.status == "ok"
    # 뺀 문장은 버리지 않고 섹션에 남긴다(화면 '기간 밖 자료', P-31) — 덱 문장·출처 목록은 아님
    st, scan = sec.stale_claims
    assert st.text == "지난 사건 누출량은 820kg이었다."
    assert scan.text == "스캔 문서 내용이다."  # 날짜 모르는 문서도 '현재'에 넣지 않고 접어 둠
    assert [reg.items[e].doc_id for e in st.evidence_ids] == [OLD]
    assert {e.doc_id: e.doc_date for e in reg.items.values()}[NEW] == "2026-12-05"

    # recent_days 없는 섹션(과거 대응 등)은 날짜를 따지지 않는다
    pool = _pool(DatedSatsat(SENTENCES, EVIDENCE))
    sec = research_section(_plan(0), pool, EvidenceRegistry(pool), user="kim", today=TODAY)
    assert len(sec.claims) == len(SENTENCES) and sec.stale == 0


def test_only_old_reports_leave_section_empty_with_reason() -> None:
    pool = _pool(DatedSatsat(SENTENCES[:1], EVIDENCE[:1]))
    calls: list[str] = []

    def rephrase(title: str, q: str) -> str:
        calls.append(q)
        return q + " 다른 말"

    sec = research_section(_plan(14), pool, EvidenceRegistry(pool), user="kim", today=TODAY,
                           rephrase=rephrase)  # fmt: skip
    assert sec.claims == [] and sec.status == "no_data" and sec.stale == 1
    assert calls == []  # 지난 자료만 있는 것 — 바꿔 물어도 지금 자료가 나오지 않는다
    why = no_data_reason(sec)
    assert "최근 14일 안 내부 보고 없음" in why and "지난 사건 보고 1건" in why
    assert no_data_reason(DeckSection("x", "x", "internal")) == "자료에서 확인되지 않음"


def test_period_end_and_date_field() -> None:
    assert period_end("2025-11-05") == date(2025, 11, 5)
    assert period_end("2026-11") == date(2026, 11, 30)
    assert period_end("2026-12") == date(2026, 12, 31)
    assert period_end("2025") == date(2025, 12, 31)
    assert period_end("") is None and period_end("2025-02-30") is None
    # 샅샅 응답의 날짜는 모양이 맞을 때만
    assert _date("2025-11-05") == "2025-11-05" and _date("2025") == "2025"
    assert _date(None) == "" and _date("어제") == "" and _date(20251105) == ""


def test_template_recent_days_rules(tmp_path) -> None:
    t = load_templates(REPO_ROOT / "templates")["disaster-meeting"]
    assert t.section("current").recent_days == 14
    assert t.section("past").recent_days == 0  # 지난 사건을 모으는 섹션은 따지지 않음

    base = (REPO_ROOT / "templates" / "_example.yaml").read_text(encoding="utf-8")
    for bad in ("    recent_days: 400\n", "    recent_days: -1\n"):
        (tmp_path / "_example.yaml").write_text(
            base.replace("    # recent_days: 14", bad.rstrip("\n")), encoding="utf-8"
        )
        with pytest.raises(TemplateError):
            load_templates(tmp_path, include_examples=True)


def test_saved_plan_and_deck_keep_dates_and_read_old_ones() -> None:
    p = Plan([_plan(14)])
    assert plan_from_dict(plan_to_dict(p)).sections[0].recent_days == 14
    old = plan_to_dict(p)
    del old["sections"][0]["recent_days"]  # 이 기능 전에 저장한 계획
    assert plan_from_dict(old).sections[0].recent_days == 0

    pool = _pool(DatedSatsat(SENTENCES, EVIDENCE))
    reg = EvidenceRegistry(pool)
    from prep.agent.deck import Deck

    sec = research_section(_plan(14), pool, reg, user="kim", today=TODAY)
    deck = Deck("disaster-meeting", "t", "ov", {}, [sec], evidence=reg.items)
    raw = deck_to_dict(deck)
    back = deck_from_dict(raw)
    assert back.sections[0].stale == 2 and back.evidence["E1"].doc_date
    for e in raw["evidence"].values():  # 이 기능 전에 저장한 덱
        del e["doc_date"]
    for s in raw["sections"]:
        del s["stale"], s["recent_days"]
    legacy = deck_from_dict(raw)
    assert legacy.evidence["E1"].doc_date == "" and legacy.sections[0].stale == 0
    assert back.sections[0].stale_claims[0].text == sec.stale_claims[0].text
    for s in raw["sections"]:
        s.pop("stale_claims", None)
    assert deck_from_dict(raw).sections[0].stale_claims == []  # 이 기능 전에 저장한 덱


@pytest.mark.parametrize(
    ("overview", "lifted"),
    [
        ("강원도 집중호우 발생하였는데, 그간 발생했던 과거 사례와 대응했던 방식 정리해줘", True),
        ("누리도 산불, 지난 몇 년 산불 대응 정리", True),
        ("태풍 북상, 역대 태풍 피해 참고", True),
        ("태풍이 누리도 바다솔시 쪽으로 북상 중, 내일 오전 중대본 1단계 회의", False),
        ("지난밤부터 내린 폭우로 하천 범람 우려, 상황판단회의", False),  # 이번 일의 '지난'
    ],
)
def test_overview_asking_past_cases_lifts_period(overview: str, lifted: bool) -> None:
    from prep.agent.plan import make_plan, wants_past

    t = load_templates(REPO_ROOT / "templates")["disaster-meeting"]
    assert wants_past(overview) is lifted
    slots = {"disaster_name": "", "disaster_kind": "호우", "region": "강원도", "stage": ""}
    cur = make_plan(t, overview, slots, None).section("current")
    assert cur.period_lifted is lifted and cur.recent_days == (0 if lifted else 14)
    back = plan_from_dict(plan_to_dict(make_plan(t, overview, slots, None)))
    assert back.section("current").period_lifted is lifted


def test_lifted_section_keeps_old_reports() -> None:
    sp = _plan(0)
    sp.period_lifted = True
    pool = _pool(DatedSatsat(SENTENCES, EVIDENCE))
    sec = research_section(sp, pool, EvidenceRegistry(pool), user="kim", today=TODAY)
    assert len(sec.claims) == len(SENTENCES) and sec.stale == 0 and sec.period_lifted


def test_view_shows_stale_list_with_source_links() -> None:
    from prep.agent.deck import Deck
    from prep.web.app import deck_view

    pool = _pool(DatedSatsat(SENTENCES[:1], EVIDENCE[:1]))
    reg = EvidenceRegistry(pool)
    sec = research_section(_plan(14), pool, reg, user="kim", today=TODAY)
    deck = Deck("disaster-meeting", "t", "ov", {}, [sec], evidence=reg.items)
    v = deck_view(deck, None, {})
    (s,) = v["sections"]
    assert s["sentences"] == [] and "기간 밖 자료" in s["empty_text"]
    (st,) = s["stale"]
    assert st["text"] == "지난 사건 누출량은 820kg이었다."
    assert st["sources"][0]["date"] == "2025-11-05" and st["sources"][0]["url"]
    assert v["evidence"] == []  # 출처 목록(덱 근거)에는 안 들어감


def test_summary_tag_shows_doc_date_for_lifted_section() -> None:
    from prep.agent.deck import Deck, Evidence, Sentence, summary_source

    ev = {"E1": Evidence("E1", "admin", OLD, 1, "합성 재해연보", "u", doc_date="2022")}
    x = Sentence("current-1", "current", "합성 지역에서 5명이 숨졌다.", ["E1"], "quote")
    sec = DeckSection("current", "현재 상황(내부 보고)", "internal", sentences=[x])
    deck = Deck("disaster-meeting", "t", "ov", {}, [sec], evidence=ev, summary=["current-1"])
    assert summary_source(deck, x) == "현재 상황(내부 보고)"  # 제한이 걸린 보통 섹션은 제목만
    sec.period_lifted = True  # 개요가 과거 사례를 찾아 제한을 푼 섹션 → 날짜를 붙인다
    assert summary_source(deck, x) == "현재 상황(내부 보고) · 2022 자료"
    ev["E1"].doc_date = ""
    assert summary_source(deck, x).endswith("날짜 모름 자료")
