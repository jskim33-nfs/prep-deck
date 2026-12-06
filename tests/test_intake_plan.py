"""intake(칸 추출)·plan(하위 질문)과 모델 어댑터: 가짜 모델로 규칙 확인."""

from __future__ import annotations

import json
import logging

import pytest

from prep.agent.intake import extract_slots, grounded, scrub_public
from prep.agent.plan import make_plan, render_template_queries
from prep.config import REPO_ROOT
from prep.models import SATSAT_NUM_CTX, ModelError, OllamaJson, make_model
from prep.templates import load_templates

T = load_templates(REPO_ROOT / "templates")
FIRE, DIS = T["fire-briefing"], T["disaster-meeting"]


class FakeModel:
    model_id = "fake"

    def __init__(self, *outs: object) -> None:
        self.outs = list(outs)
        self.calls: list[tuple[str, str, dict]] = []

    def generate_json(self, system: str, user: str, schema: dict) -> dict:
        self.calls.append((system, user, schema))
        o = self.outs.pop(0)
        if isinstance(o, Exception):
            raise o
        return o  # type: ignore[return-value]


# ───────── intake ─────────

FIRE_OV = (
    "○○동 아파트 주방 화재, 거주자 김민준(010-9876-5432) ○○로 45-6 702호, "
    "김치냉장고 주변 소훼, 내일 합동 감식"
)


def test_intake_keeps_grounded_values_and_scrubs_pii() -> None:
    m = FakeModel(
        {
            "place": "아파트 주방 ○○로 45-6 702호",  # 번지·호수 섞임 → 지움
            "region": "",
            "product": "김치냉장고",
            "ignition": "김치냉장고 주변",
        }
    )
    r = extract_slots(FIRE, FIRE_OV, m)
    assert r.slots == {"place": "아파트 주방 ○○로", "region": "", "product": "김치냉장고",
                       "vehicle_type": "", "fuel": "", "model": "", "maker": "",
                       "ignition": "김치냉장고 주변"}  # fmt: skip
    assert "place" in r.dropped and r.missing_required == []
    # 스키마는 틀의 칸 그대로
    assert set(m.calls[0][2]["properties"]) == {"place", "region", "product", "model", "ignition"}


def test_intake_drops_values_not_in_overview() -> None:
    m = FakeModel({"place": "아파트 주방", "region": "서울 강남구", "product": "딤채 김치냉장고",
                   "ignition": ""})  # fmt: skip
    r = extract_slots(FIRE, FIRE_OV, m)
    assert r.slots["region"] == "" and r.slots["product"] == ""  # 개요에 없는 '서울'·'딤채'
    assert r.dropped["region"] == "개요에 없는 값"


def test_intake_region_only_down_to_district() -> None:
    ov = "태풍 '솔바람' 새솔도 산마루시 한울동 12-3 대피소 운영 점검 회의"
    m = FakeModel({"disaster_name": "태풍 '솔바람'", "disaster_kind": "태풍",
                   "region": "새솔도 산마루시 한울동 12-3", "stage": ""})  # fmt: skip
    r = extract_slots(DIS, ov, m)
    assert r.slots["region"] == "새솔도 산마루시"
    assert r.slots["disaster_name"] == "태풍 '솔바람'"


def test_intake_missing_required_and_model_failure() -> None:
    r = extract_slots(DIS, "내일 회의", FakeModel(ModelError("x")))
    assert not r.model_ok and set(r.missing_required) == {"disaster_kind", "region"}
    assert all(v == "" for v in r.slots.values())


def test_intake_non_string_values_ignored() -> None:
    r = extract_slots(FIRE, FIRE_OV, FakeModel({"place": 3, "product": ["x"]}))
    assert r.slots["place"] == "" and r.slots["product"] == ""


