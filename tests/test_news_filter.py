"""질의형 뉴스 결과 거르기 (P-32) — 규칙만, 합성 기사."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from prep.agent.deck import ExternalItem, ExternalQuery, filtered_note
from prep.sources.news_filter import MAX_KEEP, age_label, filter_news, live_age_note

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
Q = "태풍 '도래솔' 누리도"


def _item(n: int, title: str, desc: str = "", days: float = 1) -> ExternalItem:
    when = (NOW - timedelta(days=days)).isoformat()
    return ExternalItem(f"X{n}", "naver_news", "R4", title, f"https://news.example/{n}",
                        description=desc, published_at=when)  # fmt: skip


def test_drops_unrelated_and_duplicates_but_keeps_old() -> None:
    items = [
        _item(1, "<b>태풍</b> 도래솔 누리도 상륙 임박", "강풍 주의"),
        _item(2, "[속보] 태풍 도래솔 누리도 상륙 임박", "다른 언론"),  # 같은 소식
        _item(3, "태풍 소식 모음", "날씨 일반"),  # 낱말 하나뿐
        _item(4, "도래솔 누리도 피해 집계", "태풍 지나간 뒤", days=30),  # 과거 보도도 둔다
        _item(5, "누리도, 태풍 도래솔 대비 비상근무", ""),
    ]
    res = filter_news(items, Q)
    assert [x.id for x in res.kept] == ["X1", "X4", "X5"]
    assert res.dropped == {"중복": 1, "관련 낮음": 1}
    # 기사 글은 고치지 않는다
    assert res.kept[0].title == "<b>태풍</b> 도래솔 누리도 상륙 임박"


def test_keeps_at_most_max_and_unknown_time() -> None:
    heads = ["항만 선박 대피", "학교 휴업 결정", "항공편 결항 속출", "농작물 피해 우려",
             "정전 가구 복구", "도로 통제 구간", "해안 침수 경보", "산사태 위험 지역"]  # fmt: skip
    items = [_item(i, f"태풍 도래솔 {h}", days=0.1) for i, h in enumerate(heads)]
    items[0].published_at = ""  # 시각 모름 → 둔다
    res = filter_news(items, Q)
    assert len(res.kept) == MAX_KEEP and res.dropped == {"많음": 3}


def test_filtered_note() -> None:
    q = ExternalQuery("naver_news", Q, status="sent", count=2, received=5,
                      dropped={"중복": 2, "관련 낮음": 1})  # fmt: skip
    assert filtered_note(q) == "받은 5건 중 2건 — 중복 2·관련 낮음 1"
    assert filtered_note(ExternalQuery("naver_news", Q, status="sent", count=3)) == ""


def test_age_label_marks_recent_and_past_reports() -> None:
    got = NOW.isoformat()
    assert age_label((NOW - timedelta(days=3)).isoformat(), got) == (True, "최신 보도 · 14일 안")
    old, text = age_label((NOW - timedelta(days=280)).isoformat(), got)
    assert old is False and text == "과거 보도 · 약 9개월 전"
    assert age_label((NOW - timedelta(days=800)).isoformat(), got)[1].startswith(
        "과거 보도 · 약 2년 전"
    )
    assert age_label("", got) == (None, "")
    # 리콜은 보도가 아니라 '리콜 공표'로, 오래된 리콜만 있어도 '과거 보도' 안내는 없음
    rec = (NOW - timedelta(days=2200)).isoformat()
    assert age_label(rec, got, "safety_recall") == (False, "리콜 공표 · 약 6년 전")
    r = _item(9, "r", days=2200)
    r.source, r.fetched_at = "safety_recall", got
    assert live_age_note([r]) == ""
    # 모두 과거 보도면 구획 머리에 한 줄, 최신이 하나라도 있으면 없음
    olds = [_item(1, "a", days=100), _item(2, "b", days=40)]
    for x in olds:
        x.fetched_at = got
    assert live_age_note(olds).startswith("최근 14일 안 보도는 없습니다")
    fresh = _item(3, "c", days=1)
    fresh.fetched_at = got
    assert live_age_note([*olds, fresh]) == ""


def test_generic_words_alone_are_not_enough() -> None:
    # '아파트'·'화재'만 맞는 사건 모음 기사는 김치냉장고 브리핑에 넣지 않는다
    items = [_item(1, "주말 아파트 화재 잇따라", "곳곳에서 화재"),
             _item(2, "아파트 김치냉장고 화재 원인 조사", "")]  # fmt: skip
    res = filter_news(items, "아파트 주방 김치냉장고 화재")
    assert [x.id for x in res.kept] == ["X2"] and res.dropped == {"관련 낮음": 1}
    # 흔한 낱말뿐인 검색어면 그 규칙은 쓰지 않는다
    assert len(filter_news(items, "아파트 화재").kept) == 2


def test_query_words_split_on_middle_dot() -> None:
    # '대설·한파'를 붙은 채로 찾아 모든 기사를 '관련 낮음'으로 버린 적 있음 (외부 실검증 x02)
    items = [_item(1, "다음 주 대설 대비 점검", "한파 특보 예상")]
    assert [x.id for x in filter_news(items, "대설·한파").kept] == ["X1"]
