"""덱 작업(Job): intake → plan → research → compose → verify → done (질문 없이, 1단계).

- 단계가 끝날 때마다(조사는 섹션마다) `save(job)`을 불러 암호화 저장 → 서버를 재시작해도
  `job.stage`부터 이어서 한다(ARCHITECTURE 4절). 저장 자체는 `prep.deckstore`.
- 점검(체크포인트)·외부 자료는 다음 작업. 지금은 갈림 질문 없이 기본값으로 끝까지 간다.
- "확인 필요"에 모으는 것: 검증 실패 · 등급 확인(ask) · 자료 없는 섹션 · 칸이 비어 막힌 섹션 ·
  샅샅 서버 오류 · 필수 칸 빈 것.
- 진행 콜백(stage, section, i, n)은 화면 진행 표시(SSE)용. 숫자·key만 넘긴다.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass

from prep.agent.compose import compose_section, pick_summary
from prep.agent.deck import NO_DATA_TEXT, CheckItem, Deck, deck_from_dict, deck_to_dict
from prep.agent.intake import extract_slots
from prep.agent.plan import Plan, make_plan, plan_from_dict, plan_to_dict
from prep.agent.research import EvidenceRegistry, Progress, no_progress, research_section
from prep.agent.verify import verify_deck
from prep.client.satsat import SatsatPool
from prep.models import JsonModel
from prep.templates import Template

log = logging.getLogger(__name__)

STAGES = ("intake", "plan", "research", "compose", "verify", "done")
Save = Callable[["Job"], None]

_ERROR_TEXT = {
    "not_configured": "샅샅 서버 토큰이 설정되지 않음",
    "auth": "샅샅이 토큰을 거부함",
    "unavailable": "샅샅 서버에 연결할 수 없음",
    "rate_limited": "샅샅 요청 한도 초과",
    "bad_request": "샅샅 요청 오류",
}


def _no_save(job: Job) -> None:
    return None


@dataclass
class Job:
    deck: Deck
    stage: str = "intake"  # 다음에 할 단계
    plan: Plan | None = None

    @property
    def done(self) -> bool:
        return self.stage == "done"

    def to_dict(self) -> dict:
        return {
            "stage": self.stage,
            "deck": deck_to_dict(self.deck),
            "plan": plan_to_dict(self.plan) if self.plan else None,
        }

    @classmethod
    def from_dict(cls, raw: dict) -> Job:
        if raw.get("stage") not in STAGES:
            raise ValueError("알 수 없는 작업 단계")
        plan = plan_from_dict(raw["plan"]) if raw.get("plan") else None
        return cls(deck_from_dict(raw["deck"]), raw["stage"], plan)


def new_job(t: Template, overview: str) -> Job:
    return Job(Deck(t.name, t.title, overview.strip(), {}, []))


def run_job(
    job: Job,
    t: Template,
    *,
    model: JsonModel | None,
    pool: SatsatPool,
    user: str,
    progress: Progress = no_progress,
    save: Save = _no_save,
) -> Deck:
    """남은 단계를 끝까지 실행한다. 단계마다(조사는 섹션마다) save."""
    deck = job.deck
    if deck.template != t.name:
        raise ValueError("덱과 틀이 맞지 않습니다.")
    while not job.done:
        stage = job.stage
        t0 = time.monotonic()
        if stage == "intake":
            progress("intake", "", 0, 1)
            r = extract_slots(t, deck.overview, model)
            deck.slots, deck.missing_required = r.slots, r.missing_required
        elif stage == "plan":
            progress("plan", "", 0, 1)
            job.plan = make_plan(t, deck.overview, deck.slots, model)
        elif stage == "research":
            _research(job, pool, user, progress, save)
        elif stage == "compose":
            _compose(t, deck, model, progress)
        elif stage == "verify":
            progress("verify", "", 0, 1)
            verify_deck(t, deck, pool, user=user)
            deck.summary = pick_summary(t, deck, model)
            _collect_checks(t, deck)
        # 재시작한 단계는 이어서 한 시간만 더해진다
        deck.timings[stage] = round(deck.timings.get(stage, 0.0) + time.monotonic() - t0, 2)
        job.stage = STAGES[STAGES.index(stage) + 1]
        save(job)
    progress("done", "", 1, 1)
    log.info("deck 섹션 %d 문장 %d 근거 %d 확인필요 %d 시간 %s",
             len(deck.sections), len(deck.all_sentences), len(deck.used_evidence()),
             len(deck.check), deck.timings)  # fmt: skip
    return deck


def _research(job: Job, pool: SatsatPool, user: str, progress: Progress, save: Save) -> None:
    deck, plan = job.deck, job.plan
    if plan is None:
        raise ValueError("계획 없이 조사할 수 없습니다.")
    reg = EvidenceRegistry(pool, deck.evidence)
    have = {s.key for s in deck.sections}
    total, done = plan.query_count, 0
    for sp in plan.sections:
        if sp.key not in have:  # 이미 조사한 섹션은 건너뜀 (재시작)
            sec = research_section(sp, pool, reg, user=user, progress=progress, done=done,
                                   total=total)  # fmt: skip
            deck.sections.append(sec)
            save(job)
        done += len(sp.queries)
    progress("research", "", total, total)


def _compose(t: Template, deck: Deck, model: JsonModel | None, progress: Progress) -> None:
    internal = [s for s in deck.sections if s.kind == "internal"]
    for i, s in enumerate(internal):
        progress("compose", s.key, i, len(internal))
        compose_section(t, s, model, deck.slots)
        if s.claims and not s.sentences:
            why = f"샅샅 답변 {len(s.claims)}문장이 섹션 주제와 맞지 않아 쓰지 않음"
            deck.check.append(CheckItem("섹션 제외", s.key, s.title, why))


def build_deck(
    t: Template,
    overview: str,
    *,
    model: JsonModel | None,
    pool: SatsatPool,
    user: str,
    progress: Progress = no_progress,
) -> Deck:
    """저장 없이 한 번에 (시험·평가용)."""
    return run_job(new_job(t, overview), t, model=model, pool=pool, user=user, progress=progress)


def _collect_checks(t: Template, deck: Deck) -> None:
    for key in deck.missing_required:
        why = "개요에 없음 — 기본값(칸 없이) 진행"
        deck.check.append(CheckItem("정보 부족", "", t.slot(key).label, why))
    for s in deck.sections:
        for server, kind in s.errors.items():
            why = f"{server}: {_ERROR_TEXT.get(kind, kind)}"
            deck.check.append(CheckItem("서버 오류", s.key, s.title, why))
        if s.status == "blocked":
            labels = ", ".join(t.slot(k).label for k in s.blocked_by)
            why = f"{labels} 정보가 없어 조사하지 않음"
            deck.check.append(CheckItem("정보 부족", s.key, s.title, why))
        elif s.status in ("no_data", "failed") and s.kind == "internal" and not s.claims:
            # 후보가 있었는데 다 뺀 섹션은 '섹션 제외' 한 줄로 충분
            deck.check.append(CheckItem("자료 없음", s.key, s.title, NO_DATA_TEXT))
