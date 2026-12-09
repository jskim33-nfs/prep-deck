"""external 단계: 실시간(외부) 구획 채우기 — research 다음, checkpoint 앞.

- 검색어는 `sources.query.build_query`(공개 칸만)로만 만든다. 샅샅 결과는 이 단계에 들어오지 않는다.
- 틀 external_query
  - auto(재난 회의): 바로 보낸다.
  - confirm(화재 감식 브리핑): '이 낱말을 보낼까요?' 질문(기본: 보내지 않음).
    허락하면 보내고 결과를 넣는다.
- 받은 결과는 덱 문장이 되지 않는다 → 작성·점검·요약(LLM)에 들어가지 않는다(P-09). 화면에만 따로.
- 등급 정책 ask(예: R4 언론)는 auto일 때 '넣을까요?' 질문(기본: 넣지 않음).
  confirm은 보내기 허락이 곧 포함.
- 보내기 직전에 `on_query(출처, 낱말)` → 감사 로그. 앱 로그에는 출처·건수만.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from datetime import UTC, datetime

from prep.agent.checkpoint import add_questions, assign_status
from prep.agent.deck import Deck, ExternalItem, ExternalQuery, Option, Question
from prep.sources import CATALOG
from prep.sources.http import ExternalError
from prep.sources.live import ExternalSources
from prep.sources.news_filter import filter_news
from prep.sources.query import build_query
from prep.templates import Template

log = logging.getLogger(__name__)

OnQuery = Callable[[str, str], None]
SEND, NO = "send", "no"


def no_audit(source: str, text: str) -> None:
    return None


def consent_question(deck: Deck, source: str) -> Question | None:
    return next((q for q in deck.questions if q.kind == "외부" and q.item == source), None)


def _next_no(deck: Deck) -> int:
    return max((int(x.id[1:]) for x in deck.external), default=0) + 1


def run_external(
    t: Template, deck: Deck, sources: ExternalSources | None, *, on_query: OnQuery = no_audit
) -> None:
    if sources is None:
        return
    text = build_query(t, deck.slots)
    new: list[Question] = []
    for src in sources.query_sources(t):
        cur = next((q for q in deck.external_queries if q.source == src), None)
        if cur is not None and cur.text != text:
            # 칸이 바뀌어 검색어가 달라짐 → 그 출처의 옛 결과·허락은 버리고 새로
            deck.external = [x for x in deck.external if x.source != src]
            deck.external_queries.remove(cur)
            deck.questions = [q for q in deck.questions if not (q.kind == "외부" and q.item == src)]
            cur = None
        if text is None:
            continue
        if cur is None:
            cur = ExternalQuery(src, text)
            deck.external_queries.append(cur)
        if cur.status == "sent":
            continue  # 재시작·다시 만들기 — 같은 검색어를 또 보내지 않는다
        if t.external_query == "confirm":
            q = consent_question(deck, src)
            if q is None:
                new.append(_consent(src, text))
                continue
            if q.answer != SEND:
                cur.status = "declined" if q.status == "answered" else "pending"
                continue
        on_query(src, text)
        try:
            items = sources.search(src, text, start_no=_next_no(deck))
        except ExternalError as e:
            cur.status, cur.error = "error", e.kind
            log.info("external %s 실패 (%s)", src, e.kind)
            continue
        start = _next_no(deck)
        got = filter_news(items, text)  # 규칙으로만 거름 (P-32, LLM 없음)
        for i, x in enumerate(got.kept):
            x.id = f"X{start + i}"
        deck.external += got.kept
        cur.received, cur.dropped = len(items), got.dropped
        cur.status, cur.count, cur.error = "sent", len(got.kept), ""
        cur.sent_at = datetime.now(UTC).isoformat(timespec="seconds")
        log.info("external %s 결과 %d건 중 %d건", src, len(items), len(got.kept))
    _collected(t, deck, sources)
    if t.external_query == "auto":
        new += _tier_questions(t, deck)
    if new:
        add_questions(deck, new)
        assign_status(t, deck)


def _collected(t: Template, deck: Deck, sources: ExternalSources) -> None:
    """주기 수집형: 받아 둔 목록에서 공개 칸으로 고른다 — 외부 요청 없음."""
    for src in sources.collect_sources(t):
        slots = (
            _with_aliases(t, deck.slots) if src in ("safety_recall", "car_recall") else deck.slots
        )
        got = sources.match(src, slots, start_no=_next_no(deck))
        cur = next((q for q in deck.external_queries if q.source == src), None)
        if got is None:
            continue
        words, items, last = got
        if cur is not None and cur.text == words:
            continue  # 다시 만들 때 같은 낱말이면 그대로 (덱 재현성)
        deck.external = [x for x in deck.external if x.source != src] + items
        if cur is not None:
            deck.external_queries.remove(cur)
        deck.external_queries.append(
            ExternalQuery(src, words, "local", sent_at=last, count=len(items))
        )
        log.info("external %s 받아 둔 목록에서 %d건", src, len(items))


def _with_aliases(t: Template, slots: Mapping[str, str]) -> dict[str, str]:
    """선택형 칸 값에 그 선택지의 다른 이름(terms)을 붙인다 — 리콜 목록에서 '딤채'로 'Dimchae'·
    '위니아'로 등록된 것도 고르게 (다른 이름은 틀 설정에서 늘린다)."""
    out = dict(slots)
    for s in t.slots:
        v = (slots.get(s.key) or "").strip()
        c = next((c for c in s.choices if v and c.value == v), None)
        if c is not None and c.terms:
            out[s.key] = " ".join(dict.fromkeys([v, *c.terms]))
    return out


def _consent(src: str, text: str) -> Question:
    label = CATALOG[src].label.replace(" 결과", "")
    return Question(
        "", "외부", "live",
        f"{label}에 '{text}'를 보낼까요? 감식 전 사건은 아직 공개되지 않았을 수 있습니다.",
        [Option(SEND, "보내기 — 결과를 실시간 상황에 넣음"), Option(NO, "보내지 않기")],
        NO, 2, item=src, affects=["live"],
    )  # fmt: skip


def _tier_questions(t: Template, deck: Deck) -> list[Question]:
    have = {q.item for q in deck.questions if q.kind == "신뢰"}
    counts: dict[str, int] = {}
    for x in deck.external:
        counts[x.tier] = counts.get(x.tier, 0) + 1
    out = []
    for tier, n in sorted(counts.items()):
        if t.policy.get(tier) != "ask" or tier in have or tier in deck.tier_answers:
            continue
        what = "언론 보도" if tier == "R4" else "SNS" if tier == "R5" else "외부 자료"
        out.append(Question(
            "", "신뢰", "live", f"뉴스 검색 결과 {n}건({what}, 공식 발표 아님)이 있습니다. "
            "실시간 상황에 넣을까요?",
            [Option("include", "넣기 — 등급·출처 표시"), Option("exclude", "넣지 않기")],
            "exclude", 4, item=tier, affects=["live"],
        ))  # fmt: skip
    return out


def in_place(t: Template, source: str, only: frozenset[str] | None) -> bool:
    """이 자리(only=None: 실시간 구획 / only: 내부 섹션의 external)에 보일 출처인가 (P-43)."""
    return source in only if only is not None else source not in t.homed_sources


def visible_external(t: Template, deck: Deck) -> list[ExternalItem]:
    """덱에 보일 외부 자료: 등급 정책 include·include_marked, ask는 '넣기'로 답한 등급만."""
    out = []
    for x in deck.external:
        p = t.policy.get(x.tier, "exclude")
        if p in ("include", "include_marked") or (
            p == "ask" and deck.tier_answers.get(x.tier) == "include"
        ):
            out.append(x)
    return out
