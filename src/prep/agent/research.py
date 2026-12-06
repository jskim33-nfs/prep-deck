"""research: 하위 질문마다 샅샅 답변 API를 불러 근거 묶음을 만든다 (ARCHITECTURE 4절).

- 섹션의 서버(틀 설정)마다 차례로 부른다(P-11). 한 서버가 실패해도 다른 서버 결과는 쓴다.
- 샅샅이 검증해 돌려준 문장·근거·원문 인용/AI 요약 구분을 **그대로** 후보(Claim)로 둔다.
- 같은 문장이 여러 하위 질문에서 나오면 한 번만, 근거는 합친다.
- 샅샅 문장·근거는 내부 자료다: 외부 커넥터로 넘기는 경로가 없다(sources/query.py는 칸만 받음).
- 틀 섹션에 recent_days가 있으면(예: '현재 상황') 그보다 오래된 문서(샅샅 문서 날짜, D-46)는
  근거로 쓰지 않는다 — 같은 지역 지난 사건 보고를 지금 일처럼 쓰지 않게. 날짜 모르는 문서는 둔다.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from datetime import date, timedelta

from prep.agent.deck import Claim, DeckSection, Evidence
from prep.agent.plan import Plan, SectionPlan
from prep.client.satsat import Answer, SatsatPool

log = logging.getLogger(__name__)

# (단계, 섹션 key, 지금 몇 번째, 모두 몇 개) → 화면 진행 표시
Progress = Callable[[str, str, int, int], None]


def no_progress(stage: str, section: str, i: int, n: int) -> None:
    return None


# (섹션 제목, 못 찾은 하위 질문) → 바꾼 질문 또는 None (plan.make_rephraser)
Rephrase = Callable[[str, str], "str | None"]


class EvidenceRegistry:
    """덱 전체 근거 번호 (같은 서버·문서·쪽 = 같은 번호). 저장된 덱에서 이어 쓸 수 있다."""

    def __init__(self, pool: SatsatPool, items: dict[str, Evidence] | None = None) -> None:
        self.pool = pool
        self.items: dict[str, Evidence] = items if items is not None else {}
        self._by_key = {(e.server, e.doc_id, e.page_no): k for k, e in self.items.items()}

    def add(self, server: str, doc_id: str, page_no: int, title: str, doc_date: str = "") -> str:
        key = (server, doc_id, page_no)
        if key in self._by_key:
            return self._by_key[key]
        eid = f"E{len(self.items) + 1}"
        url = self.pool.get(server).view_url(doc_id, page_no)
        self.items[eid] = Evidence(eid, server, doc_id, page_no, title, url, doc_date=doc_date)
        self._by_key[key] = eid
        return eid


def _skey(text: str) -> str:
    return re.sub(r"\s+", "", text)


def period_end(doc_date: str) -> date | None:
    """'2025-11-05' → 그날, '2025-11' → 그달 말일, '2025' → 그해 말일 (모르면 None).
    아는 만큼만 적힌 날짜는 가장 늦게 잡는다 — 지난 문서로 잘못 빼지 않게."""
    parts = [int(x) for x in doc_date.split("-")] if doc_date else []
    try:
        if len(parts) == 3:
            return date(*parts)
        if len(parts) == 2:
            y, m = parts
            return date(y + m // 12, m % 12 + 1, 1) - timedelta(days=1)
        if len(parts) == 1:
            return date(parts[0], 12, 31)
    except ValueError:
        return None
    return None


def _stale(doc_date: str, cutoff: date | None) -> bool:
    end = period_end(doc_date) if cutoff else None
    return end is not None and cutoff is not None and end < cutoff


def _add_answer(
    sec: DeckSection, ans: Answer, reg: EvidenceRegistry, as_query: str | None = None,
    cutoff: date | None = None,
) -> int:  # fmt: skip
    """근거 달린 문장을 후보로. 받은 근거 문장 수(이미 있던 문장 포함). as_query: 바꿔 물은 답을
    원래 하위 질문의 답으로 적는다(예상 질문의 질문별 묶음이 깨지지 않게).
    cutoff: 이날보다 오래된 문서만 근거인 문장은 후보에서 뺀다(sec.stale에 센다). 받은 수에는
    넣는다 — 샅샅에 지난 자료만 있는 것이라 바꿔 물어도 지금 자료가 나오지 않는다."""
    by_text = {_skey(c.text): c for c in sec.claims}
    got = 0
    for s in ans.sentences:
        evs = ans.evidence_of(s)
        if not evs or not s.text.strip():
            continue  # 샅샅이 근거를 못 붙인 문장은 후보가 아니다
        got += 1
        fresh = [e for e in evs if not _stale(e.doc_date, cutoff)]
        if not fresh:
            sec.stale += 1
            continue
        eids = [reg.add(ans.server, e.doc_id, e.page_no, e.title, e.doc_date) for e in fresh]
        old = by_text.get(_skey(s.text))
        if old:
            old.evidence_ids += [e for e in eids if e not in old.evidence_ids]
            continue
        c = Claim(f"C{len(sec.claims) + 1}", s.text.strip(), s.kind, eids, ans.server,
                  as_query or ans.query)  # fmt: skip
        sec.claims.append(c)
        by_text[_skey(c.text)] = c
    return got


def _ask(
    sec: DeckSection, sp: SectionPlan, q: str, pool: SatsatPool, reg: EvidenceRegistry,
    user: str, as_query: str | None = None, cutoff: date | None = None,
) -> tuple[int, int]:  # fmt: skip
    """(근거 문장 수, 실패한 서버 수)."""
    m = pool.answer_all(sp.servers, q, user=user)
    for server, err in m.errors.items():
        sec.errors[server] = err.kind
    got = sum(_add_answer(sec, ans, reg, as_query, cutoff) for ans in m.results.values())
    return got, len(m.errors)


def research_section(
    sp: SectionPlan,
    pool: SatsatPool,
    reg: EvidenceRegistry,
    *,
    user: str,
    progress: Progress = no_progress,
    done: int = 0,
    total: int = 0,
    rephrase: Rephrase | None = None,
    today: date | None = None,
) -> DeckSection:
    """섹션 하나 조사 (작업은 섹션마다 저장해 재시작 때 이어서 한다).
    rephrase: 하위 질문이 근거 문장을 하나도 못 받으면(서버 오류 아님) 바꿔 한 번 더
    (PRD 4.2 P1). today: recent_days 기준일 (시험용, 기본 오늘)."""
    sec = DeckSection(sp.key, sp.title, sp.kind, queries=[q.text for q in sp.queries],
                      recent_days=sp.recent_days)  # fmt: skip
    cutoff = (today or date.today()) - timedelta(days=sp.recent_days) if sp.recent_days else None
    if sp.kind == "live":
        sec.status = "not_ready"  # 외부 자료 단계 전까지
        return sec
    if not sp.queries:
        sec.status = "blocked"
        sec.blocked_by = list(sp.blocked_by)
        return sec
    tried = failed = 0
    for i, q in enumerate(sp.queries):
        progress("research", sp.key, done + i, total)
        got, bad = _ask(sec, sp, q.text, pool, reg, user, cutoff=cutoff)
        tried += len(sp.servers)
        failed += bad
        if got or bad == len(sp.servers) or rephrase is None:
            continue
        alt = rephrase(sp.title, q.text)
        if not alt:
            continue
        sec.retried += 1
        got, bad = _ask(sec, sp, alt, pool, reg, user, as_query=q.text, cutoff=cutoff)
        tried += len(sp.servers)
        failed += bad
        if got:
            sec.retry_found += 1
    if not sec.claims:
        sec.status = "failed" if tried and failed == tried else "no_data"
    log.info("research %s 질문 %d 후보 %d 서버오류 %d 다시물음 %d(찾음 %d) 지난문서 %d",
             sp.key, len(sp.queries), len(sec.claims), failed, sec.retried,
             sec.retry_found, sec.stale)  # fmt: skip
    return sec


def research(
    plan: Plan,
    pool: SatsatPool,
    *,
    user: str,
    progress: Progress = no_progress,
) -> tuple[list[DeckSection], EvidenceRegistry]:
    reg = EvidenceRegistry(pool)
    total = plan.query_count
    out: list[DeckSection] = []
    done = 0
    for sp in plan.sections:
        out.append(research_section(sp, pool, reg, user=user, progress=progress,
                                    done=done, total=total))  # fmt: skip
        done += len(sp.queries)
    progress("research", "", total, total)
    return out, reg
