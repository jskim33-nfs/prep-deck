"""틀 칸 ask_if_missing·ask_when(_terms)·choices: 비면 묻는 칸, 선택형 칸, 모든 카드의 '모름'.

첫 실제 평가에서 '승용차'가 '제품·모델' 한 칸을 채워 연료 방식(전기차/내연기관)을 묻지 못했다.
사용자 결정(2026-12-06): 차량일 때만 차종·연료(선택형)·제조사·모델명(직접 입력)을 묻는다.
멀티탭처럼 제조사·모델이 너무 많고 타서 확인이 어려운 제품은 묻지 않는다.
목록 성격 섹션(리콜·행정 자료)은 여러 모델·장소를 그대로 보여 주고 대상 갈림을 묻지 않는다.
"""

from __future__ import annotations

import pytest

from prep.agent.checkpoint import DEFAULT, apply_answers, run_checkpoint
from prep.agent.deck import Deck, DeckSection, Evidence
from prep.agent.intake import extract_slots
from prep.config import REPO_ROOT
from prep.templates import TemplateError, load_templates

FIRE = load_templates(REPO_ROOT / "templates")["fire-briefing"]
VEHICLE = ("vehicle_type", "fuel", "model")


def test_fire_template_vehicle_slots_and_list_sections() -> None:
    for key in VEHICLE:
        sl = FIRE.slot(key)
        assert sl.ask_if_missing and sl.ask_when == "product" and "승용차" in sl.ask_when_terms
        assert sl.public and not sl.required and not sl.ask_if_found
    assert [c.value for c in FIRE.slot("fuel").choices] == [
        "전기차",
        "휘발유",
        "디젤",
        "하이브리드",
    ]
    assert [c.value for c in FIRE.slot("vehicle_type").choices] == ["승용차", "상용차", "2륜차"]
    assert not FIRE.slot("model").choices  # 제조사·모델명은 직접 입력
    assert not FIRE.section("recall").target_split
    assert not FIRE.section("admin_record").target_split


@pytest.mark.parametrize(
    ("overview", "vehicle_type", "fuel"),
    [
        ("지하주차장 승용차 엔진룸 화재", "승용차", ""),
        ("아파트 지하주차장 전기차 충전 중 화재", "", "전기차"),
        ("고속도로 디젤 트럭 적재함 화재", "상용차", "디젤"),
        ("다세대주택 멀티탭 주변 화재", "", ""),
        ("누전차단기 주변 화재", "", ""),  # '차'가 든 다른 제품은 차량이 아님
    ],
)
def test_choice_slots_filled_from_overview_words(
    overview: str, vehicle_type: str, fuel: str
) -> None:
    r = extract_slots(FIRE, overview, None)  # 모델 없이도 — 선택형은 코드가 낱말로 채운다
    assert r.slots["vehicle_type"] == vehicle_type and r.slots["fuel"] == fuel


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


@pytest.mark.parametrize(
    "line",
    [
        "{key: detail, label: 세부, choices: [하나]}",  # 선택지 1개
        "{key: detail, label: 세부, choices: [가, 가]}",  # 겹침
        "{key: detail, label: 세부, choices: [가, 모름]}",  # '모름'은 코드가 붙임
        "{key: detail, label: 세부, ask_if_missing: true, ask_when_terms: [가]}",  # ask_when 없이
    ],
)
def test_choice_rules(tmp_path, line: str) -> None:
    base = (REPO_ROOT / "templates" / "_example.yaml").read_text(encoding="utf-8")
    old = "  # - {key: detail, label: 세부, ask_if_missing: true, ask_when: topic}"
    (tmp_path / "_example.yaml").write_text(base.replace(old, "  - " + line), encoding="utf-8")
    with pytest.raises(TemplateError):
        load_templates(tmp_path, include_examples=True)


def _fire_deck(slots: dict[str, str]) -> Deck:
    secs = [DeckSection(s.key, s.title, s.kind) for s in FIRE.sections]
    ev = {"E1": Evidence("E1", "fire", "a" * 64, 1, "합성 문서", "")}
    base = {"place": "", "region": "", "product": "", "vehicle_type": "", "fuel": "", "model": "",
            "ignition": ""}  # fmt: skip
    return Deck(FIRE.name, FIRE.title, "ov", base | slots, secs, evidence=ev)


def test_vehicle_questions_only_for_vehicles() -> None:
    deck = _fire_deck({"place": "다세대주택 거실", "product": "멀티탭"})
    run_checkpoint(FIRE, deck, None, None)
    assert deck.questions == []  # 멀티탭: 차종·연료·모델을 묻지 않는다

    deck = _fire_deck({"place": "지하주차장", "product": "승용차", "vehicle_type": "승용차"})
    run_checkpoint(FIRE, deck, None, None)
    qs = {q.slot: q for q in deck.questions}
    assert set(qs) == {"fuel", "model"}  # 차종은 개요에서 채워져 묻지 않음
    fuel = qs["fuel"]
    assert not fuel.free_text and [o.key for o in fuel.options] == [
        "전기차",
        "휘발유",
        "디젤",
        "하이브리드",
    ]
    assert fuel.default == "" and "hypotheses" in fuel.affects  # 기본 = 모름(그 정보 없이)
    assert qs["model"].free_text and "recall" in qs["model"].affects


def test_choice_answer_fills_slot_and_unknown_defaults() -> None:
    deck = _fire_deck({"place": "지하주차장", "product": "승용차"})
    run_checkpoint(FIRE, deck, None, None)
    qs = {q.slot: q for q in deck.questions}
    stage, _ = apply_answers(FIRE, deck, None, {qs["fuel"].id: "전기차"}, None)
    assert (
        stage == "research" and deck.slots["fuel"] == "전기차" and qs["fuel"].status == "answered"
    )
    stage, _ = apply_answers(FIRE, deck, None, {qs["vehicle_type"].id: "탱크"}, None)
    assert stage is None and deck.slots["vehicle_type"] == ""  # 선택지 밖 답은 버림
    stage, _ = apply_answers(FIRE, deck, None, {qs["vehicle_type"].id: DEFAULT}, None)  # '모름'
    assert qs["vehicle_type"].status == "defaulted" and deck.slots["vehicle_type"] == ""


def test_eval_answers_per_slot_and_choice() -> None:
    from prep.evaluation import answers_for

    deck = _fire_deck({"place": "지하주차장", "product": "승용차"})
    run_checkpoint(FIRE, deck, None, None)
    qs = {q.slot: q for q in deck.questions}
    got, miss = answers_for(deck, {"정보부족": {"fuel": "전기차", "vehicle_type": "모름"}})
    assert got == {qs["fuel"].id: "전기차", qs["vehicle_type"].id: DEFAULT} and miss == 0
    got, miss = answers_for(deck, {"정보부족": {"fuel": "내연기관(디젤)"}})
    assert got == {qs["fuel"].id: "디젤"}  # 선택지 이름으로도 맞춘다
