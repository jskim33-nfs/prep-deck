"""덱 저장소: 덱 작업 상태를 암호화 DB(SQLCipher, 샅샅 Storage)에 둔다 (SECURITY 2절).

- 덱 상태(개요·칸·계획·조사 결과·문장·확인 필요) 전체를 JSON 한 칸에 — DB 파일 전체가 암호화된다.
  평문 파일·임시 파일을 만들지 않는다.
- 덱 ID는 추측할 수 없는 난수(128비트). **만든 사람만** 읽고 지운다: 다른 사람의 덱은 '없음'으로
  돌려준다(있는지조차 알리지 않음).
- 단계 기록(deck_steps)에는 단계·상태·시각·초만 (ARCHITECTURE 7절 Step).
- 보관 기간(PREP_RETENTION_DAYS, Q3 기본 30일)이 지난 덱은 `purge_expired`가 지운다.
  외부 자료 중 출처 약관상 더 일찍 지워야 하는 것(네이버 뉴스 21일, P-09)은 덱에서 그 결과만 지운다
  (`ext_expires_at` = 덱 안 외부 자료의 가장 이른 삭제 시각).
- 로그에는 덱 ID 앞 8글자·단계·숫자만.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from satsat.store.storage import Storage

from prep.agent.pipeline import Job

log = logging.getLogger(__name__)

DECK_ID_RE = re.compile(r"^[0-9a-f]{32}$")
STATUSES = ("running", "done", "failed")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS decks (
    id          TEXT PRIMARY KEY,
    owner       TEXT NOT NULL,
    template    TEXT NOT NULL,
    stage       TEXT NOT NULL,
    status      TEXT NOT NULL,
    state       TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    expires_at  TEXT NOT NULL,
    ext_expires_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS decks_owner ON decks(owner, created_at);
CREATE TABLE IF NOT EXISTS deck_answers (
    deck_id     TEXT NOT NULL REFERENCES decks(id) ON DELETE CASCADE,
    qid         TEXT NOT NULL,
    answer      TEXT NOT NULL,
    at          TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS deck_steps (
    deck_id     TEXT NOT NULL REFERENCES decks(id) ON DELETE CASCADE,
    stage       TEXT NOT NULL,
    status      TEXT NOT NULL,
    at          TEXT NOT NULL
);
"""


@dataclass(frozen=True)
class DeckInfo:
    """목록용 (개요는 앞부분만 — 만든 사람 화면에만 쓴다)."""

    id: str
    template: str
    title: str
    stage: str
    status: str
    created_at: str
    updated_at: str
    overview_head: str


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(t: datetime) -> str:
    return t.astimezone(UTC).isoformat(timespec="seconds")


def _ext_expires(job: Job) -> str:
    times = [datetime.fromisoformat(x.expires_at) for x in job.deck.external if x.expires_at]
    return _iso(min(times)) if times else ""


def drop_expired_external(job: Job, now: datetime) -> int:
    """보관 기간이 지난 외부 자료를 덱에서 뺀다. 보낸 낱말·시각은 남기고 '지움' 표시."""
    d = job.deck
    gone = [x for x in d.external if x.expires_at and datetime.fromisoformat(x.expires_at) <= now]
    if not gone:
        return 0
    d.external = [x for x in d.external if x not in gone]
    for q in d.external_queries:
        if any(x.source == q.source for x in gone):
            q.purged = True
    return len(gone)


