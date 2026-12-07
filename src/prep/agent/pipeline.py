"""덱 작업(Job): intake → plan → research → external → checkpoint → compose → verify → done.

- 단계가 끝날 때마다(조사는 섹션마다) `save(job)`을 불러 암호화 저장 → 서버를 재시작해도
  `job.stage`부터 이어서 한다(ARCHITECTURE 4절). 저장 자체는 `prep.deckstore`.
- 점검(checkpoint)은 질문 카드를 만들고 기본값을 바로 적용한다 → 답을 기다리지 않고 끝까지 간다.
  답이 오면 `apply_answers`가 다시 시작할 단계(research·external·compose)를
  정하고 영향받은 섹션만 다시.
- external: 실시간(외부) 구획 — 공개 칸으로 만든 검색어만 허용 목록 출처로 (agent/external.py).
  외부 결과는 문장이 되지 않아 작성·점검·요약(LLM)에 들어가지 않는다.
- "확인 필요"에 모으는 것: 검증 실패 · 등급 확인(ask) · 자료 없는 섹션 · 칸이 비어 막힌 섹션 ·
  샅샅 서버 오류 · 필수 칸 빈 것 · 외부 자료 오류.
- 진행 콜백(stage, section, i, n)은 화면 진행 표시(SSE)용. 숫자·key만 넘긴다.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass

from prep.agent.checkpoint import ALL, run_checkpoint, trust_questions
from prep.agent.compose import compose_section, pick_summary
from prep.agent.deck import (
    NO_DATA_TEXT,
    CheckItem,
    Deck,
    deck_from_dict,
    deck_to_dict,
    no_data_reason,
)
from prep.agent.edit import apply_edits
from prep.agent.external import OnQuery, no_audit, run_external
from prep.agent.intake import extract_slots
from prep.agent.plan import Plan, make_plan, make_rephraser, plan_from_dict, plan_to_dict
from prep.agent.research import (
    EvidenceRegistry,
    Progress,
    Rephrase,
    no_progress,
    research_section,
)
from prep.agent.verify import verify_deck
from prep.client.satsat import SatsatPool
from prep.export.figures import choose_figures
from prep.models import JsonModel
from prep.sources import CATALOG
from prep.sources.live import ExternalSources
from prep.templates import QA_KEY, Template

log = logging.getLogger(__name__)

STAGES = ("intake", "plan", "research", "external", "checkpoint", "compose", "verify", "done")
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


def new_job(t: Template, overview: str, *, ask: bool = True) -> Job:
    return Job(Deck(t.name, t.title, overview.strip(), {}, [], ask=ask))


def run_job(
    job: Job,
    t: Template,
    *,
    model: JsonModel | None,
    pool: SatsatPool,
    user: str,
    progress: Progress = no_progress,
    save: Save = _no_save,
    sources: ExternalSources | None = None,
    on_query: OnQuery = no_audit,
) -> Deck:
    """남은 단계를 끝까지 실행한다. 단계마다(조사는 섹션마다) save.
    sources가 없으면 외부 연결 없음. on_query(출처, 낱말)는 외부 검색 직전 (감사 로그)."""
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
            _research(job, pool, user, progress, save, make_rephraser(t, deck.slots, model))
        elif stage == "external":
            progress("external", "", 0, 1)
            run_external(t, deck, sources, on_query=on_query)
        elif stage == "checkpoint":
            progress("checkpoint", "", 0, 1)
            run_checkpoint(t, deck, job.plan, model)
        elif stage == "compose":
            _compose(t, deck, model, progress)
        elif stage == "verify":
            progress("verify", "", 0, 1)
            held = verify_deck(t, deck, pool, user=user)
            trust_questions(t, deck, held)
            apply_edits(deck)  # 사용자가 뺀 문장·정한 순서는 다시 만들어도 따라간다
            deck.summary = pick_summary(t, deck, model)
            _collect_checks(t, deck)
            choose_figures(deck, pool, user, model)  # 화면·내보내기 참고 그림 (P-37)
        # 재시작한 단계는 이어서 한 시간만 더해진다
        deck.timings[stage] = round(deck.timings.get(stage, 0.0) + time.monotonic() - t0, 2)
        job.stage = STAGES[STAGES.index(stage) + 1]
        save(job)
    progress("done", "", 1, 1)
    log.info("deck 섹션 %d 문장 %d 근거 %d 확인필요 %d 시간 %s",
             len(deck.sections), len(deck.all_sentences), len(deck.used_evidence()),
             len(deck.check), deck.timings)  # fmt: skip
    return deck


def _research(
    job: Job, pool: SatsatPool, user: str, progress: Progress, save: Save,
    rephrase: Rephrase | None = None,
) -> None:  # fmt: skip
    deck, plan = job.deck, job.plan
    if plan is None:
        raise ValueError("계획 없이 조사할 수 없습니다.")
    reg = EvidenceRegistry(pool, deck.evidence)
    have = {s.key for s in deck.sections}
    total, done = plan.query_count, 0
    for sp in plan.sections:
        if sp.key not in have:  # 이미 조사한 섹션은 건너뜀 (재시작)
            sec = research_section(sp, pool, reg, user=user, progress=progress, done=done,
                                   total=total, rephrase=rephrase)  # fmt: skip
            deck.sections.append(sec)
            save(job)
        done += len(sp.queries)
    order = {sp.key: i for i, sp in enumerate(plan.sections)}  # 다시 조사한 섹션을 제자리로
    deck.sections.sort(key=lambda s: order.get(s.key, len(order)))
    progress("research", "", total, total)


def _compose(t: Template, deck: Deck, model: JsonModel | None, progress: Progress) -> None:
    deck.check = []  # 확인 필요는 작성·검증마다 새로 모은다 (답을 반영해 다시 만들 때 겹치지 않게)
    internal = [s for s in deck.sections if s.kind == "internal"]
    for i, s in enumerate(internal):
        progress("compose", s.key, i, len(internal))
        compose_section(t, s, model, deck.slots, deck.evidence)
        n = len([c for c in s.claims if c.id not in s.excluded])
        if n and not s.sentences and s.key != QA_KEY:  # 예상 질문은 질문마다 따로 (_collect_checks)
            why = f"샅샅 답변 {n}문장이 섹션 주제와 맞지 않아 쓰지 않음"
            deck.check.append(CheckItem("섹션 제외", s.key, s.title, why))


def build_deck(
    t: Template,
    overview: str,
    *,
    model: JsonModel | None,
    pool: SatsatPool,
    user: str,
    progress: Progress = no_progress,
    sources: ExternalSources | None = None,
) -> Deck:
    """저장 없이 한 번에 (시험·평가용)."""
    return run_job(new_job(t, overview), t, model=model, pool=pool, user=user, progress=progress,
                   sources=sources)  # fmt: skip


def _collect_checks(t: Template, deck: Deck) -> None:
    asked = {q.slot for q in deck.questions if q.kind == "부족"}
    for q in deck.questions:
        if q.status == "defaulted" and not q.same_as:
            label = next((o.label for o in q.options if o.key == q.default), "")
            if q.kind == "부족":
                label = "그 정보 없이 정리"
            why = f"기본값({label})으로 정리함 — 답하면 다시 정리합니다"
            if q.notice and q.default == ALL:  # 지난 사건 섹션, 차수로 안 갈리는 값 (P-29)
                why = "출처별로 모두 넣음 — 한 기준만 필요하면 답하기"
            elif q.notice:
                why = "가장 최근 보고 기준으로 정리함 — 이전 시점 값이 필요하면 답하기"
            deck.check.append(CheckItem("기본값 적용", q.section, q.prompt, why))
    for key in deck.missing_required:
        if key in asked:
            continue
        why = "개요에 없음 — 기본값(칸 없이) 진행"
        deck.check.append(CheckItem("정보 부족", "", t.slot(key).label, why))
    _EXT_ERR = {"unavailable": "연결할 수 없음", "http": "요청이 거부됨(키·한도 확인)",
                "blocked": "허용 목록 밖", "too_large": "응답이 너무 큼"}  # fmt: skip
    for eq in deck.external_queries:
        if eq.status == "error":
            why = f"{CATALOG[eq.source].label}: {_EXT_ERR.get(eq.error, eq.error)}"
            deck.check.append(CheckItem("외부 자료 오류", "live", "실시간 상황(외부)", why))
    for s in deck.sections:
        for server, kind in s.errors.items():
            why = f"{server}: {_ERROR_TEXT.get(kind, kind)}"
            deck.check.append(CheckItem("서버 오류", s.key, s.title, why))
        if s.key == QA_KEY and s.status in ("ok", "no_data"):
            # 예상 질문마다: 답할 근거가 없으면 회의 전에 준비할 것으로
            answered = {x.qa for x in s.sentences}
            for q in s.queries:
                if q not in answered:
                    why = f"{NO_DATA_TEXT} — 회의 전에 답을 준비하세요"
                    deck.check.append(CheckItem("자료 없음", s.key, q, why))
            continue
        if s.status == "blocked" and not set(s.blocked_by) & asked:
            labels = ", ".join(t.slot(k).label for k in s.blocked_by)
            why = f"{labels} 정보가 없어 조사하지 않음"
            deck.check.append(CheckItem("정보 부족", s.key, s.title, why))
        elif s.status in ("no_data", "failed") and s.kind == "internal" and not s.claims:
            # 후보가 있었는데 다 뺀 섹션은 '섹션 제외' 한 줄로 충분
            deck.check.append(CheckItem("자료 없음", s.key, s.title, no_data_reason(s)))
