"""검색 상위 문서를 골라 제목으로 다시 묻기 (틀 섹션 pick_docs, P-28).

실제 샅샅 진단(2026-12-06): '○○ 상황보고 최종보'처럼 문서 이름을 나열한 질의는 답변이 안 나오고,
답변은 상위 근거 중 한두 문서만 쓴다 — 검색 1~4위인 최종보·SOP가 덱에서 빠졌다. 제목을 넣어
물으면 그 문서를 근거로 답한다. 같은 보고 묶음은 최종보 하나만, 지난 사건 섹션은 이번 사건 기간
문서를 뺀다. 자료는 모두 합성.
"""

from __future__ import annotations

import json
import urllib.parse
from datetime import date

from prep.agent.plan import SectionPlan, SubQuery, make_plan, plan_from_dict, plan_to_dict
from prep.agent.research import (
    EvidenceRegistry,
    pick_documents,
    report_rank,
    research_section,
    series_key,
)
from prep.client.satsat import SatsatPool, SatsatServer, SearchHit
from prep.config import REPO_ROOT
from prep.templates import load_templates

TODAY = date(2026, 12, 6)
D = {k: k * 64 for k in "abcdefgh"}


def _hit(rank: int, doc: str, title: str, *, low: bool = False, group: str = "",
         doc_date: str = "") -> SearchHit:  # fmt: skip
    return SearchHit("admin", rank, D[doc], title, 1, "", "text", low, group, doc_date)


def test_series_and_report_rank() -> None:
    a = series_key("250720_가람강 범람 호우 상황보고(최종보)")
    assert a == series_key("250716_가람강 범람 호우 상황보고(1보)")
    assert a == series_key("가람강 범람 호우 상황보고(2보)")
    assert a != series_key("나래권 집중호우 상황보고(최종보)")
    assert report_rank("가람강 상황보고(최종보)") == 1000
    assert report_rank("250716_가람강 상황보고(2보)") == 2  # 날짜 머리의 숫자는 차수가 아님
    assert report_rank("NFS-QI-FA-502 합성 연소기 SOP") == -1


def test_pick_documents_rules() -> None:
    hits = [
        _hit(1, "a", "가람강 범람 호우 상황보고(1보)", doc_date="2025-07-16"),
        _hit(2, "b", "250720_가람강 범람 호우 상황보고(최종보)", doc_date="2025-07-20"),
        _hit(
            3, "c", "나래권 집중호우 상황보고(최종보)", doc_date="2023-07-20", low=True
        ),  # 관련 낮음
        _hit(4, "d", "합성 매뉴얼(제4판)", group="g1"),
        _hit(5, "e", "합성 매뉴얼(제3판)", group="g1"),  # 같은 판 묶음 → 하나만
        _hit(6, "f", "가온군 호우 상황보고(2보)", doc_date="2026-12-05"),  # 이번 사건 보고
        _hit(7, "g", "다른 호우 대응 결과", doc_date="2024-08-01"),
    ]
    got = pick_documents(hits, 3, skip_docs=set(), newer_than=date(2026, 11, 22))
    assert [h.doc_id for h in got] == [D["b"], D["d"], D["g"]]  # 묶음은 최종보, 이번 사건 뺌
    got = pick_documents(hits, 2, skip_docs={D["b"], D["a"]})  # 이미 쓴 문서는 다시 묻지 않음
    assert [h.doc_id for h in got] == [D["d"], D["f"]]
    # 최종보를 이미 썼으면 같은 묶음의 1보를 대신 고르지 않는다 (d02에서 2보가 대신 들어옴)
    got = pick_documents(hits, 3, skip_docs={D["b"]})
    assert [h.doc_id for h in got] == [D["d"], D["f"], D["g"]]
    # 1보만 썼으면 같은 묶음의 최종보는 고른다
    got = pick_documents(hits, 1, skip_docs={D["a"]})
    assert [h.doc_id for h in got] == [D["b"]]
    got = pick_documents(hits, 5, skip_docs=set(), cutoff=date(2026, 11, 22))  # 최근 섹션
    assert [h.doc_id for h in got] == [D["f"]]  # 날짜 모르는 문서도 뺀다 (P-32)


