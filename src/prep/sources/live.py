"""외부 출처 묶음: 허용 목록·키·틀을 맞춰 실제로 부를 수 있는 출처만 연다.

부를 수 있는 출처 = 틀의 external_sources ∩ 설정 허용 목록(PREP_EXTERNAL_SOURCES) ∩ 키가 있는 것
∩ 커넥터가 있는 것. 그 밖의 출처로는 요청이 나가지 않는다(`ExternalHttp`가 한 번 더 막음).

- 질의형(naver_news): 덱마다 검색어를 보낸다 (`search`).
- 주기 수집형(kma_warning·policy_news·safety_sms): `collect_all`이 정해진 목록만 받아
  로컬 저장소에 두고, 덱은 `match`로 저장소에서만 고른다.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime, timedelta

from prep.agent.deck import ExternalItem
from prep.config import ExternalKeys
from prep.sources.collect import (
    FETCHERS,
    MATCH_HOURS,
    MATCH_LIMIT,
    match_words,
    matched_units,
    matches,
)
from prep.sources.http import ExternalError, ExternalHttp, Transport
from prep.sources.local import LocalExternal
from prep.sources.naver import search_news
from prep.templates import Template

log = logging.getLogger(__name__)

QUERY_SOURCES = ("naver_news",)
COLLECT_SOURCES = tuple(FETCHERS)


def _now() -> datetime:
    return datetime.now(UTC)


class ExternalSources:
    def __init__(
        self,
        allowlist: Iterable[str],
        keys: ExternalKeys,
        *,
        local: LocalExternal | None = None,
        transport: Transport | None = None,
        now: Callable[[], datetime] = _now,
    ) -> None:
        self.keys = keys
        self.now = now
        self.local = local
        ready = {
            "naver_news": bool(keys.naver_id and keys.naver_secret),
            "kma_warning": bool(keys.data_go_kr and local),
            "policy_news": bool(keys.data_go_kr and local),
            "safety_sms": bool(keys.safetydata and local),
        }
        self.allowed = tuple(s for s in allowlist if ready.get(s))
        self.http = ExternalHttp(self.allowed, transport)

    def query_sources(self, t: Template) -> list[str]:
        """이 틀에서 검색어를 보낼 수 있는 질의형 출처."""
        if t.external_query == "off":
            return []
        return [s for s in t.external_sources if s in QUERY_SOURCES and s in self.allowed]

    def collect_sources(self, t: Template | None = None) -> list[str]:
        names = t.external_sources if t else COLLECT_SOURCES
        return [s for s in names if s in COLLECT_SOURCES and s in self.allowed]

    def connected(self, t: Template) -> list[str]:
        return [*self.query_sources(t), *self.collect_sources(t)]

    def search(self, source: str, query: str, start_no: int = 1) -> list[ExternalItem]:
        if source not in self.allowed:
            raise ExternalError("blocked")
        if source == "naver_news":
            return search_news(self.http, self.keys.naver_id, self.keys.naver_secret, query,
                               now=self.now(), start_no=start_no)  # fmt: skip
        raise ExternalError("blocked")

    # ── 주기 수집형 ──

    def collect_all(self) -> dict[str, int]:
        """허용된 주기 수집 출처마다 목록을 받아 저장. 출처 → 새로 들어온 건수(-1 = 실패)."""
        out: dict[str, int] = {}
        if self.local is None:
            return out
        for src in self.collect_sources():
            try:
                key = self.keys.safetydata if src == "safety_sms" else self.keys.data_go_kr
                items = FETCHERS[src](self.http, key, self.now())
                n = self.local.add(items)
                self.local.mark_run(src, "ok", n)
                out[src] = n
            except ExternalError as e:
                self.local.mark_run(src, e.kind, 0)
                out[src] = -1
            log.info("수집 %s 새 자료 %d", src, out[src])
        return out

    def match(
        self, source: str, slots: Mapping[str, str], start_no: int = 1
    ) -> tuple[str, list[ExternalItem], str] | None:
        """받아 둔 목록에서 고르기 (외부 요청 없음). (고른 낱말, 자료, 마지막 수집 시각)."""
        if self.local is None or source not in self.allowed:
            return None
        words = match_words(source, slots)
        if words is None:
            return None
        region, topic = words
        since = self.now() - timedelta(hours=MATCH_HOURS)
        picked = [(x, f) for x, f in self.local.recent(source, since) if matches(x, region, topic)]
        items = []
        for i, (x, f) in enumerate(picked[:MATCH_LIMIT]):
            # 기상특보: 고른 단위만 원문 그대로 발췌 (정책뉴스는 부제 그대로)
            units = matched_units(x, region, topic)
            text = "\n".join(units) if source == "kma_warning" else x.text
            items.append(ExternalItem(f"X{start_no + i}", source, "R3", x.title, x.url, text,
                                      x.published_at, f, "", x.meta))  # fmt: skip
        run = self.local.last_run(source)
        label = " · ".join(filter(None, [" ".join(region[:1]), "·".join(topic)]))
        return label, items, run[0] if run else ""