@pytest.mark.parametrize(
    ("value", "region", "expected"),
    [
        ("010-1234-5678 김치냉장고", False, "김치냉장고"),
        ("+82 10 1234 5678", False, ""),
        ("12가 3456 승용차", False, "승용차"),
        ("900101-1234567", False, ""),
        ("가람특별시 하늬구 새빛동", True, "가람특별시 하늬구"),
        ("한빛도 솔뫼군 미르면 바람리", True, "한빛도 솔뫼군"),
        ("가람특별시 윤슬구 산단로 77", True, "가람특별시 윤슬구"),
        ("아파트 102동 1503호 주방", False, "아파트 주방"),
        ("아이오닉5 전기차", False, "아이오닉5 전기차"),
    ],
)
def test_scrub_public(value: str, region: bool, expected: str) -> None:
    assert scrub_public(value, region=region) == expected


def test_grounded() -> None:
    assert grounded("김치냉장고", "주방 김치냉장고 주변 소훼")
    assert grounded("태풍 솔바람", "태풍 '솔바람' 북상")
    assert not grounded("딤채", "김치냉장고 주변")
    assert not grounded("", "x")


# ───────── plan ─────────

SLOTS = {
    "place": "아파트 주방",
    "region": "",
    "product": "김치냉장고",
    "ignition": "김치냉장고 주변",
}


def test_render_drops_mostly_empty_queries() -> None:
    qs = render_template_queries(FIRE, {"place": "아파트 주방"}, "recall")  # "{product} 리콜"
    assert qs == []
    qs = render_template_queries(FIRE, {"place": "아파트 주방"}, "hypotheses")
    # "{place} {ignition} …"은 자리 둘 중 하나만 비어 남고, "{product} …" 들은 빠짐
    assert qs == ["아파트 주방 발화 시 전기적 특이점"]


def test_plan_merges_model_queries_up_to_three() -> None:
    m = FakeModel(
        {
            "hypotheses": ["김치냉장고 컴프레서 릴레이 발화 흔적", "  "],
            "cases": ["김치냉장고 화재 감정 사례", "김치냉장고 하단 발화 사례"],  # 첫째는 틀과 같음
            "recall": ["x"],  # 너무 짧음
            "admin_record": [],
        }
    )
    p = make_plan(FIRE, FIRE_OV, SLOTS, m)
    hyp = p.section("hypotheses")
    assert len(hyp.queries) == 3 and all(q.origin == "template" for q in hyp.queries)  # 이미 3개
    cases = [q.text for q in p.section("cases").queries]
    assert cases == ["김치냉장고 화재 감정 사례", "아파트 주방 김치냉장고 주변 화재 사례",
                     "김치냉장고 하단 발화 사례"]  # fmt: skip
    assert [q.text for q in p.section("recall").queries] == ["김치냉장고 리콜"]
    assert p.section("live").kind == "live" and p.section("live").queries == []
    assert p.section("hypotheses").servers == ("fire",)
    assert p.section("admin_record").servers == ("admin",)
    # 모델에게 개요·기존 질문을 주고, 섹션 key별 배열 스키마
    system, user, schema = m.calls[0]
    assert "이미 있음: 김치냉장고 리콜" in user and "live" not in schema["properties"]


def test_plan_model_failure_keeps_template_and_marks_blocked_sections() -> None:
    empty = {"place": "", "region": "", "product": "", "ignition": ""}
    p = make_plan(FIRE, "주방 화재", empty, FakeModel(ModelError("x")))
    assert not p.model_ok
    rec = p.section("recall")
    assert rec.queries == [] and rec.blocked_by == ["product"]  # 억지 질문 없이 막힌 칸만
    p = make_plan(FIRE, FIRE_OV, SLOTS, FakeModel(ModelError("x")))
    assert all(q.origin == "template" for s in p.sections for q in s.queries)
    assert p.section("recall").blocked_by == []


