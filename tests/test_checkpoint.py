"""점검(질문 카드): 갈림 감지·기본값 적용·질문 수 제한·답 반영."""

from __future__ import annotations

import dataclasses
import logging

import pytest

from prep.agent.checkpoint import ALL, DEFAULT, apply_answers, run_checkpoint
from prep.agent.deck import Claim, Deck, DeckSection, Evidence
from prep.agent.pipeline import build_deck
from prep.agent.plan import make_plan
from prep.config import REPO_ROOT
from prep.models import ModelError
from prep.templates import load_templates
from test_deck_flow import FIRE, OV, SLOTS, FakeSatsat, RuleModel, pool

DIS = load_templates(REPO_ROOT / "templates")["disaster-meeting"]


class SplitModel:
    model_id = "split"

    def __init__(self, out: dict | Exception) -> None:
        self.out = out
        self.calls: list[tuple[str, str]] = []

    def generate_json(self, system: str, user: str, schema: dict) -> dict:
        self.calls.append((system, user))
        if isinstance(self.out, Exception):
            raise self.out
        return self.out


def _deck(t, section: str, texts: list[str], titles: list[str] | None = None) -> Deck:
    sec = DeckSection(section, t.section(section).title, "internal")
    ev = {}
    for i, text in enumerate(texts):
        eid = f"E{i + 1}"
        ev[eid] = Evidence(eid, "admin", "a" * 64, i + 1, (titles or [""] * len(texts))[i], "u")
        sec.claims.append(Claim(f"C{i + 1}", text, "quote", [eid], "admin", "q"))
    slots = (
        {"disaster_kind": "태풍", "region": "누리도 바다솔시"}
        if t is DIS
        else dict(SLOTS, model="합성모델", maker="딤채")
    )
    return Deck(t.name, t.title, "ov", slots, [sec], evidence=ev)


TYPHOON = [
    "태풍 '도래솔' 최종보 기준 이재민은 1,234명이다.",
    "태풍 '도래솔' 1보 기준 이재민은 870명이었다.",
    "바다솔시는 대피소 14곳을 운영했다.",
]
VALUE_SPLIT = {
    "value_splits": [{"item": "이재민 수", "values": [
        {"value": "1,234명", "basis": "최종보", "claims": ["C1"]},
        {"value": "870명", "basis": "1보", "claims": ["C2"]}]}],
    "target_splits": [],
}  # fmt: skip


def test_value_split_defaults_to_final_report() -> None:
    deck = _deck(DIS, "past", TYPHOON)
    run_checkpoint(DIS, deck, None, SplitModel(VALUE_SPLIT))
    (q,) = deck.questions
    # 보고 차수로 갈림 → 카드로 묻지 않고 최종보로 정리, 확인 필요에 안내만 (P-26)
    assert q.kind == "값갈림" and q.status == "defaulted" and q.notice and q.item == "이재민 수"
    assert "최종보 기준으로 정리했습니다" in q.prompt and "답하기" in q.prompt
    assert [o.label for o in q.options] == [
        "1,234명 (최종보)",
        "870명 (1보)",
        "모두 넣고 출처별로 표시",
    ]
    assert q.default == "v1" and q.answer == "v1"
    assert deck.sections[0].excluded == ["C2"]  # 기본값 바로 적용
    assert deck.sections[0].checked


def test_value_split_without_report_order_is_asked() -> None:
    out = {"value_splits": [{"item": "이재민 수", "values": [
        {"value": "1,234명", "basis": "", "claims": ["C1"]},
        {"value": "870명", "basis": "", "claims": ["C2"]}]}],
        "target_splits": []}  # fmt: skip
    deck = _deck(DIS, "current", TYPHOON)  # 이번 사건 섹션
    run_checkpoint(DIS, deck, None, SplitModel(out))
    (q,) = deck.questions
    assert q.status == "open" and not q.notice and q.default == ALL  # 기준을 모르면 묻는다


def test_history_section_value_split_without_order_is_notice() -> None:
    # 지난 사건 섹션: 차수로 안 갈리는 값(군 집계와 사건 전체 최종보) → 묻지 않고 모두 넣음 (P-29)
    out = {"value_splits": [{"item": "가온군 산림 피해 면적", "values": [
        {"value": "660ha", "basis": "", "claims": ["C1"]},
        {"value": "2,140ha", "basis": "", "claims": ["C2"]}]}],
        "target_splits": []}  # fmt: skip
    texts = ["가온군 산림 660ha가 피해를 입었다.", "산림 2,140ha가 훼손되었다."]
    deck = _deck(DIS, "past", texts, ["합성 산불 피해현황 집계(3.14. 기준)",
                                      "합성 동해안 산불 상황보고(최종보)"])  # fmt: skip
    run_checkpoint(DIS, deck, None, SplitModel(out))
    (q,) = deck.questions
    assert q.status == "defaulted" and q.notice and q.default == ALL  # 최종보로 덮지 않는다
    assert "모두 넣었습니다" in q.prompt and deck.sections[0].excluded == []


