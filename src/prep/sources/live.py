"""외부 출처 묶음: 허용 목록·키·틀을 맞춰 실제로 부를 수 있는 출처만 연다.

부를 수 있는 출처 = 틀의 external_sources ∩ 설정 허용 목록(PREP_EXTERNAL_SOURCES) ∩ 키가 있는 것
∩ 커넥터가 있는 것. 그 밖의 출처로는 요청이 나가지 않는다(`ExternalHttp`가 한 번 더 막음).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import UTC, datetime

from prep.agent.deck import ExternalItem
from prep.config import ExternalKeys
from prep.sources.http import ExternalError, ExternalHttp, Transport
from prep.sources.naver import search_news
from prep.templates import Template

# 커넥터가 있는 질의형 출처 (주기 수집형은 다음 작업)
QUERY_SOURCES = ("naver_news",)


def _now() -> datetime:
    return datetime.now(UTC)


class ExternalSources:
    def __init__(
        self,
        allowlist: Iterable[str],
        keys: ExternalKeys,
        *,
        transport: Transport | None = None,
        now: Callable[[], datetime] = _now,
    ) -> None:
        self.keys = keys
        self.now = now
        ready = {"naver_news": bool(keys.naver_id and keys.naver_secret)}
        self.allowed = tuple(s for s in allowlist if ready.get(s))
        self.http = ExternalHttp(self.allowed, transport)

    def query_sources(self, t: Template) -> list[str]:
        """이 틀에서 검색어를 보낼 수 있는 질의형 출처."""
        if t.external_query == "off":
            return []
        return [s for s in t.external_sources if s in QUERY_SOURCES and s in self.allowed]

    def search(self, source: str, query: str, start_no: int = 1) -> list[ExternalItem]:
        if source not in self.allowed:
            raise ExternalError("blocked")
        if source == "naver_news":
            return search_news(self.http, self.keys.naver_id, self.keys.naver_secret, query,
                               now=self.now(), start_no=start_no)  # fmt: skip
        raise ExternalError("blocked")