class DeckStore:
    def __init__(
        self, storage: Storage, *, retention_days: int = 30, now: Callable[[], datetime] = _now
    ) -> None:
        self._conn = storage.connect()
        self._lock = threading.Lock()
        self._retention = timedelta(days=retention_days)
        self._now = now
        with self._lock:
            self._conn.execute("PRAGMA secure_delete = ON")  # 지운 덱의 쪽을 0으로 덮음
            self._conn.executescript(_SCHEMA)
            cols = {r[1] for r in self._conn.execute("PRAGMA table_info(decks)")}
            if "ext_expires_at" not in cols:  # 외부 자료 전에 만든 DB
                self._conn.execute(
                    "ALTER TABLE decks ADD COLUMN ext_expires_at TEXT NOT NULL DEFAULT ''"
                )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ── 쓰기 ──

    def create(self, owner: str, job: Job) -> str:
        deck_id = secrets.token_hex(16)
        now = self._now()
        with self._lock:
            self._conn.execute(
                "INSERT INTO decks VALUES (?,?,?,?,?,?,?,?,?,?)",
                (deck_id, owner, job.deck.template, job.stage, "running",
                 json.dumps(job.to_dict(), ensure_ascii=False), _iso(now), _iso(now),
                 _iso(now + self._retention), _ext_expires(job)),
            )  # fmt: skip
            self._step(deck_id, job.stage, "running")
            self._conn.commit()
        log.info("deck %s 생성", deck_id[:8])
        return deck_id

    def save(self, deck_id: str, job: Job, *, status: str | None = None) -> None:
        status = status or ("done" if job.done else "running")
        if status not in STATUSES:
            raise ValueError("알 수 없는 상태")
        with self._lock:
            cur = self._conn.execute(
                "UPDATE decks SET stage=?, status=?, state=?, updated_at=?, ext_expires_at=? "
                "WHERE id=?",
                (job.stage, status, json.dumps(job.to_dict(), ensure_ascii=False),
                 _iso(self._now()), _ext_expires(job), deck_id),
            )  # fmt: skip
            if cur.rowcount != 1:
                raise KeyError("덱이 없습니다.")
            self._step(deck_id, job.stage, status)
            self._conn.commit()

    def add_answers(self, deck_id: str, owner: str, answers: dict[str, str]) -> bool:
        """질문 답 받기 (만든 사람만). 일꾼이 덱 작업 사이에 꺼내 반영한다.

        끝난 덱은 다시 running이 된다."""
        if not DECK_ID_RE.match(deck_id):
            return False
        now = _iso(self._now())
        with self._lock:
            row = self._conn.execute(
                "SELECT status FROM decks WHERE id=? AND owner=? AND expires_at>?",
                (deck_id, owner, now),
            ).fetchone()
            if row is None:
                return False
            self._conn.executemany(
                "INSERT INTO deck_answers VALUES (?,?,?,?)",
                [(deck_id, q, a, now) for q, a in answers.items()],
            )
            self._conn.execute("UPDATE decks SET status='running', updated_at=? WHERE id=?",
                               (now, deck_id))  # fmt: skip
            self._step(deck_id, "answers", "running")
            self._conn.commit()
        return True

    def edit_done(self, deck_id: str, owner: str, fn: Callable[[Job], None]) -> str:
        """다 만든 덱을 사람이 다듬기(문장 빼기·순서). 읽기·확인·저장을 한 잠금 안에서 —
        일꾼이 같은 덱을 다시 만드는 중이면 고치지 않는다. 결과: ok · missing · busy."""
        if not DECK_ID_RE.match(deck_id):
            return "missing"
        with self._lock:
            row = self._conn.execute(
                "SELECT state, status FROM decks WHERE id=? AND owner=? AND expires_at>?",
                (deck_id, owner, _iso(self._now())),
            ).fetchone()
            if row is None:
                return "missing"
            pending = self._conn.execute(
                "SELECT 1 FROM deck_answers WHERE deck_id=? LIMIT 1", (deck_id,)
            ).fetchone()
            if row[1] != "done" or pending:
                return "busy"
            job = Job.from_dict(json.loads(row[0]))
            fn(job)  # 잘못된 편집이면 예외 → 저장하지 않음
            self._conn.execute(
                "UPDATE decks SET state=?, updated_at=? WHERE id=?",
                (json.dumps(job.to_dict(), ensure_ascii=False), _iso(self._now()), deck_id),
            )
            self._step(deck_id, "edit", "done")
            self._conn.commit()
        return "ok"

    def take_answers(self, deck_id: str) -> dict[str, str]:
        """쌓인 답을 꺼내고 지운다 (같은 질문은 마지막 답)."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT qid, answer FROM deck_answers WHERE deck_id=? ORDER BY rowid", (deck_id,)
            ).fetchall()
            self._conn.execute("DELETE FROM deck_answers WHERE deck_id=?", (deck_id,))
            self._conn.commit()
        return dict(rows)

    def mark_failed(self, deck_id: str) -> None:
        with self._lock:
            self._conn.execute("UPDATE decks SET status='failed', updated_at=? WHERE id=?",
                               (_iso(self._now()), deck_id))  # fmt: skip
            self._step(deck_id, "", "failed")
            self._conn.commit()
        log.info("deck %s 실패로 표시", deck_id[:8])

    def _step(self, deck_id: str, stage: str, status: str) -> None:
        self._conn.execute("INSERT INTO deck_steps VALUES (?,?,?,?)",
                           (deck_id, stage, status, _iso(self._now())))  # fmt: skip

    # ── 읽기 (만든 사람만) ──

    def get(self, deck_id: str, owner: str) -> Job | None:
        if not DECK_ID_RE.match(deck_id):
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT state FROM decks WHERE id=? AND owner=? AND expires_at>?",
                (deck_id, owner, _iso(self._now())),
            ).fetchone()
        return Job.from_dict(json.loads(row[0])) if row else None

    def info(self, deck_id: str, owner: str) -> dict | None:
        """상태·시각 (내용 없음)."""
        if not DECK_ID_RE.match(deck_id):
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT status, stage, created_at, updated_at, expires_at FROM decks "
                "WHERE id=? AND owner=? AND expires_at>?",
                (deck_id, owner, _iso(self._now())),
            ).fetchone()
        if row is None:
            return None
        keys = ("status", "stage", "created_at", "updated_at", "expires_at")
        return dict(zip(keys, row, strict=True))

    def status(self, deck_id: str, owner: str) -> str | None:
        i = self.info(deck_id, owner)
        return i["status"] if i else None

    def list(self, owner: str, limit: int = 100) -> list[DeckInfo]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, template, stage, status, created_at, updated_at, state FROM decks "
                "WHERE owner=? AND expires_at>? ORDER BY created_at DESC LIMIT ?",
                (owner, _iso(self._now()), limit),
            ).fetchall()
        out: list[DeckInfo] = []
        for did, tmpl, stage, status, created, updated, state in rows:
            deck = json.loads(state)["deck"]
            out.append(DeckInfo(did, tmpl, deck["title"], stage, status, created, updated,
                                deck["overview"][:40]))  # fmt: skip
        return out

    def unfinished(self) -> list[tuple[str, str]]:
        """재시작 때 이어서 할 덱 (id, 만든 사람)."""
        with self._lock:
            return [
                (r[0], r[1])
                for r in self._conn.execute(
                    "SELECT id, owner FROM decks WHERE status='running' AND expires_at>? "
                    "ORDER BY created_at",
                    (_iso(self._now()),),
                ).fetchall()
            ]

    # ── 지우기 ──

    def delete(self, deck_id: str, owner: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM decks WHERE id=? AND owner=?", (deck_id, owner))
            self._conn.commit()
        return cur.rowcount == 1

    def purge_expired(self) -> int:
        now = self._now()
        with self._lock:
            cur = self._conn.execute("DELETE FROM decks WHERE expires_at<=?", (_iso(now),))
            rows = self._conn.execute(
                "SELECT id, state FROM decks WHERE ext_expires_at!='' AND ext_expires_at<=?",
                (_iso(now),),
            ).fetchall()
            dropped = 0
            for deck_id, state in rows:
                job = Job.from_dict(json.loads(state))
                dropped += drop_expired_external(job, now)
                self._conn.execute(
                    "UPDATE decks SET state=?, ext_expires_at=? WHERE id=?",
                    (json.dumps(job.to_dict(), ensure_ascii=False), _ext_expires(job), deck_id),
                )
            self._conn.commit()
            if dropped:
                log.info("보관 기간 지난 외부 자료 %d건 삭제", dropped)
            # WAL에 남은 지운 쪽도 정리 (SQLCipher라 원래 암호문이지만 보관 기간 뜻대로)
            self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        if cur.rowcount:
            log.info("보관 기간 지난 덱 %d개 삭제", cur.rowcount)
        return cur.rowcount