def test_value_split_basis_from_titles_and_other_event_dropped() -> None:
    # 모델이 기준을 비워도 근거 제목의 차수로 정리하고, 다른 사건(보고 묶음)의 값은 뺀다 (d02)
    out = {"value_splits": [{"item": "사망자 수", "values": [
        {"value": "2명", "basis": "", "claims": ["C1"]},
        {"value": "1명", "basis": "", "claims": ["C2"]},
        {"value": "3명", "basis": "", "claims": ["C3"]}]}],
        "target_splits": []}  # fmt: skip
    texts = ["사망자 2명이 발생했다.", "사망자 1명이 발생했다.", "사망 3명이 확인되었다."]
    titles = ["250720_가람강 범람 호우 상황보고(최종보)", "가람강 범람 호우 상황보고(2보)",
              "나래권 집중호우 상황보고(최종보)"]  # fmt: skip
    deck = _deck(DIS, "current", texts, titles)
    run_checkpoint(DIS, deck, None, SplitModel(out))
    (q,) = deck.questions
    assert q.notice and q.default == "v1" and "최종보 기준으로" in q.prompt
    assert [o.label for o in q.options][:2] == ["2명 (최종보)", "1명 (2보)"]
    assert deck.sections[0].excluded == ["C2"]  # 다른 사건의 3명은 그대로 남는다


def test_value_split_rejects_invented_values_and_bases() -> None:
    out = {"value_splits": [{"item": "이재민 수", "values": [
        {"value": "1,234명", "basis": "속보", "claims": ["C1"]},  # '속보'는 후보에 없음 → 버림
        {"value": "999명", "basis": "1보", "claims": ["C2"]}]}],  # 999는 C2에 없음
        "target_splits": []}  # fmt: skip
    deck = _deck(DIS, "past", TYPHOON)
    run_checkpoint(DIS, deck, None, SplitModel(out))
    assert deck.questions == []


def test_value_split_without_known_order_keeps_all() -> None:
    out = {"value_splits": [{"item": "이재민 수", "values": [
        {"value": "1,234명", "basis": "", "claims": ["C1"]},
        {"value": "870명", "basis": "", "claims": ["C2"]}]}], "target_splits": []}  # fmt: skip
    deck = _deck(DIS, "past", TYPHOON)
    run_checkpoint(DIS, deck, None, SplitModel(out))
    assert deck.questions[0].default == ALL and deck.sections[0].excluded == []


MODELS = ["A100 모델 화재 사례가 있다.", "A100 모델 리콜 공지가 있다.",
          "B200 모델 화재 사례가 있다.", "B200 모델 배선 결함이 보고됐다."]  # fmt: skip


def _targets(a: list[str], b: list[str]) -> dict:
    return {"value_splits": [], "target_splits": [{"targets": [
        {"name": "A100", "claims": a}, {"name": "B200", "claims": b}]}]}  # fmt: skip


def test_target_split_balanced_asks_with_all_default() -> None:
    deck = _deck(FIRE, "hypotheses", MODELS)
    m = SplitModel(_targets(["C1", "C2"], ["C3", "C4"]))
    run_checkpoint(FIRE, deck, None, m)
    (q,) = deck.questions
    assert q.kind == "대상갈림" and q.default == ALL and deck.sections[0].excluded == []
    assert "관련 제품" in m.calls[0][0]  # 틀의 ask_if_split 칸으로 묻는다


def test_target_split_skewed_or_collecting_section_not_asked() -> None:
    deck = _deck(FIRE, "hypotheses", MODELS)
    run_checkpoint(FIRE, deck, None, SplitModel(_targets(["C1", "C2", "C3"], ["C4"])))
    assert deck.questions == []  # 3:1 → 묻지 않음
    deck = _deck(FIRE, "cases", MODELS)  # target_split: false
    m = SplitModel(_targets(["C1", "C2"], ["C3", "C4"]))
    run_checkpoint(FIRE, deck, None, m)
    assert deck.questions == [] and "target_splits는 항상 빈 목록" in m.calls[0][0]


def test_target_name_must_be_in_claims() -> None:
    out = _targets(["C1", "C2"], ["C3", "C4"])
    out["target_splits"][0]["targets"][0]["name"] = "C300"  # 후보에 없는 이름
    deck = _deck(FIRE, "hypotheses", MODELS)
    run_checkpoint(FIRE, deck, None, SplitModel(out))
    assert deck.questions == []


def test_model_failure_means_no_split_questions() -> None:
    deck = _deck(DIS, "past", TYPHOON)
    run_checkpoint(DIS, deck, None, SplitModel(ModelError("x")))
    assert deck.questions == [] and deck.sections[0].checked


