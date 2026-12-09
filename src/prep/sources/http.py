"""외부 요청이 지나는 유일한 길 (SECURITY 4절).

- 허용 목록(설정 `PREP_EXTERNAL_SOURCES`)에 있는 출처만, 그 출처의 정해진 호스트에만, https로만.
- 리디렉트를 따라가지 않는다(허용 목록 밖으로 새지 않게). 응답 크기 상한.
- 로그에는 출처 이름·상태 코드·바이트 수만 (URL·질의어 금지).
- 시험에서는 `transport`를 바꿔 끼워 나가는 요청을 가로채 검사한다.
"""

from __future__ import annotations

import logging
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable, Mapping
from urllib.parse import urlsplit

log = logging.getLogger(__name__)

# 출처 → 요청할 수 있는 호스트 (SOURCES.md)
HOSTS: dict[str, str] = {
    "naver_news": "naverapihub.apigw.ntruss.com",
    "kma_warning": "apis.data.go.kr",
    "policy_news": "apis.data.go.kr",
    "safety_sms": "www.safetydata.go.kr",
    "safety_recall": "www.safetykorea.kr",
    "car_recall": "www.data.go.kr",  # 차종별 리콜 공개 파일 (데이터셋 번호만 보냄)
}
MAX_BYTES = 2_000_000
SOURCE_MAX_BYTES = {
    "safety_recall": 12_000_000,  # 리콜 전체 목록 한 번에 (2026-12 약 6MB)
    "car_recall": 12_000_000,
}  # 차종별 리콜 CSV (2026-12 약 4MB)
TIMEOUT = 10.0
SOURCE_TIMEOUT = {"safety_recall": 60.0, "car_recall": 60.0}

# (url, headers, timeout) → (상태 코드, 본문)
Transport = Callable[[str, Mapping[str, str], float], tuple[int, bytes]]


class ExternalError(RuntimeError):
    """외부 요청 실패. kind: blocked | unavailable | http | too_large."""

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None  # 리디렉트 응답은 그대로 오류로


_OPENER = urllib.request.build_opener(_NoRedirect)


def urllib_transport(url: str, headers: Mapping[str, str], timeout: float) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers=dict(headers), method="GET")
    try:
        with _OPENER.open(req, timeout=timeout) as r:
            body = r.read(max(MAX_BYTES, *SOURCE_MAX_BYTES.values()) + 1)
            return r.status, body
    except urllib.error.HTTPError as e:
        return e.code, b""
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise ExternalError("unavailable") from e


class ExternalHttp:
    def __init__(self, allowed: Iterable[str], transport: Transport | None = None) -> None:
        self.allowed = frozenset(a for a in allowed if a in HOSTS)
        self._transport = transport or urllib_transport

    def get(self, source: str, url: str, headers: Mapping[str, str] | None = None) -> bytes:
        parts = urlsplit(url)
        if (
            source not in self.allowed
            or parts.scheme != "https"
            or parts.hostname != HOSTS[source]
            or parts.port not in (None, 443)
            or parts.username
            or parts.password
        ):
            log.warning("외부 요청 거부 (%s)", source if source in HOSTS else "?")
            raise ExternalError("blocked")
        status, body = self._transport(url, headers or {}, SOURCE_TIMEOUT.get(source, TIMEOUT))
        log.info("외부 %s 상태 %d 바이트 %d", source, status, len(body))
        if len(body) > SOURCE_MAX_BYTES.get(source, MAX_BYTES):
            raise ExternalError("too_large")
        if status != 200:
            raise ExternalError("http")
        return body
