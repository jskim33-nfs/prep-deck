"""질의형 뉴스 결과 거르기 (P-32, 사용자 2026-12-06 "그대로 가져오지 말고 어느 정도 걸러").

네이버 약관상 결과를 LLM에 넣을 수 없으므로(P-09) **규칙으로만** 고른다. 기사 글은 고치지 않는다.
- 관련 낮음: 제목·요약에 검색 낱말이 충분히 없음(낱말 2개 이상이면 2개 이상, 1개면 그 1개).
  검색어에 흔한 낱말(화재·아파트·태풍 등, GENERIC) 말고 고유한 낱말(제품·재난 이름·지역)이 있으면
  그중 하나는 꼭 있어야 한다 — '아파트'·'화재'만 맞는 주말 사건 모음 기사가 김치냉장고 화재
  브리핑에 들어왔다(2026-12-07)
- 중복: 같은 소식을 여러 언론이 낸 것(제목 두 글자 묶음 겹침 ≥ DUP_SIMILARITY) → 먼저 온 하나만
- 남은 것 중 MAX_KEEP건까지
날짜로는 거르지 않는다(사용자 2026-12-06: 사전 준비 자료라 과거 보도도 쓸모 있다). 대신 게시 시각이
RECENT_DAYS 안이면 '최신 보도', 아니면 '과거 보도 · 약 N개월 전'으로
표시해, 과거 보도가 지금 상황처럼 읽히지 않게 한다(`age_label`).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime

from prep.agent.deck import ExternalItem

MAX_KEEP = 5
RECENT_DAYS = 14
DUP_SIMILARITY = 0.5
# 사건 종류·장소 유형처럼 흔해서 그것만으로는 관련 있다고 보지 않는 낱말
GENERIC = frozenset(
    {  # fmt: skip
        "화재",
        "불",
        "폭발",
        "사고",
        "발생",
        "재난",
        "피해",
        "대응",
        "아파트",
        "주택",
        "주방",
        "공장",
        "건물",
        "상가",
        "창고",
        "지하주차장",
        "주차장",
        "차량",
        "태풍",
        "호우",
        "폭우",
        "집중호우",
        "대설",
        "폭설",
        "한파",
        "폭염",
        "산불",
        "지진",
        "홍수",
        "침수",
        "누출",
    }
)

_TAG = re.compile(r"</?b>|&[a-z#0-9]+;", re.I)
_BRACKET = re.compile(r"\[[^\]]{0,12}\]|【[^】]{0,12}】|\([^)]{0,12}\)")
_KEEP_CHARS = re.compile(r"[^0-9A-Za-z가-힣]")


@dataclass
class NewsFilterResult:
    kept: list[ExternalItem]
    dropped: dict[str, int] = field(default_factory=dict)  # 관련 낮음·중복·많음 → 건수


def _plain(s: str) -> str:
    return _TAG.sub("", s or "")


def _bigrams(title: str) -> set[str]:
    t = _KEEP_CHARS.sub("", _BRACKET.sub("", _plain(title)))
    return {t[i : i + 2] for i in range(len(t) - 1)}


def _similar(a: set[str], b: set[str]) -> bool:
    if not a or not b:
        return False
    return len(a & b) / len(a | b) >= DUP_SIMILARITY


def _when(s: str) -> datetime | None:
    try:
        t = datetime.fromisoformat(s)
    except ValueError:
        return None
    return t if t.tzinfo is not None else None


def _ago(days: int) -> str:
    if days < 60:
        return f"{days}일 전"
    if days < 365:
        return f"약 {days // 30}개월 전"
    return f"약 {days // 365}년 전"


NOT_NEWS = frozenset(
    {"safety_recall", "car_recall"}
)  # 보도가 아닌 자료: 나이 표시를 '리콜 공표'로, 머리 안내에서 뺌


def age_label(published_at: str, fetched_at: str, source: str = "") -> tuple[bool | None, str]:
    """(최신인가, 표시 글). 받은 시각 기준 — 덱을 언제 열어도 같은 말. 시각 모르면 (None, "")."""
    pub, got = _when(published_at), _when(fetched_at)
    if pub is None or got is None:
        return None, ""
    days = max((got - pub).days, 0)
    if source == "safety_recall":
        return days <= RECENT_DAYS, f"리콜 공표 · {_ago(days)}"
    if source == "car_recall":
        return days <= RECENT_DAYS, f"리콜 개시 · {_ago(days)}"
    if days <= RECENT_DAYS:
        return True, f"최신 보도 · {RECENT_DAYS}일 안"
    return False, f"과거 보도 · {_ago(days)}"


def live_age_note(items: list[ExternalItem]) -> str:
    """외부 자료(보도)가 모두 과거 보도면 구획 머리에 한 줄.
    리콜은 오래돼도 회의 재료라 셈에서 뺀다."""
    items = [x for x in items if x.source not in NOT_NEWS]
    ages = [age_label(x.published_at, x.fetched_at)[0] for x in items]
    if items and not any(ages) and False in ages:
        return (f"최근 {RECENT_DAYS}일 안 보도는 없습니다. 아래는 과거 보도로, "
                "지금 상황을 나타내지 않을 수 있습니다.")  # fmt: skip
    return ""


def filter_news(items: list[ExternalItem], query: str) -> NewsFilterResult:
    """items는 받은 차례(최신 먼저) 그대로. query는 보낸 검색어(공개 낱말)."""
    # 가운뎃점·쉼표로 붙은 낱말도 나눈다 ('대설·한파' → 대설, 한파 — 붙은 채로 찾아 다 버린 적 있음)
    words = list(dict.fromkeys(re.findall(r"[0-9A-Za-z가-힣]{2,}", query)))
    need = min(2, len(words))
    key_words = [w for w in words if w not in GENERIC]
    res = NewsFilterResult([])

    def drop(why: str) -> None:
        res.dropped[why] = res.dropped.get(why, 0) + 1

    seen: list[set[str]] = []
    for x in items:
        text = _plain(x.title) + " " + _plain(x.description)
        if (need and sum(1 for w in words if w in text) < need) or (
            key_words and not any(w in text for w in key_words)
        ):
            drop("관련 낮음")
            continue
        grams = _bigrams(x.title)
        if any(_similar(grams, g) for g in seen):
            drop("중복")
            continue
        if len(res.kept) >= MAX_KEEP:
            drop("많음")
            continue
        seen.append(grams)
        res.kept.append(x)
    return res