def test_slot_questions_priority_and_affects() -> None:
    deck = build_deck(FIRE, OV, model=RuleModel({}), pool=pool(FakeSatsat()), user="kim")
    # 김치냉장고 → 제조사(딤채인가)만 묻는다. 차량이 아니라 차종·연료·모델은 묻지 않음 (P-27)
    (q,) = deck.questions
    assert q.slot == "maker" and q.priority == 1 and set(q.affects) == {"hypotheses", "cases"}
    assert [o.key for o in q.options] == ["딤채", "other"]

    class NoProduct(RuleModel):
        def generate_json(self, system: str, user: str, schema: dict) -> dict:
            if "place" in schema["properties"]:
                return {**SLOTS, "product": "", "place": ""}
            return super().generate_json(system, user, schema)

    deck = build_deck(FIRE, OV, model=NoProduct(), pool=pool(FakeSatsat()), user="kim")
    qs = {q.slot: q for q in deck.questions}
    assert qs["place"].priority == 0 and qs["product"].priority == 2
    assert "recall" in qs["product"].affects
    assert "model" not in qs and "maker" not in qs  # 제품이 없으면 묻지 않는다(ask_when)
    assert all(q.status == "open" for q in deck.questions)


def test_question_limit_and_no_ask_mode() -> None:
    deck = _deck(DIS, "past", TYPHOON)
    deck.missing_required = ["disaster_kind", "region"]
    t = dataclasses.replace(DIS, max_questions=2)
    run_checkpoint(t, deck, None, SplitModel(VALUE_SPLIT))
    open_ = [q for q in deck.questions if q.status == "open"]
    assert len(deck.questions) == 3 and len(open_) == 2
    assert {q.kind for q in open_} == {"부족"}  # 필수 칸이 먼저
    deck = _deck(DIS, "past", TYPHOON)
    deck.ask = False
    run_checkpoint(DIS, deck, None, SplitModel(VALUE_SPLIT))
    assert all(q.status == "defaulted" for q in deck.questions)
    assert deck.sections[0].excluded == ["C2"]  # 묻지 않아도 기본값은 적용


def test_apply_value_answers() -> None:
    deck = _deck(DIS, "past", TYPHOON)
    run_checkpoint(DIS, deck, None, SplitModel(VALUE_SPLIT))
    stage, _ = apply_answers(DIS, deck, None, {"Q1": "v1"}, None)
    # 기본값과 같은 답이지만 안내(확인 필요)에서 빠지므로 다시 정리
    assert stage == "compose" and deck.questions[0].status == "answered"
    stage, _ = apply_answers(DIS, deck, None, {"Q1": "v2"}, None)
    assert stage == "compose" and deck.sections[0].excluded == ["C1"]
    stage, _ = apply_answers(DIS, deck, None, {"Q1": ALL}, None)
    assert deck.sections[0].excluded == []
    stage, _ = apply_answers(DIS, deck, None, {"Q1": "nope", "Q9": "v1"}, None)
    assert stage is None and deck.questions[0].answer == ALL  # 잘못된 답은 건너뜀
    stage, _ = apply_answers(DIS, deck, None, {"Q1": DEFAULT}, None)
    assert stage == "compose" and deck.questions[0].status == "defaulted"
    assert deck.sections[0].excluded == ["C2"]


def test_apply_slot_answer_replans_and_scrubs() -> None:
    deck = _deck(DIS, "past", TYPHOON)
    deck.slots = {"disaster_kind": "태풍", "region": ""}
    deck.missing_required = ["region"]
    plan = make_plan(DIS, "태풍 북상", deck.slots, None)
    run_checkpoint(DIS, deck, plan, None)
    q = next(q for q in deck.questions if q.slot == "region")
    stage, plan = apply_answers(DIS, deck, plan, {q.id: "누리도 바다솔시 한울동 12-3"}, None)
    assert stage == "research" and deck.slots["region"] == "누리도 바다솔시"  # 시군구까지만
    assert deck.missing_required == [] and q.status == "answered"
    assert "past" not in {s.key for s in deck.sections}  # 다시 조사할 섹션
    past = next(s for s in plan.sections if s.key == "past")
    assert any("누리도 바다솔시" in x.text for x in past.queries)


