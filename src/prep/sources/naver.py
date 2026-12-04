"""네이버 뉴스 검색 (NAVER API HUB, 질의형, R4) — SOURCES 3.1, P-09.

- 결과는 고치지 않고 받은 그대로 저장한다(제목·설명의 `<b>` 강조도 그대로 — 화면이 그릴 때만 처리).
- LLM에 넣지 않는다. 수집 21일 뒤 지운다(`expires_at`). 원문 링크는 http(s)만.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import urlencode, urlsplit

from prep.agent.deck import ExternalItem
from prep.sources.http import ExternalError, ExternalHttp

URL = "https://naverapihub.apigw.ntruss.com/search/v1/news"
DISPLAY = 10
RETENTION = timedelta(days=21)


def _iso(t: datetime) -> str:
    return t.isoformat(timespec="seconds")


def _link(item: dict) -> str:
    for k in ("originallink", "link"):
        v = str(item.get(k) or "").strip()
        p = urlsplit(v)
        if p.scheme in ("http", "https") and p.hostname:
            return v
    return ""


def search_news(
    http: ExternalHttp, key_id: str, key: str, query: str, *, now: datetime, start_no: int = 1
) -> list[ExternalItem]:
    url = f"{URL}?{urlencode({'query': query, 'display': DISPLAY, 'sort': 'date'})}"
    body = http.get(
        "naver_news", url, {"X-NCP-APIGW-API-KEY-ID": key_id, "X-NCP-APIGW-API-KEY": key}
    )
    try:
        items = json.loads(body.decode("utf-8")).get("items")
    except (ValueError, UnicodeDecodeError, AttributeError) as e:
        raise ExternalError("http") from e
    out: list[ExternalItem] = []
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, dict):
            continue
        link = _link(it)
        title = str(it.get("title") or "").strip()
        if not link or not title:
            continue
        try:
            pub = _iso(parsedate_to_datetime(str(it.get("pubDate") or "")))
        except (TypeError, ValueError):
            pub = ""
        out.append(ExternalItem(
            f"X{start_no + len(out)}", "naver_news", "R4", title[:300], link,
            str(it.get("description") or "")[:1000], pub, _iso(now), _iso(now + RETENTION),
        ))  # fmt: skip
    return out
