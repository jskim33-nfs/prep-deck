"""research: 하위 질문마다 샅샅 답변 API를 불러 근거 묶음을 만든다 (ARCHITECTURE 4절).

- 섹션의 서버(틀 설정)마다 차례로 부른다(P-11). 한 서버가 실패해도 다른 서버 결과는 쓴다.
- 샅샅이 검증해 돌려준 문장·근거·원문 인용/AI 요약 구분을 **그대로** 후보(Claim)로 둔다.
- 같은 문장이 여러 하위 질문에서 나오면 한 번만, 근거는 합친다.
- 샅샅 문장·근거는 내부 자료다: 외부 커넥터로 넘기는 경로가 없다(sources/query.py는 칸만 받음).
- 틀 섹션에 recent_days가 있으면(예: '현재 상황') 그보다 오래된 문서(샅샅 문서 날짜, D-46)는
  근거로 쓰지 않는다 — 같은 지역 지난 사건 보고를 지금 일처럼 쓰지 않게. 날짜 모르는 문서는 둔다.
  뺀 문장은 버리지 않고 섹션의 stale_claims에 남겨 화면에서 따로 보여 준다. 개요가 과거 사례를
  요구하면 계획 단계가 기간 제한을 푼다(P-31).
- 틀 섹션에 pick_docs가 있으면(P-28) 하위 질문들로 샅샅을 검색해 상위 문서를 고르고, 그 제목으로
  다시 묻는다. 문서 이름을 나열한 질의는 답변이 안 나오고, 답변은 상위 근거 중 한두 문서만 쓰기
  때문. 같은 보고 묶음(1보·2보·최종보)은 최종보 하나만, 지난 사건 섹션은 이번 사건 기간 문서를 뺀다.
  문서 제목은 샅샅 내부 자료라 샅샅에만 다시 보낸다(외부 질의어 재료가 아님).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from datetime import date, timedelta

from prep.agent.deck import Claim, DeckSection, Evidence
from prep.agent.plan import Plan, SectionPlan
from prep.client.satsat import Answer, SatsatError, SatsatPool, SearchHit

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
    """기간 밖인가. 날짜를 모르는 문서도 기간 밖으로 본다 — '현재 상황'에 날짜 없는 지난
    자료가 지금 일처럼 들어가던 것(솔뫼군 지진 재난지원금 산정내역). 버리지 않고 '기간 밖
    자료'에 접어 두므로 화면에서는 볼 수 있다 (P-32)."""
    if cutoff is None:
        return False
    end = period_end(doc_date)
    return end is None or end < cutoff


MAX_STALE_KEEP = 12  # 섹션마다 화면에 남기는 기간 밖 문장 수


def _keep_stale(
    sec: DeckSection, text: str, kind: str, eids: list[str], server: str, query: str
) -> None:
    """기간 밖 문서만 근거인 문장을 버리지 않고 섹션에 남긴다(화면 참고용, P-31)."""
    text = text.strip()
    for c in sec.stale_claims:
        if _skey(c.text) == _skey(text):
            c.evidence_ids += [e for e in eids if e not in c.evidence_ids]
            return
    if len(sec.stale_claims) < MAX_STALE_KEEP:
        sec.stale_claims.append(Claim(f"S{len(sec.stale_claims) + 1}", text, kind,  # type: ignore[arg-type]
                                      eids, server, query))  # fmt: skip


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
            _keep_stale(sec, s.text, s.kind, [
                reg.add(ans.server, e.doc_id, e.page_no, e.title, e.doc_date) for e in evs
            ], ans.server, as_query or ans.query)  # fmt: skip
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


_REPORT = re.compile(r"\((?:최종|확정|\d+\s*차?)\s*보?\)|최종보|확정보|\d+\s*보(?![가-힣])")
_DATE_PREFIX = re.compile(r"^\s*\d{6,8}\s*[_\s]")
PICK_SEARCH_K = 15  # 문서 고르기: 하위 질문마다 검색 상위 몇 개를 볼지


def series_key(title: str) -> str:
    """같은 보고 묶음 열쇠 — 날짜 머리('250720_')·보고 차수('(2보)'·'(최종보)')를 뗀 제목."""
    t = _DATE_PREFIX.sub("", title)
    return re.sub(r"[\s_]+", "", _REPORT.sub("", t))


def report_rank(title: str) -> int:
    """보고 차수 순서: 최종보 1000 · 확정 900 · n보 n · 그 밖 -1."""
    if "최종" in title:
        return 1000
    if "확정" in title:
        return 900
    m = re.search(r"(\d+)\s*보(?![가-힣])", _DATE_PREFIX.sub("", title))
    return int(m.group(1)) if m else -1