def test_answer_flow_end_to_end_through_pipeline(caplog: pytest.LogCaptureFixture) -> None:
    """제품을 몰라 리콜 섹션이 막힘 → 답하면 리콜만 다시 조사하고 기록이 남는다."""
    from prep.agent.pipeline import new_job, run_job

    class NoProduct(RuleModel):
        def generate_json(self, system: str, user: str, schema: dict) -> dict:
            if "place" in schema["properties"]:
                return {**SLOTS, "product": ""}
            return super().generate_json(system, user, schema)

    fake = FakeSatsat()
    p = pool(fake)
    job = new_job(FIRE, OV.replace("김치냉장고", "냉장고"))
    model = NoProduct()
    run_job(job, FIRE, model=model, pool=p, user="kim")
    assert job.deck.section("recall").status == "blocked"
    q = next(q for q in job.deck.questions if q.slot == "product")
    before = list(fake.queries)
    with caplog.at_level(logging.DEBUG):
        stage, job.plan = apply_answers(FIRE, job.deck, job.plan, {q.id: "김치냉장고"}, model)
    job.stage = stage
    run_job(job, FIRE, model=model, pool=p, user="kim")
    new = fake.queries[len(before) :]
    assert "김치냉장고 리콜" in new
    # 제품 칸을 쓰는 섹션만 다시 조사 (실시간·제품을 안 쓰는 섹션은 그대로)
    redo = {x.text for sp in job.plan.sections if sp.key in q.affects for x in sp.queries}
    assert set(new) == redo and "live" not in q.affects
    assert [s.key for s in job.deck.sections] == [s.key for s in FIRE.sections]  # 제자리
    assert job.deck.section("recall").status in ("ok", "no_data")
    assert "김치냉장고" not in "\n".join(r.getMessage() for r in caplog.records)


def test_same_split_in_two_sections_asked_once() -> None:
    deck = _deck(DIS, "past", TYPHOON)
    second = _deck(DIS, "current", TYPHOON).sections[0]
    deck.sections.append(second)
    run_checkpoint(DIS, deck, None, SplitModel(VALUE_SPLIT))
    q1, q2 = deck.questions
    assert q2.same_as == q1.id and q1.status == q2.status == "defaulted" and q1.notice
    assert set(q1.affects) == {"past", "current"}
    stage, _ = apply_answers(DIS, deck, None, {q1.id: "v2"}, None)
    assert stage == "compose" and q2.answer == "v2" and q2.status == "answered"
    assert all(s.excluded == ["C1"] for s in deck.sections)  # 두 섹션 모두 반영
    stage, _ = apply_answers(DIS, deck, None, {q2.id: "v1"}, None)  # 딸린 질문엔 직접 답 못 함
    assert stage is None and q1.answer == "v2"


def test_history_notice_dropped_when_same_item_is_asked_elsewhere() -> None:
    # 새솔도: '고립 마을 수'를 현재 섹션 카드로 묻고 지난 사건 섹션에도 안내 → 두 번 보임 (P-32)
    from prep.agent.checkpoint import _drop_redundant_notices
    from prep.agent.deck import Question

    asked = Question("Q1", "값갈림", "current", "p", [], ALL, 1, item="고립 마을 수")
    deck = _deck(DIS, "past", TYPHOON)
    deck.questions.append(asked)
    note = Question("", "값갈림", "past", "p", [], ALL, 1, status="defaulted",
                    item="고립 마을수", notice=True)  # fmt: skip
    final = Question("", "값갈림", "past", "p", [], "v1", 1, status="defaulted",
                     item="고립 마을 수", notice=True)  # fmt: skip
    other = Question("", "값갈림", "past", "p", [], ALL, 1, status="defaulted",
                     item="이재민 수", notice=True)  # fmt: skip
    # 최종보 기준 안내(기본값이 한 값)와 다른 항목 안내는 남는다
    assert _drop_redundant_notices(deck, [note, final, other]) == [final, other]


def test_region_split_below_district_not_asked() -> None:
    # 지역 칸은 시군구까지 — 동 이름으로만 갈리면 묻지 않는다 (가람 국가산단 예시, P-32)
    texts = ["윤슬동 대피 12명.", "미르동 대피 9명.", "고요군 대피 3명.", "아름군 대피 4명."]
    deck = _deck(DIS, "messages", texts)
    out = {"value_splits": [], "target_splits": [{"targets": [
        {"name": "윤슬동", "claims": ["C1"]}, {"name": "미르동", "claims": ["C2"]}]}]}  # fmt: skip
    run_checkpoint(DIS, deck, None, SplitModel(out))
    assert deck.questions == []
    out["target_splits"][0]["targets"] = [{"name": "고요군", "claims": ["C3"]},
                                          {"name": "아름군", "claims": ["C4"]}]  # fmt: skip
    deck = _deck(DIS, "messages", texts)
    run_checkpoint(DIS, deck, None, SplitModel(out))
    assert [q.kind for q in deck.questions] == ["대상갈림"]
    # 태풍 이름이 '리'로 끝나도 마을 이름이 아니다 (평가 d01: 태풍 '누리')
    from prep.agent.checkpoint import _below_district

    assert not _below_district("태풍 '누리'") and _below_district("윤슬동, 미르동")
