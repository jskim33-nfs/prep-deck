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
    MIN_HOURS,
    RECALL_SOURCES,
    car_matches,
    match_words,
    matched_units,
    matches,
    recall_matches,
)
from prep.sources.http import ExternalError, ExternalHttp, Transport
from prep.sources.local import LocalExternal
from prep.sources.naver import search_news
from prep.templates import Template

log = logging.getLogger(__name__)

QUERY_SOURCES = ("naver_news",)
RECALL_SINCE = datetime(2000, 1, 1, tzinfo=UTC)
RECALL_SCAN = 20_000  # 리콜 전체 목록 (2026-12 약 4,300건)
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
            "safety_recall": bool(keys.safetykorea and local),
            "car_recall": bool(local),  # 인증키 없음 (공공데이터포털 공개 파일)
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
        keys = {"safety_sms": self.keys.safetydata, "safety_recall": self.keys.safetykorea}
        for src in self.collect_sources():
            if src in MIN_HOURS and self._fresh(src, MIN_HOURS[src]):
                continue  # 하루 한 번이면 되는 출처 (리콜 전체 목록)
            try:
                items = FETCHERS[src](self.http, keys.get(src, self.keys.data_go_kr), self.now())
                n = self.local.add(items)
                self.local.mark_run(src, "ok", n)
                out[src] = n
            except ExternalError as e:
                self.local.mark_run(src, e.kind, 0)
                out[src] = -1
            log.info("수집 %s 새 자료 %d", src, out[src])
        return out

    def _fresh(self, source: str, hours: int) -> bool:
        run = self.local.last_run(source) if self.local else None
        if run is None or run[1] != "ok":
            return False
        try:
            at = datetime.fromisoformat(run[0])
        except ValueError:
            return False
        return self.now() - at < timedelta(hours=hours)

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
        if source == "safety_recall":  # 리콜은 기간 없이 (오래된 리콜도 그 제품이면 회의 재료)
            rows = self.local.recent(source, RECALL_SINCE, limit=RECALL_SCAN)
            picked = [(x, f) for x, f in rows if recall_matches(x, region, topic)]
        elif source == "car_recall":  # 차명이 맞는 것, 사유에 '화재'가 든 리콜을 앞에 (최신순 유지)
            rows = self.local.recent(source, RECALL_SINCE, limit=RECALL_SCAN)
            picked = [(x, f) for x, f in rows if car_matches(x, region)]
            picked.sort(key=lambda p: "화재" not in p[0].text)
        else:
            since = self.now() - timedelta(hours=MATCH_HOURS)
            rows = self.local.recent(source, since)
            picked = [(x, f) for x, f in rows if matches(x, region, topic)]
        items = []
        for i, (x, f) in enumerate(picked[:MATCH_LIMIT]):
            # 기상특보: 고른 단위만 원문 그대로 발췌 (그 밖은 받은 본문 그대로)
            kma = source == "kma_warning"
            text = "\n".join(matched_units(x, region, topic)) if kma else x.text
            items.append(ExternalItem(f"X{start_no + i}", source, "R3", x.title, x.url, text,
                                      x.published_at, f, "", x.meta))  # fmt: skip
        run = self.local.last_run(source)
        if source in RECALL_SOURCES:
            label = " · ".join(filter(None, ["·".join(topic), "·".join(region)]))
        else:
            label = " · ".join(filter(None, [" ".join(region[:1]), "·".join(topic)]))
        return label, items, run[0] if run else ""
