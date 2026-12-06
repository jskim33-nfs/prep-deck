"""틀 칸 ask_if_missing·ask_when: 필수는 아니지만 비면 묻는 칸 (화재 틀의 제품 모델).

첫 실제 평가에서 '김치냉장고'·'승용차'가 '제품·모델' 한 칸을 채워 모델명(리콜 해당 여부)·
연료 방식(전기차/내연기관)을 묻지 못했다. 목록 성격 섹션(리콜·행정 자료)은 여러 모델·장소를
그대로 보여 주고 대상 갈림을 묻지 않는다.
"""

from __future__ import annotations

import pytest

from prep.config import REPO_ROOT
from prep.templates import TemplateError, load_templates

FIRE = load_templates(REPO_ROOT / "templates")["fire-briefing"]


def test_fire_template_model_slot_and_list_sections() -> None:
    m = FIRE.slot("model")
    assert m.ask_if_missing and m.ask_when == "product" and m.public and not m.required
    assert m.ask_if_found == "recall"
    assert not FIRE.section("recall").target_split
    assert not FIRE.section("admin_record").target_split
    assert any("{model}" in q for q in FIRE.section("recall").queries)


@pytest.mark.parametrize(
    "line",
    [
        "{key: detail, label: 세부, ask_if_missing: true, ask_when: nope}",  # 없는 칸
        "{key: detail, label: 세부, ask_if_missing: true, ask_when: detail}",  # 자기 자신
        "{key: detail, label: 세부, ask_when: topic}",  # ask_if_missing 없이
        "{key: detail, label: 세부, required: true, ask_if_missing: true}",  # required와 겹침
        "{key: detail, label: 세부, ask_if_missing: true, ask_if_found: nope}",  # 없는 섹션
        "{key: detail, label: 세부, ask_if_found: background}",  # ask_if_missing 없이
    ],
)
def test_ask_if_missing_rules(tmp_path, line: str) -> None:
    base = (REPO_ROOT / "templates" / "_example.yaml").read_text(encoding="utf-8")
    old = "  # - {key: detail, label: 세부, ask_if_missing: true, ask_when: topic}"
    assert old in base
    (tmp_path / "_example.yaml").write_text(base.replace(old, "  - " + line), encoding="utf-8")
    with pytest.raises(TemplateError):
        load_templates(tmp_path, include_examples=True)


def test_example_with_valid_ask_when_loads(tmp_path) -> None:
    base = (REPO_ROOT / "templates" / "_example.yaml").read_text(encoding="utf-8")
    old = "  # - {key: detail, label: 세부, ask_if_missing: true, ask_when: topic}"
    good = "  - {key: detail, label: 세부, ask_if_missing: true, ask_when: topic}"
    (tmp_path / "_example.yaml").write_text(base.replace(old, good), encoding="utf-8")
    t = load_templates(tmp_path, include_examples=True)["_example"]
    assert t.slot("detail").ask_when == "topic"


def _fire_deck(recall_texts: list[str], slots: dict[str, str]):
    from prep.agent.deck import Claim, Deck, DeckSection, Evidence

    secs = [DeckSection(s.key, s.title, s.kind) for s in FIRE.sections]
    ev = {"E1": Evidence("E1", "fire", "a" * 64, 1, "합성 문서", "")}
    rec = next(s for s in secs if s.key == "recall")
    rec.claims = [
        Claim(f"C{i}", x, "quote", ["E1"], "fire", "q") for i, x in enumerate(recall_texts)
    ]
    return Deck(FIRE.name, FIRE.title, "ov", slots, secs, evidence=ev)


def test_model_asked_only_when_recall_found() -> None:
    from prep.agent.checkpoint import run_checkpoint

    slots = {"place": "다세대주택 거실", "region": "", "product": "멀티탭", "model": "",
             "ignition": "멀티탭 주변"}  # fmt: skip
    deck = _fire_deck([], slots)  # 리콜 자료 없음 → 모델을 알아도 덱이 같다
    run_checkpoint(FIRE, deck, None, None)
    assert [q for q in deck.questions if q.slot == "model"] == []

    deck = _fire_deck(["합성 제품 일부 모델은 리콜 대상이다."], slots)
    run_checkpoint(FIRE, deck, None, None)
    (q,) = [q for q in deck.questions if q.slot == "model"]
    assert q.kind == "부족" and "recall" in q.affects

    deck = _fire_deck(["합성 제품 일부 모델은 리콜 대상이다."], dict(slots, product=""))
    run_checkpoint(FIRE, deck, None, None)  # 제품을 모르면 모델은 묻지 않는다(ask_when)
    assert [q for q in deck.questions if q.slot == "model"] == []
