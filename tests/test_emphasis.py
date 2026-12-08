"""덱 화면 문장 속 핵심 굵게 (prep.emphasis) — 규칙만, 문장당 최대 3군데, 글자는 그대로."""

from __future__ import annotations

from prep.emphasis import MAX_SPANS, SectionEmphasis, strong_spans


def _words(text: str, spans: list) -> list[str]:
    return [text[a:b] for a, b in spans]


def test_numbers_with_units_first() -> None:
    t = "6월 11일 누리군 우박으로 사과 등 155.8ha, 366농가에 446백만 원 피해가 났다."
    got = _words(t, strong_spans(t))
    assert got == ["155.8ha", "366농가", "446백만 원"]  # 숫자+단위가 날짜보다 먼저, 최대 3
    assert len(strong_spans(t)) == MAX_SPANS


def test_stage_and_warning_and_date() -> None:
    t = "중앙재난안전대책본부는 8월 17일 06시 부로 비상 1단계를 가동하였다."
    assert _words(t, strong_spans(t)) == ["8월 17일 06시", "비상 1단계"]
    w = "누리도에 호우경보가 발효되었다."
    assert _words(w, strong_spans(w)) == ["호우경보"]
    assert _words(w, strong_spans(w, terms=["누리도"])) == ["누리도", "호우경보"]


def test_year_date_and_longer_term_wins() -> None:
    t = "2026년 6월 11일 발화부에서 단락흔이 확인되었다."
    got = _words(t, strong_spans(t, terms=["발화부", "단락", "단락흔"]))
    assert got == ["2026년 6월 11일", "발화부", "단락흔"]


def test_no_bold_for_plain_years_durations_or_whole_sentence() -> None:
    assert strong_spans("2026년 여름철 대책을 3개월간 추진한다.") == []
    assert strong_spans("100명") == []  # 문장 거의 전체면 굵게 하지 않음


def test_slot_names_only_first_time_in_section() -> None:
    em = SectionEmphasis([], ["태풍 도래솔", "누리도"])
    a = "태풍 도래솔이 누리도로 북상 중이다."
    b = "태풍 도래솔 영향으로 누리도 해안 통제."
    assert _words(a, em(a)) == ["태풍 도래솔", "누리도"]
    assert em(b) == []  # 같은 섹션 두 번째부터는 굵게 하지 않음


def test_deck_view_sends_spans_and_text_unchanged() -> None:
    from prep.agent.deck import Deck, DeckSection, Sentence
    from prep.web.app import deck_view

    text = "누리군 우박 피해 면적은 155.8ha이다."
    s = Sentence("body-1", "body", text, [], "quote")
    sec = DeckSection("body", "본문", "internal", sentences=[s])
    deck = Deck("disaster-meeting", "t", "ov", {}, [sec])
    v = deck_view(deck, None, {})
    (x,) = v["sections"][0]["sentences"]
    assert x["text"] == text and _words(text, x["strong"]) == ["155.8ha"]
