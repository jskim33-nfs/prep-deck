"""주기 수집형 외부 자료의 로컬 저장소 (암호화 DB, SECURITY 2절).

- 수집기(`sources.collect`)가 정해진 공개 목록을 받아 여기에 넣고, 덱의 external 단계는 **여기서만**
  찾는다 → 덱을 만들 때 사건 낱말이 밖으로 나가지 않는다.
- 같은 자료(출처·키)는 한 번만. 보관 기간(덱 보관 기간과 같게)이 지나면 `purge_expired`가 지운다.
- 로그에는 출처·건수만.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta

from satsat.store.storage import Storage

log = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS external_items (
    source       TEXT NOT NULL,
    key          TEXT NOT NULL,
    published_at TEXT NOT NULL,
    fetched_at   TEXT NOT NULL,
    expires_at   TEXT NOT NULL,
    data         TEXT NOT NULL,
    PRIMARY KEY (source, key)
);
CREATE INDEX IF NOT EXISTS external_items_pub ON external_items(source, published_at);
CREATE TABLE IF NOT EXISTS external_runs (
    source  TEXT PRIMARY KEY,
    at      TEXT NOT NULL,
    status  TEXT NOT NULL,
    count   INTEGER NOT NULL
);
"""


@dataclass(frozen=True)
class Collected:
    """받아 둔 자료 한 건 (출처가 준 글자 그대로)."""

    source: str
    key: str  # 출처 안에서 겹치지 않는 값
    title: str
    url: str
    text: str  # 덱에 보일 본문(그대로) — 공공누리 1유형이 아니면 빈 값
    published_at: str  # ISO
    match_text: str = ""  # 덱과 맞출 때만 쓰는 글(지역·특보 종류 등). 화면에 보이지 않음
    meta: str = ""  # 부처 등 짧은 출처 정보


def _iso(t: datetime) -> str:
    return t.astimezone(UTC).isoformat(timespec="seconds")


def _pub(x: Collected, now: datetime) -> str:
    try:  # 출처마다 시간대가 달라 UTC로 맞춰 둔다 (게시 시각으로 거를 때 문자열 비교)
        return _iso(datetime.fromisoformat(x.published_at))
    except ValueError:
        return _iso(now)


class LocalExternal:
    def __init__(
        self,
        storage: Storage,
        *,
        retention_days: int = 30,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._conn = storage.connect()
        self._lock = threading.Lock()
        self._retention = timedelta(days=retention_days)
        self.now = now
        with self._lock:
            self._conn.execute("PRAGMA secure_delete = ON")
            self._conn.executescript(_SCHEMA)
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def add(self, items: list[Collected]) -> int:
        """새로 들어온 건수 (이미 있는 것은 그대로)."""
        now = self.now()
        with self._lock:
            count = "SELECT COUNT(*) FROM external_items"
            before = self._conn.execute(count).fetchone()[0]
            # 이미 있으면 보관 기한을 늘리고 내용을 새로 받은 것으로 — 출처에 아직 있는 자료(리콜
            # 목록 등)가 덱 보관 기간이 지났다고 지워지지 않게, 출처가 고친 내용·우리 정리 방식이
            # 바뀐 것도 따라가게. 출처에서 빠진 자료는 기한이 지나면 지워진다
            self._conn.executemany(
                "INSERT INTO external_items VALUES (?,?,?,?,?,?) ON CONFLICT(source, key) "
                "DO UPDATE SET expires_at=excluded.expires_at, data=excluded.data",
                [(x.source, x.key, _pub(x, now), _iso(now), _iso(now + self._retention),
                  json.dumps(asdict(x), ensure_ascii=False)) for x in items],
            )  # fmt: skip
            self._conn.commit()
            return self._conn.execute(count).fetchone()[0] - before

    def mark_run(self, source: str, status: str, count: int) -> None:
        with self._lock:
            self._conn.execute("INSERT OR REPLACE INTO external_runs VALUES (?,?,?,?)",
                               (source, _iso(self.now()), status, count))  # fmt: skip
            self._conn.commit()

    def last_run(self, source: str) -> tuple[str, str] | None:
        """(시각, 상태)."""
        with self._lock:
            row = self._conn.execute(
                "SELECT at, status FROM external_runs WHERE source=?", (source,)
            ).fetchone()
        return (row[0], row[1]) if row else None

    def recent(self, source: str, since: datetime, limit: int = 500) -> list[tuple[Collected, str]]:
        """since 뒤에 게시된 자료, 최신 순. (자료, 받은 시각)."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT data, fetched_at FROM external_items WHERE source=? AND published_at>=? "
                "ORDER BY published_at DESC LIMIT ?",
                (source, _iso(since), limit),
            ).fetchall()
        return [(Collected(**json.loads(d)), f) for d, f in rows]

    def purge_expired(self) -> int:
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM external_items WHERE expires_at<=?", (_iso(self.now()),)
            )
            self._conn.commit()
        if cur.rowcount:
            log.info("보관 기간 지난 외부 수집 자료 %d건 삭제", cur.rowcount)
        return cur.rowcount
