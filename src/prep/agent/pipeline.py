"""덱 한 벌 만들기: intake → plan → research → compose → verify → 요약·확인 필요 (질문 없이, 1단계).

- 점검(체크포인트)·외부 자료는 다음 작업. 지금은 갈림 질문 없이 기본값으로 끝까지 간다.
- "확인 필요"에 모으는 것: 검증 실패 · 등급 확인(ask) · 자료 없는 섹션 · 칸이 비어 막힌 섹션 ·
  샅샅 서버 오류 · 필수 칸 빈 것.
- 진행 콜백(stage, section, i, n)은 화면 진행 표시(SSE)용. 숫자·key만 넘긴다.
- 저장(암호화)은 다음 작업 — 여기는 메모리의 Deck을 돌려준다.
"""

from __future__ import annotations

import logging
import time

from prep.agent.compose import compose_section, pick_summary
from prep.agent.deck import NO_DATA_TEXT, CheckItem, Deck
from prep.agent.intake import extract_slots
from prep.agent.plan import make_plan
from prep.agent.research import Progress, no_progress, research
from prep.agent.verify import verify_deck
from prep.client.satsat import SatsatPool
from prep.models import JsonModel
from prep.templates import Template

log = logging.getLogger(__name__)

_ERROR_TEXT = {
    "not_configured": "샅샅 서버 토큰이 설정되지 않음",
    "auth": "샅샅이 토큰을 거부함",
    "unavailable": "샅샅 서버에 연결할 수 없음",
    "rate_limited": "샅샅 요청 한도 초과",
    "bad_request": "샅샅 요청 오류",
}


def build_deck(
    t: Template,
    overview: str,
    *,
    model: JsonModel | None,
    pool: SatsatPool,
    user: str,
    progress: Progress = no_progress,
) -> Deck:
    timings: dict[str, float] = {}

    def lap(stage: str, t0: float) -> float:
        now = time.monotonic()
        timings[stage] = round(now - t0, 2)
        return now

    t0 = time.monotonic()
    progress("intake", "", 0, 1)
    intake = extract_slots(t, overview, model)
    t0 = lap("intake", t0)
    progress("plan", "", 0, 1)
    plan = make_plan(t, overview, intake.slots, model)
    t0 = lap("plan", t0)
    sections, reg = research(plan, pool, user=user, progress=progress)
    t0 = lap("research", t0)

    deck = Deck(t.name, t.title, overview, intake.slots, sections, evidence=reg.items,
                missing_required=intake.missing_required, timings=timings)  # fmt: skip
    internal = [s for s in sections if s.kind == "internal"]
    for i, s in enumerate(internal):
        progress("compose", s.key, i, len(internal))
        compose_section(t, s, model, intake.slots)
        if s.claims and not s.sentences:
            why = f"샅샅 답변 {len(s.claims)}문장이 섹션 주제와 맞지 않아 쓰지 않음"
            deck.check.append(CheckItem("섹션 제외", s.key, s.title, why))
    t0 = lap("compose", t0)
    progress("verify", "", 0, 1)
    verify_deck(t, deck, pool, user=user)
    deck.summary = pick_summary(t, deck, model)
    t0 = lap("verify", t0)
    _collect_checks(t, deck)
    progress("done", "", 1, 1)
    log.info("deck 섹션 %d 문장 %d 근거 %d 확인필요 %d 시간 %s",
             len(sections), len(deck.all_sentences), len(deck.used_evidence()),
             len(deck.check), timings)  # fmt: skip
    return deck


def _collect_checks(t: Template, deck: Deck) -> None:
    for key in deck.missing_required:
        deck.check.append(
            CheckItem("정보 부족", "", t.slot(key).label, "개요에 없음 — 기본값(칸 없이) 진행")
        )
    for s in deck.sections:
        for server, kind in s.errors.items():
            deck.check.append(CheckItem("서버 오류", s.key, s.title,
                                        f"{server}: {_ERROR_TEXT.get(kind, kind)}"))  # fmt: skip
        if s.status == "blocked":
            labels = ", ".join(t.slot(k).label for k in s.blocked_by)
            deck.check.append(
                CheckItem("정보 부족", s.key, s.title, f"{labels} 정보가 없어 조사하지 않음")
            )
        elif s.status in ("no_data", "failed") and s.kind == "internal" and not s.claims:
            # 후보가 있었는데 다 뺀 섹션은 위의 '섹션 제외' 한 줄로 충분
            deck.check.append(CheckItem("자료 없음", s.key, s.title, NO_DATA_TEXT))
