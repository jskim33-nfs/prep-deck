"""질의형 뉴스 결과 거르기 (P-32) — 규칙만, 합성 기사."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from prep.agent.deck import ExternalItem, ExternalQuery, filtered_note
from prep.sources.news_filter import MAX_KEEP, filter_news

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
Q = "태풍 '도래솔' 누리도"


def _item(n: int, title: str, desc: str = "", days: float = 1) -> ExternalItem:
    when = (NOW - timedelta(days=days)).isoformat()
    return ExternalItem(f"X{n}", "naver_news", "R4", title, f"https://news.example/{n}",
                        description=desc, published_at=when)  # fmt: skip


def test_drops_unrelated_old_and_duplicates() -> None:
    items = [
        _item(1, "<b>태풍</b> 도래솔 누리도 상륙 임박", "강풍 주의"),
        _item(2, "[속보] 태풍 도래솔 누리도 상륙 임박", "다른 언론"),  # 같은 소식
        _item(3, "태풍 소식 모음", "날씨 일반"),  # 낱말 하나뿐
        _item(4, "도래솔 누리도 피해 집계", "태풍 지나간 뒤", days=30),  # 오래됨
        _item(5, "누리도, 태풍 도래솔 대비 비상근무", ""),
    ]
    res = filter_news(items, Q, NOW)
    assert [x.id for x in res.kept] == ["X1", "X5"]
    assert res.dropped == {"중복": 1, "관련 낮음": 1, "오래됨": 1}
    # 기사 글은 고치지 않는다
    assert res.kept[0].title == "<b>태풍</b> 도래솔 누리도 상륙 임박"


def test_keeps_at_most_max_and_unknown_time() -> None:
    heads = ["항만 선박 대피", "학교 휴업 결정", "항공편 결항 속출", "농작물 피해 우려",
             "정전 가구 복구", "도로 통제 구간", "해안 침수 경보", "산사태 위험 지역"]  # fmt: skip
    items = [_item(i, f"태풍 도래솔 {h}", days=0.1) for i, h in enumerate(heads)]
    items[0].published_at = ""  # 시각 모름 → 둔다
    res = filter_news(items, Q, NOW)
    assert len(res.kept) == MAX_KEEP and res.dropped == {"많음": 3}


def test_filtered_note() -> None:
    q = ExternalQuery("naver_news", Q, status="sent", count=2, received=5,
                      dropped={"중복": 2, "관련 낮음": 1})  # fmt: skip
    assert filtered_note(q) == "받은 5건 중 2건 — 중복 2·관련 낮음 1"
    assert filtered_note(ExternalQuery("naver_news", Q, status="sent", count=3)) == ""
