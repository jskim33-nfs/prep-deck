"""덱 틀 로더: 실제 틀 파일이 규칙을 지키는지, 잘못된 틀을 막는지."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from prep.config import REPO_ROOT
from prep.sources import CATALOG
from prep.templates import (
    RESERVED_SECTIONS,
    TemplateError,
    disallowed_sources,
    load_template,
    load_templates,
    missing_servers,
)

TEMPLATES = REPO_ROOT / "templates"


def _base() -> dict:
    return {
        "name": "t",
        "title": "시험 틀",
        "satsat": ["admin"],
        "slots": [
            {"key": "topic", "label": "주제", "required": True, "public": True},
            {"key": "person", "label": "담당자"},
        ],
        "sections": [{"key": "background", "title": "배경", "queries": ["{topic} 배경"]}],
        "policy": {
            "R1": "include",
            "R2": "include_marked",
            "R3": "exclude",
            "R4": "exclude",
            "R5": "exclude",
        },  # fmt: skip
        "external_query": "off",
        "external_sources": [],
    }


def _write(tmp_path: Path, d: dict, name: str | None = None) -> Path:
    p = tmp_path / f"{name or d.get('name', 't')}.yaml"
    p.write_text(yaml.safe_dump(d, allow_unicode=True), encoding="utf-8")
    return p


# ───────── 실제 틀 ─────────


def test_real_templates_load() -> None:
    ts = load_templates(TEMPLATES)
    assert set(ts) == {"fire-briefing", "disaster-meeting"}  # '_example'은 제외
    assert "_example" in load_templates(TEMPLATES, include_examples=True)


def test_fire_briefing_policy_matches_prd() -> None:
    t = load_templates(TEMPLATES)["fire-briefing"]
    # PRD 4.4: 질의형은 확인 후(P-07). 뉴스는 허락받았을 때만(ask), SNS 끔.
    # R3은 제품안전정보센터 리콜만 — 받아 둔 목록에서 고르므로 밖으로 나가는 것 없음 (P-40)
    assert t.policy["R3"] == "include" and t.policy["R5"] == "exclude"
    assert t.external_sources == ("naver_news", "safety_recall", "car_recall")
    assert t.external_query == "confirm"
    assert t.satsat == ("fire", "admin")
    assert t.slot("product").ask_if_split and t.slot("product").public
    assert not t.slot("ignition").public


def test_disaster_meeting_policy_matches_prd() -> None:
    t = load_templates(TEMPLATES)["disaster-meeting"]
    assert (t.policy["R3"], t.policy["R4"], t.policy["R5"]) == ("include", "ask", "exclude")
    assert t.external_query == "auto"
    assert t.has_live and t.section("live").kind == "live"
    # 평가 시나리오(eval/scenarios.jsonl)가 쓰는 섹션 이름
    assert {"current", "past", "manual", "messages", "live"} <= {s.key for s in t.sections}


def test_public_slots_never_include_person_or_address_fields() -> None:
    """외부 질의어 재료(public)에 사람·주소 칸이 섞이지 않게 (SECURITY 4절)."""
    for t in load_templates(TEMPLATES, include_examples=True).values():
        for s in t.slots:
            if s.public:
                assert not any(w in s.label for w in ("담당", "이름(사람)", "주소", "연락처"))


def test_render_fills_and_drops_empty_slots() -> None:
    t = load_templates(TEMPLATES)["fire-briefing"]
    q = t.section("hypotheses").queries[1]  # "{place} {ignition} 발화 시 전기적 특이점"
    assert t.render(q, {"place": "아파트 주방", "ignition": "김치냉장고 주변"}) == (
        "아파트 주방 김치냉장고 주변 발화 시 전기적 특이점"
    )
    assert t.render(q, {"place": "아파트 주방"}) == "아파트 주방 발화 시 전기적 특이점"


def test_server_and_source_checks() -> None:
    t = load_templates(TEMPLATES)["fire-briefing"]
    assert missing_servers(t, ["fire"]) == ["admin"]
    assert missing_servers(t, ["fire", "admin"]) == []
    # 허용 목록이 비면 외부 연결 없음
    assert disallowed_sources(t, []) == ["naver_news", "safety_recall", "car_recall"]
    assert disallowed_sources(t, ["naver_news", "safety_recall"]) == ["car_recall"]
    assert disallowed_sources(t, ["naver_news", "safety_recall", "car_recall"]) == []


# ───────── 잘못된 틀 ─────────


def test_valid_base(tmp_path: Path) -> None:
    t = load_template(_write(tmp_path, _base()))
    assert t.name == "t" and t.public_slot_keys == ("topic",)


def test_yaml_unquoted_off_is_off(tmp_path: Path) -> None:
    p = tmp_path / "t.yaml"
    text = yaml.safe_dump({**_base(), "external_query": "X"}, allow_unicode=True)
    p.write_text(text.replace("external_query: X", "external_query: off"), encoding="utf-8")
    assert load_template(p).external_query == "off"


@pytest.mark.parametrize(
    ("change", "msg"),
    [
        ({"name": "other"}, "파일 이름"),
        ({"satsat": []}, "satsat"),
        ({"sections": [{"key": "b", "title": "b", "queries": ["{nope} 배경"]}]}, "정의된 칸"),
        ({"sections": [{"key": "b", "title": "b", "queries": ["{topic 배경"]}]}, "중괄호"),
        ({"sections": [{"key": "b", "title": "b", "queries": []}]}, "하위 질문"),
        ({"sections": [{"key": "b", "title": "b", "queries": ["a", "b", "c", "d"]}]}, "3개까지"),
        ({"sections": [{"key": "summary", "title": "요약", "queries": ["x"]}]}, "공통 섹션"),
        (
            {"sections": [{"key": "b", "title": "b", "satsat": ["fire"], "queries": ["x"]}]},
            "틀의 satsat",
        ),  # fmt: skip
        ({"policy": {"R1": "include", "R2": "include"}}, "R1~R5"),
        (
            {
                "policy": {
                    "R1": "exclude",
                    "R2": "include",
                    "R3": "exclude",
                    "R4": "exclude",
                    "R5": "exclude",
                }
            },
            "R1",
        ),  # fmt: skip
        (
            {
                "policy": {
                    "R1": "maybe",
                    "R2": "include",
                    "R3": "exclude",
                    "R4": "exclude",
                    "R5": "exclude",
                }
            },
            "값",
        ),  # fmt: skip
        ({"max_questions": 4}, "max_questions"),
        ({"external_query": "always"}, "auto·confirm·off"),
        ({"external_sources": ["twitter"]}, "알 수 없는 외부 출처"),
    ],
)
def test_invalid_templates_rejected(tmp_path: Path, change: dict, msg: str) -> None:
    d = {**_base(), **change}
    p = _write(tmp_path, d, name="t")
    with pytest.raises(TemplateError, match=msg):
        load_template(p)


def _external(**kw: object) -> dict:
    d = _base()
    d["sections"] = [*d["sections"], {"key": "live", "title": "실시간", "kind": "live"}]
    d["policy"] = {**d["policy"], "R3": "include", "R4": "ask"}
    d["external_sources"] = ["kma_warning", "naver_news"]
    d["external_query"] = "auto"
    d["news_query"] = "{topic} 소식"
    d.update(kw)
    return d


def test_external_template_valid(tmp_path: Path) -> None:
    t = load_template(_write(tmp_path, _external()))
    assert t.has_live and t.external_query == "auto"


@pytest.mark.parametrize(
    ("change", "msg"),
    [
        # 외부 출처 등급을 다 빼면 쓸 수 없음
        (
            {
                "policy": {
                    "R1": "include",
                    "R2": "include",
                    "R3": "exclude",
                    "R4": "exclude",
                    "R5": "exclude",
                }
            },
            "모두 빼서",
        ),  # fmt: skip
        # 질의형을 켰는데 질의형 출처가 없음
        ({"external_sources": ["kma_warning"]}, "질의형 출처가 있어야"),
        # off인데 질의형 출처를 둠
        ({"external_query": "off"}, "off인데"),
        # 외부 출처가 있는데 실시간 섹션이 없음 → 내부와 섞일 위험
        ({"sections": [{"key": "b", "title": "b", "queries": ["{topic}"]}]}, "실시간"),
        # 실시간 섹션에 하위 질문을 둠 (외부 질의어는 query.py에서만)
        (
            {
                "sections": [
                    {"key": "live", "title": "실시간", "kind": "live", "queries": ["{topic}"]}
                ]
            },
            "queries를 두지",
        ),  # fmt: skip
        # 질의형인데 public 칸이 없음
        ({"slots": [{"key": "topic", "label": "주제"}]}, "public 칸"),
        # 질의형인데 검색어 틀이 없음
        ({"news_query": ""}, "news_query"),
        # 검색어 틀에 공개 칸이 아닌 칸(사람) → 밖으로 나갈 수 있으므로 거부
        ({"news_query": "{topic} {person}"}, "public 칸이 아닙니다"),
        ({"news_query": "고정 낱말만"}, "칸 자리"),
    ],
)
def test_external_rules(tmp_path: Path, change: dict, msg: str) -> None:
    p = _write(tmp_path, _external(**change), name="t")
    with pytest.raises(TemplateError, match=msg):
        load_template(p)


def test_reserved_and_catalog_consistency() -> None:
    assert {"summary", "qa", "check", "sources", "meeting"} == RESERVED_SECTIONS
    assert CATALOG["naver_news"].mode == "query" and CATALOG["naver_news"].retention_days == 21
    assert all(s.mode == "collect" for n, s in CATALOG.items() if n != "naver_news")
    assert CATALOG["safety_sms"].verbatim  # 공공누리 4유형(변경금지)
