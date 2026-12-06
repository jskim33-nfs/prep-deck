"""핵심 요약: 어느 섹션 문장인지 함께 보이고, 이번 사건 자료가 없으면 지난 사건 문장은 1개까지만.

새 사건 덱('현재 상황' 비어 있음)에서 요약 맨 위에 지난 사건 피해 숫자가 섹션 표시 없이
올라오면, 회의 직전에 읽는 사람이 이번 사건 숫자로 오해한다.
"""

from __future__ import annotations

from prep.agent.compose import pick_summary
from prep.agent.deck import Deck, DeckSection, Evidence, Sentence
from prep.config import REPO_ROOT
from prep.export.doc import build_export
from prep.templates import load_templates

T = load_templates(REPO_ROOT / "templates")["disaster-meeting"]


def _s(sec: str, n: int, text: str) -> Sentence:
    return Sentence(f"{sec}-{n}", sec, text, ["E1"], "quote", verified=True)


def _deck(current: list[Sentence]) -> Deck:
    past = [_s("past", i, f"지난 사건 피해는 {820 + i}kg이었다.") for i in range(1, 4)]
    manual = [_s("manual", 1, "1단계에서는 상황판단회의를 연다.")]
    secs = [
        DeckSection("current", "현재 상황(내부 보고)", "internal", sentences=current),
        DeckSection("past", "과거 유사 재난 대응", "internal", sentences=past),
        DeckSection("manual", "매뉴얼의 현 단계 할 일", "internal", sentences=manual),
    ]
    ev = {"E1": Evidence("E1", "admin", "a" * 64, 1, "합성 보고", "")}
    return Deck("disaster-meeting", T.title, "합성 개요", {}, secs, evidence=ev)


class PickAll:
    """모든 문장을 지난 사건부터 고르는 모델 — 상한이 코드에서 지켜지는지 본다."""

    def __init__(self) -> None:
        self.user = ""

    def generate_json(self, system: str, user: str, schema: dict) -> dict:
        self.user = user
        return {"ids": ["past-1", "past-2", "past-3", "manual-1", "current-1"]}


def test_past_sentences_capped_when_current_empty() -> None:
    m = PickAll()
    deck = _deck([])
    assert pick_summary(T, deck, m) == ["past-1", "manual-1"]
    assert "[과거 유사 재난 대응]" in m.user and "이번 사건의 내부 보고가 아직 없다" in m.user
    # 모델 없이(섹션 첫 문장)도 같은 규칙
    assert pick_summary(T, deck, None) == ["past-1", "manual-1"]


def test_no_cap_when_current_has_sentences() -> None:
    m = PickAll()
    deck = _deck([_s("current", 1, "이번 사건은 1보 접수 중이다.")])
    assert pick_summary(T, deck, m) == ["past-1", "past-2", "past-3", "manual-1", "current-1"]
    assert "아직 없다" not in m.user


def test_template_without_recent_sections_unchanged() -> None:
    fire = load_templates(REPO_ROOT / "templates")["fire-briefing"]
    assert not any(s.recent_days for s in fire.sections)
    assert T.section("past").history and not T.section("current").history


def test_summary_shows_source_section_in_export() -> None:
    deck = _deck([])
    deck.summary = ["past-1", "manual-1"]
    lines = [b.text for b in build_export(deck, T).blocks]
    assert any(x.endswith("[과거 유사 재난 대응]") and "821kg" in x for x in lines)


def test_history_not_with_recent_days(tmp_path) -> None:
    import pytest

    from prep.templates import TemplateError

    base = (REPO_ROOT / "templates" / "_example.yaml").read_text(encoding="utf-8")
    bad = base.replace("    # recent_days: 14", "    recent_days: 14\n    history: true", 1)
    (tmp_path / "_example.yaml").write_text(bad, encoding="utf-8")
    with pytest.raises(TemplateError):
        load_templates(tmp_path, include_examples=True)