class PickSatsat:
    """검색은 상위 문서 목록, 답변은 질의에 제목이 든 문서만 근거로 답하는 가짜 샅샅."""

    TITLES = {D["a"]: "가람강 범람 호우 상황보고(1보)", D["b"]: "가람강 범람 호우 상황보고(최종보)",
              D["c"]: "나래권 집중호우 상황보고(최종보)"}  # fmt: skip

    def __init__(self) -> None:
        self.asked: list[str] = []

    def __call__(self, method: str, url: str, headers: dict, body: bytes | None, timeout: float):
        u = urllib.parse.urlsplit(url)
        if u.path == "/api/search":
            hits = [{"rank": i + 1, "doc_id": d, "title": t, "page_no": 1}
                    for i, (d, t) in enumerate(self.TITLES.items())]  # fmt: skip
            return 200, json.dumps({"hits": hits}).encode()
        if u.path == "/api/answer":
            q = json.loads(body or b"{}")["q"]
            self.asked.append(q)
            doc = next((d for d, t in self.TITLES.items() if t in q), None)
            if doc is None:  # 문서 이름 나열 질의 → 답 없음 (실제 샅샅에서 본 모습)
                return 200, json.dumps({"query": q, "found": False, "sentences": [],
                                        "evidence": []}).encode()  # fmt: skip
            sents = [{"text": f"{self.TITLES[doc]} 합성 피해 내용이다.", "evidence": [1],
                      "kind": "quote"}]  # fmt: skip
            ev = [{"n": 1, "doc_id": doc, "page_no": 1, "title": self.TITLES[doc]}]
            return 200, json.dumps({"query": q, "found": True, "sentences": sents,
                                    "evidence": ev}).encode()  # fmt: skip
        return 404, b"{}"


def _pool(fake: PickSatsat) -> SatsatPool:
    srv = [SatsatServer("admin", "http://127.0.0.1:8001", "sst_admin")]
    return SatsatPool(srv, transport=fake, retries=0, sleep=lambda s: None)


def test_research_picks_final_reports_and_asks_by_title() -> None:
    fake = PickSatsat()
    pool = _pool(fake)
    reg = EvidenceRegistry(pool)
    sp = SectionPlan("past", "과거 유사 재난 대응", "internal", ("admin",),
                     [SubQuery("가람특별시 호우 상황보고 최종보", "template")], [], 0, 2,
                     "{title}의 주요 피해와 대응 내용은?")  # fmt: skip
    sec = research_section(sp, pool, reg, user="kim", today=TODAY)
    # 이름 나열 질의는 답이 없지만, 고른 문서를 제목으로 물어 최종보 두 건이 들어온다
    # (1보는 묶음에서 빠짐)
    assert fake.asked[1:] == [
        "가람강 범람 호우 상황보고(최종보)의 주요 피해와 대응 내용은?",
        "나래권 집중호우 상황보고(최종보)의 주요 피해와 대응 내용은?",
    ]
    docs = {reg.items[e].doc_id for c in sec.claims for e in c.evidence_ids}
    assert docs == {D["b"], D["c"]} and sec.status == "ok"
    assert sec.picked_docs == [D["b"], D["c"]]  # 작성 단계가 한 문장 이상 넣을 문서

    # 상위 문서가 이미 하위 질문으로 후보에 있으면 다시 묻지 않고 '골라 둔 문서'로만 적는다
    fake2 = PickSatsat()
    sp2 = SectionPlan("past", "과거 유사 재난 대응", "internal", ("admin",),
                      [SubQuery("가람강 범람 호우 상황보고(최종보) 피해", "template")], [], 0, 2,
                      "{title}의 주요 피해와 대응 내용은?")  # fmt: skip
    sec2 = research_section(sp2, _pool(fake2), EvidenceRegistry(_pool(fake2)), user="kim",
                            today=TODAY)  # fmt: skip
    assert fake2.asked[1:] == ["나래권 집중호우 상황보고(최종보)의 주요 피해와 대응 내용은?"]
    assert sec2.picked_docs == [D["b"], D["c"]]


def test_templates_and_plan_carry_pick_docs() -> None:
    t = load_templates(REPO_ROOT / "templates")
    dis, fire = t["disaster-meeting"], t["fire-briefing"]
    assert dis.section("past").pick_docs == 2 and "{title}" in dis.section("past").doc_question
    assert fire.section("hypotheses").pick_docs == 2 and fire.section("cases").pick_docs == 2
    slots = {
        "disaster_name": "",
        "disaster_kind": "호우",
        "region": "가람특별시 하늬구",
        "stage": "",
    }
    p = make_plan(dis, "가람특별시 하늬구 호우", slots, None)
    past = next(s for s in p.sections if s.key == "past")
    assert past.pick_docs == 2 and past.older_days == 14  # 지난 사건 섹션: 이번 사건 기간 문서 뺌
    back = plan_from_dict(plan_to_dict(p))
    assert next(s for s in back.sections if s.key == "past").doc_question == past.doc_question
    raw = plan_to_dict(p)
    for s in raw["sections"]:  # 이 기능 전에 저장한 계획
        for k in ("pick_docs", "doc_question", "older_days"):
            s.pop(k, None)
    assert next(s for s in plan_from_dict(raw).sections if s.key == "past").pick_docs == 0
