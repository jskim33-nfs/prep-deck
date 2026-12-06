"""덱 작업 일꾼: 덱을 한 번에 하나씩 만든다.

샅샅과 같은 GPU 모델을 쓰므로 동시에 돌려도 빨라지지 않는다.

- 진행 상황은 메모리에만 (단계·섹션 key·숫자). 화면은 SSE로 받는다.
- 서버를 다시 켜면 `status='running'` 덱을 저장된 단계부터 이어서 한다.
- 실패하면 덱을 failed로 두고 오류 종류만 남긴다(내용 없음).
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from prep.agent.checkpoint import apply_answers
from prep.agent.edit import REBUILD, rebuild
from prep.agent.pipeline import STAGES, run_job
from prep.client.satsat import SatsatPool
from prep.deckstore import DeckStore
from prep.models import JsonModel
from prep.sources.live import ExternalSources
from prep.templates import Template

log = logging.getLogger(__name__)

EVENT_KEEP_SECONDS = 3600


@dataclass
class Progress:
    events: list[dict] = field(default_factory=list)
    finished: bool = False
    touched: float = field(default_factory=time.monotonic)


class DeckRunner:
    def __init__(
        self,
        store: DeckStore,
        templates: dict[str, Template],
        *,
        model_factory: Callable[[], JsonModel | None],
        pool: SatsatPool,
        sources: ExternalSources | None = None,
        audit: Callable[[str, str, str], None] | None = None,
    ) -> None:
        """sources: 외부 출처(없으면 외부 연결 없음) · audit(사용자, 행동, 대상): 감사 로그."""
        self.sources = sources
        self.audit = audit
        self.store = store
        self.templates = templates
        self.model_factory = model_factory
        self.pool = pool
        self._q: queue.Queue[tuple[str, str] | None] = queue.Queue()
        self._cond = threading.Condition()
        self._progress: dict[str, Progress] = {}
        self._thread: threading.Thread | None = None

    # ── 진행 ──

    def _emit(self, deck_id: str, event: dict) -> None:
        with self._cond:
            p = self._progress.setdefault(deck_id, Progress())
            p.events.append(event)
            p.touched = time.monotonic()
            if event["stage"] in ("done", "failed"):
                p.finished = True
            self._cond.notify_all()

    def events_since(self, deck_id: str, start: int, timeout: float) -> tuple[list[dict], bool]:
        """start번째 이후 사건. 새 사건이 없으면 timeout까지 기다린다. (사건들, 끝났나)"""
        with self._cond:
            p = self._progress.get(deck_id)
            if p is None or (len(p.events) <= start and not p.finished):
                self._cond.wait(timeout)
                p = self._progress.get(deck_id)
            if p is None:
                return [], False
            return p.events[start:], p.finished

    def known(self, deck_id: str) -> bool:
        with self._cond:
            return deck_id in self._progress

    # ── 일 ──

    def submit(self, deck_id: str, owner: str) -> None:
        # 다시 만들기(질문 답 등)는 진행 기록을 새로 — 지난번 'done'이 남아 있으면 화면이 곧바로
        # 끝난 줄 알고 다시 불러오기를 되풀이하다 속도 제한에 걸려 멈췄다 (2026-12-07 시연 녹화)
        with self._cond:
            old = self._progress.get(deck_id)
            if old is not None and old.finished:
                self._progress[deck_id] = Progress()
        self._emit(deck_id, {"stage": "queued", "section": "", "i": 0, "n": 0,
                             "waiting": self._q.qsize()})  # fmt: skip
        self._q.put((deck_id, owner))

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="prep-deck", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._q.put(None)

    def resume_unfinished(self) -> int:
        items = self.store.unfinished()
        for deck_id, owner in items:
            self.submit(deck_id, owner)
        if items:
            log.info("이어서 할 덱 %d개", len(items))
        return len(items)

    def _loop(self) -> None:
        while (item := self._q.get()) is not None:
            self.run_one(*item)
            self._forget_old()

    def run_one(self, deck_id: str, owner: str) -> None:
        job = self.store.get(deck_id, owner)
        if job is None:
            return
        t = self.templates.get(job.deck.template)
        titles = {s.key: s.title for s in t.sections} if t else {}

        def progress(stage: str, section: str, i: int, n: int) -> None:
            self._emit(deck_id, {"stage": stage, "section": titles.get(section, ""), "i": i,
                                 "n": n})  # fmt: skip

        def on_query(source: str, text: str) -> None:
            if self.audit:  # 보낸 낱말은 감사 로그에 (앱 로그에는 남기지 않음)
                self.audit(owner, "external_query", f"{deck_id}:{source}:{text}")

        try:
            if t is None:
                raise LookupError("틀이 없습니다.")
            model = self.model_factory()
            while True:
                answers = self.store.take_answers(deck_id)
                if answers:  # 질문 답 → 다시 시작할 단계부터 (영향받은 섹션만 다시 조사)
                    stages: list[str | None] = []
                    for k in [k for k in answers if k.startswith(REBUILD)]:  # 섹션 다시 만들기
                        answers.pop(k)
                        st, job.plan = rebuild(t, job.deck, job.plan, k[len(REBUILD) :], model)
                        stages.append(st)
                    if answers:
                        st, job.plan = apply_answers(t, job.deck, job.plan, answers, model)
                        stages.append(st)
                    stage = min((s for s in stages if s), key=STAGES.index, default=None)
                    if stage and STAGES.index(stage) < STAGES.index(job.stage):
                        job.stage = stage  # 이미 지난 단계면 거기서부터 다시
                    self.store.save(deck_id, job)
                if job.done:
                    break
                run_job(job, t, model=model, pool=self.pool, user=owner, progress=progress,
                        save=lambda j: self.store.save(deck_id, j), sources=self.sources,
                        on_query=on_query)  # fmt: skip
            self.store.save(deck_id, job, status="done")
            self._emit(deck_id, {"stage": "done", "section": "", "i": 1, "n": 1})
        except Exception as e:  # noqa: BLE001 — 덱 하나가 실패해도 일꾼은 계속
            log.warning("deck %s 실패 (%s)", deck_id[:8], type(e).__name__)
            self.store.mark_failed(deck_id)
            self._emit(deck_id, {"stage": "failed", "section": "", "i": 0, "n": 0})

    def _forget_old(self) -> None:
        now = time.monotonic()
        with self._cond:
            for k in [k for k, p in self._progress.items()
                      if p.finished and now - p.touched > EVENT_KEEP_SECONDS]:  # fmt: skip
                del self._progress[k]