def pick_documents(
    hits: list[SearchHit], n: int, *, skip_docs: set[str], cutoff: date | None = None,
    newer_than: date | None = None,
) -> list[SearchHit]:  # fmt: skip
    """검색 결과(이미 순위대로)에서 다시 물을 문서 n개. 같은 문서·같은 판 묶음(group)·같은 보고
    묶음은 하나만 — 묶음 안에서는 가장 늦은 보고(최종보). 관련 낮음·이미 쓴 문서는 뺀다.
    cutoff: 이보다 오래된 문서 뺌(최근 섹션) · newer_than: 이보다 최근 문서 뺌(지난 사건 섹션)."""
    series: dict[str, SearchHit] = {}
    order: list[str] = []
    seen_groups: set[str] = set()
    # 이미 쓴 문서가 그 묶음의 가장 늦은 보고면 묶음째 건너뛴다 — 최종보를 이미 썼는데
    # 같은 묶음의 2보를 대신 골라 2보 문장이 섹션을 채운 적이 있다(d02, 2026-12-06)
    covered: dict[str, int] = {}
    for h in hits:
        if h.doc_id in skip_docs:
            k = series_key(h.title) or h.doc_id
            covered[k] = max(covered.get(k, -1), report_rank(h.title))
    for h in hits:
        if h.low or h.doc_id in skip_docs or _stale(h.doc_date, cutoff):
            continue
        k = series_key(h.title) or h.doc_id
        if k in covered and report_rank(h.title) <= covered[k]:
            continue
        end = period_end(h.doc_date)
        if newer_than is not None and end is not None and end >= newer_than:
            continue
        key = series_key(h.title) or h.doc_id
        best = series.get(key)
        if best is None:
            if h.group and h.group in seen_groups:
                continue
            series[key] = h
            order.append(key)
        elif report_rank(h.title) > report_rank(best.title):
            series[key] = h
        if h.group:
            seen_groups.add(h.group)
    return [series[k] for k in order[:n]]


def _pick_and_ask(
    sec: DeckSection, sp: SectionPlan, pool: SatsatPool, reg: EvidenceRegistry, user: str,
    cutoff: date | None, today: date,
) -> int:  # fmt: skip
    """검색 상위 문서를 골라 제목으로 다시 묻는다. 다시 물은 수. 덧붙이는 단계라 여기서 난 샅샅
    오류는 섹션 오류로 적지 않는다(서버 장애는 본 하위 질문에서 이미 잡힘)."""
    newer_than = today - timedelta(days=sp.older_days) if sp.older_days else None
    asked = errors = 0
    for server in sp.servers:
        merged: dict[str, SearchHit] = {}
        for q in sp.queries:  # 하위 질문마다 검색 → 문서별 가장 좋은 순위로 합침
            try:
                res = pool.get(server).search(q.text, user=user, k=PICK_SEARCH_K)
            except SatsatError:
                errors += 1
                break
            for h in res.hits:
                if h.doc_id not in merged or h.rank < merged[h.doc_id].rank:
                    merged[h.doc_id] = h
        hits = sorted(merged.values(), key=lambda h: h.rank)
        used = {reg.items[e].doc_id for c in sec.claims for e in c.evidence_ids if e in reg.items}
        # 검색 상위 문서가 이미 하위 질문으로 후보에 들어와 있으면 다시 묻지 않고 '골라 둔
        # 문서'로만 적는다 — 작성 단계가 한 문장 이상 넣게 (f05 벽면 콘센트 사례, 2026-12-07)
        for h in pick_documents(hits, sp.pick_docs, skip_docs=set(), cutoff=cutoff,
                                newer_than=newer_than):  # fmt: skip
            if h.doc_id in used and h.doc_id not in sec.picked_docs:
                sec.picked_docs.append(h.doc_id)
        for h in pick_documents(hits, sp.pick_docs, skip_docs=used, cutoff=cutoff,
                                newer_than=newer_than):  # fmt: skip
            q = sp.doc_question.format(title=h.title.strip())
            try:
                ans = pool.get(server).answer(q, user=user)
            except SatsatError:
                errors += 1
                continue
            _add_answer(sec, ans, reg, cutoff=cutoff)
            if h.doc_id not in sec.picked_docs:
                sec.picked_docs.append(h.doc_id)
            asked += 1
    if errors:
        log.info("research %s 문서 고르기 샅샅 오류 %d", sp.key, errors)
    return asked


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
                      recent_days=sp.recent_days, period_lifted=sp.period_lifted)  # fmt: skip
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
    picked = 0
    if sp.pick_docs and failed < tried:
        picked = _pick_and_ask(sec, sp, pool, reg, user, cutoff, today or date.today())
    if not sec.claims:
        sec.status = "failed" if tried and failed == tried else "no_data"
    log.info("research %s 질문 %d 후보 %d 서버오류 %d 다시물음 %d(찾음 %d) 지난문서 %d "
             "문서골라물음 %d",
             sp.key, len(sp.queries), len(sec.claims), failed, sec.retried,
             sec.retry_found, sec.stale, picked)  # fmt: skip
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