def test_rendered_queries_drop_repeated_words() -> None:
    slots = {"product": "김치냉장고", "ignition": "김치냉장고 주변", "place": "아파트 주방"}
    qs = render_template_queries(FIRE, slots, "hypotheses")
    assert not any("김치냉장고 김치냉장고" in q for q in qs)
    slots = {"disaster_name": "태풍 '솔바람'", "region": "새솔도 산마루시", "disaster_kind": "태풍"}
    assert (
        render_template_queries(DIS, slots, "current")[0]
        == "태풍 '솔바람' 새솔도 산마루시 상황보고"
    )


def test_intake_drops_name_that_is_part_of_place() -> None:
    ov = "태풍이 누리도 바다솔시 쪽으로 북상 중, 내일 오전 중대본 1단계 회의"
    m = FakeModel({"disaster_name": "누리", "disaster_kind": "태풍", "region": "누리도 바다솔시",
                   "stage": "중대본 1단계"})  # fmt: skip
    r = extract_slots(DIS, ov, m)
    assert r.slots["disaster_name"] == "" and r.dropped["disaster_name"] == "지명의 일부"
    assert r.slots["region"] == "누리도 바다솔시"


def test_plan_scrubs_pii_from_model_queries() -> None:
    m = FakeModel({"admin_record": ["○○로 45-6 인근 화재 발생 이력", "010-9876-5432 신고 기록"]})
    p = make_plan(FIRE, FIRE_OV, SLOTS, m)
    texts = [q.text for q in p.section("admin_record").queries]
    assert "○○로 인근 화재 발생 이력" in texts and "신고 기록" in texts
    assert not any("45-6" in t or "9876" in t for t in texts)


def test_plan_ignores_bad_model_shapes() -> None:
    slots = {"disaster_kind": "호우", "region": "가람특별시 하늬구"}
    m = FakeModel({"current": "문자열", "past": [3, None, "하늬구 호우 대응 결과 보고"]})
    p = make_plan(DIS, "가람특별시 하늬구 호우", slots, m)
    assert [q.origin for q in p.section("current").queries] == ["template", "template"]
    assert "하늬구 호우 대응 결과 보고" in [q.text for q in p.section("past").queries]


def test_logs_have_no_overview_text(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG):
        r = extract_slots(FIRE, FIRE_OV, FakeModel({"product": "김치냉장고"}))
        make_plan(FIRE, FIRE_OV, r.slots, FakeModel({}))
    text = "\n".join(x.getMessage() for x in caplog.records)
    assert "김치냉장고" not in text and "김민준" not in text and "칸" in text


# ───────── 모델 어댑터 ─────────


def test_ollama_adapter_uses_satsat_options_and_parses() -> None:
    seen: dict = {}

    def poster(url: str, payload: dict, timeout: float) -> dict:
        seen.update(url=url, payload=payload)
        return {"message": {"content": json.dumps({"a": "b"})}}

    m = OllamaJson("gemma4:31b", poster=poster)
    assert m.generate_json("sys", "user", {"type": "object"}) == {"a": "b"}
    assert seen["url"] == "http://127.0.0.1:11434/api/chat"
    p = seen["payload"]
    assert p["options"] == {"temperature": 0.0, "num_ctx": SATSAT_NUM_CTX} and p["think"] is False
    assert p["format"] == {"type": "object"} and p["stream"] is False


@pytest.mark.parametrize("content", ["not json", "[1,2]", None])
def test_ollama_adapter_bad_output(content: object) -> None:
    m = OllamaJson("x", poster=lambda u, p, t: {"message": {"content": content}})
    with pytest.raises(ModelError):
        m.generate_json("s", "u", {})


@pytest.mark.parametrize("url", ["http://10.0.0.5:11434", "https://127.0.0.1:11434",
                                 "http://example.com"])  # fmt: skip
def test_ollama_adapter_loopback_only(url: str) -> None:
    with pytest.raises(ModelError):
        OllamaJson("x", base_url=url)


def test_make_model_rejects_external() -> None:
    assert make_model("ollama:gemma4:31b").model_id == "ollama:gemma4:31b"
    for spec in ("openai:gpt", "gemma4", "ollama:"):
        with pytest.raises(ModelError):
            make_model(spec)
