"""research: 하위 질문마다 샅샅 답변 API를 불러 근거 묶음을 만든다 (ARCHITECTURE 4절).

- 섹션의 서버(틀 설정)마다 차례로 부른다(P-11). 한 서버가 실패해도 다른 서버 결과는 쓴다.
- 샅샅이 검증해 돌려준 문장·근거·원문 인용/AI 요약 구분을 **그대로** 후보(Claim)로 둔다.
- 같은 문장이 여러 하위 질문에서 나오면 한 번만, 근거는 합친다.
- 샅샅 문장·근거는 내부 자료다: 외부 커넥터로 넘기는 경로가 없다(sources/query.py는 칸만 받음).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable

from prep.agent.deck import Claim, DeckSection, Evidence
from prep.agent.plan import Plan
from prep.client.satsat import Answer, SatsatPool

log = logging.getLogger(__name__)

# (단계, 섹션 key, 지금 몇 번째, 모두 몇 개) → 화면 진행 표시
Progress = Callable[[str, str, int, int], None]


def no_progress(stage: str, section: str, i: int, n: int) -> None:
    return None


class EvidenceRegistry:
    """덱 전체 근거 번호 (같은 서버·문서·쪽 = 같은 번호)."""

    def __init__(self, pool: SatsatPool) -> None:
        self.pool = pool
        self.items: dict[str, Evidence] = {}
        self._by_key: dict[tuple[str, str, int], str] = {}

    def add(self, server: str, doc_id: str, page_no: int, title: str) -> str:
        key = (server, doc_id, page_no)
        if key in self._by_key:
            return self._by_key[key]
        eid = f"E{len(self.items) + 1}"
        url = self.pool.get(server).view_url(doc_id, page_no)
        self.items[eid] = Evidence(eid, server, doc_id, page_no, title, url)
        self._by_key[key] = eid
        return eid


def _skey(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _add_answer(sec: DeckSection, ans: Answer, reg: EvidenceRegistry) -> None:
    by_text = {_skey(c.text): c for c in sec.claims}
    for s in ans.sentences:
        eids = [reg.add(ans.server, e.doc_id, e.page_no, e.title) for e in ans.evidence_of(s)]
        if not eids or not s.text.strip():
            continue  # 샅샅이 근거를 못 붙인 문장은 후보가 아니다
        old = by_text.get(_skey(s.text))
        if old:
            old.evidence_ids += [e for e in eids if e not in old.evidence_ids]
            continue
        c = Claim(f"C{len(sec.claims) + 1}", s.text.strip(), s.kind, eids, ans.server, ans.query)
        sec.claims.append(c)
        by_text[_skey(c.text)] = c


def research(
    plan: Plan,
    pool: SatsatPool,
    *,
    user: str,
    progress: Progress = no_progress,
    registry: EvidenceRegistry | None = None,
) -> tuple[list[DeckSection], EvidenceRegistry]:
    reg = registry or EvidenceRegistry(pool)
    out: list[DeckSection] = []
    total = sum(len(s.queries) for s in plan.sections if s.kind == "internal")
    done = 0
    for sp in plan.sections:
        sec = DeckSection(sp.key, sp.title, sp.kind, queries=[q.text for q in sp.queries])
        out.append(sec)
        if sp.kind == "live":
            sec.status = "not_ready"  # 외부 자료 단계 전까지
            continue
        if not sp.queries:
            sec.status = "blocked"
            sec.blocked_by = list(sp.blocked_by)
            continue
        tried = failed = 0
        for q in sp.queries:
            progress("research", sp.key, done, total)
            m = pool.answer_all(sp.servers, q.text, user=user)
            for server, err in m.errors.items():
                sec.errors[server] = err.kind
            for ans in m.results.values():
                _add_answer(sec, ans, reg)
            tried += len(sp.servers)
            failed += len(m.errors)
            done += 1
        if not sec.claims:
            sec.status = "failed" if tried and failed == tried else "no_data"
        log.info("research %s 질문 %d 후보 %d 서버오류 %d",
                 sp.key, len(sp.queries), len(sec.claims), failed)  # fmt: skip
    progress("research", "", total, total)
    return out, reg
