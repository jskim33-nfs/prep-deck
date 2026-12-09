"""리콜 목록을 '제품 리콜' 섹션 안에 (P-43): 섹션 external 출처는 그 섹션 안 외부 묶음에만,
실시간 구획에서는 빠진다. 화면·내보내기 같은 구성. 자료는 합성."""

from __future__ import annotations

from pathlib import Path

import pytest

from prep.agent.deck import Deck, DeckSection, ExternalItem, ExternalQuery, Sentence
from prep.export.doc import build_export
from prep.templates import TemplateError, load_template, load_templates
from prep.web.app import deck_view

TEMPLATES = Path(__file__).resolve().parents[1] / "templates"


def _deck() -> Deck:
    s = Sentence("recall-1", "recall", "누리가전 김치냉장고 릴레이 결함이 보고되었다.", [], "quote")
    sections = [
        DeckSection("recall", "제품 리콜", "internal", sentences=[s]),
        DeckSection("live", "외부 공개 자료(뉴스)", "live"),
    ]
    d = Deck("fire-briefing", "t", "ov", {"product": "차량", "model": "누리카"}, sections)
    d.external = [
        ExternalItem("X1", "car_recall", "R3", "[자동차 리콜] 누리카 · 누리모터스",
                     "https://www.data.go.kr/data/15125831/fileData.do", "리콜 사유: 연료 누유",
                     "2019-05-27T00:00:00+09:00", "2026-12-09T00:00:00+00:00"),
        ExternalItem("X2", "naver_news", "R4", "누리카 화재 기사", "https://news.example/1",
                     "", "2026-12-08T00:00:00+00:00", "2026-12-09T00:00:00+00:00"),
    ]  # fmt: skip
    d.external_queries = [
        ExternalQuery("car_recall", "자동차 · 누리카", "local", count=1),
        ExternalQuery("naver_news", "누리카 화재", "sent", count=1),
    ]
    d.tier_answers = {"R4": "include"}
    return d


def test_recall_items_live_in_recall_section_not_in_live() -> None:
    t = load_templates(TEMPLATES)["fire-briefing"]
    v = deck_view(_deck(), t, {}, connected=["naver_news", "safety_recall", "car_recall"])
    rec = next(s for s in v["sections"] if s["key"] == "recall")
    assert [x["kind"] for x in rec["live"]["items"]] == ["car_recall"]
    assert [q["kind"] for q in rec["live"]["queries"]] == ["car_recall"]
    assert {s["name"] for s in rec["live"]["sources"]} == {"safety_recall", "car_recall"}
    assert rec["external_title"] == "공식 리콜 목록"
    assert rec["internal_title"] == "내부 자료의 결함·리콜 언급"
    assert len(rec["sentences"]) == 1  # 내부 근거 문장은 그대로 (리콜 목록은 문장이 아님)
    assert [x["kind"] for x in v["live"]["items"]] == ["naver_news"]
    assert [q["kind"] for q in v["live"]["queries"]] == ["naver_news"]
    assert all(s["name"] == "naver_news" for s in v["live"]["sources"])


def test_export_puts_recall_list_inside_recall_section() -> None:
    t = load_templates(TEMPLATES)["fire-briefing"]
    texts = [b.text for b in build_export(_deck(), t).blocks]
    i_rec = next(i for i, x in enumerate(texts) if x.endswith(". 제품 리콜"))
    i_live = next(i for i, x in enumerate(texts) if x.endswith(". 외부 공개 자료(뉴스)"))
    i_list = next(i for i, x in enumerate(texts) if "[자동차 리콜] 누리카" in x)
    i_news = next(i for i, x in enumerate(texts) if "누리카 화재 기사" in x)
    assert i_rec < texts.index("가. 공식 리콜 목록") < i_list < texts.index(
        "나. 내부 자료의 결함·리콜 언급") < i_live < i_news  # fmt: skip


def _write(tmp_path: Path, sections: str) -> Path:
    p = tmp_path / "x.yaml"
    p.write_text(
        "name: x\ntitle: 시험\nsatsat: [fire]\n"
        "slots:\n  - {key: product, label: 제품, public: true}\n"
        f"sections:\n{sections}"
        "policy: {R1: include, R2: include, R3: include, R4: exclude, R5: exclude}\n"
        "external_sources: [safety_recall, kma_warning]\n",
        encoding="utf-8",
    )
    return p


def test_section_external_rules(tmp_path: Path) -> None:
    ok = ("  - {key: recall, title: 리콜, queries: ['{product} 리콜'], external: [safety_recall]}\n"
          "  - {key: live, title: 외부, kind: live}\n")  # fmt: skip
    t = load_template(_write(tmp_path, ok))
    assert t.homed_sources == {"safety_recall"}
    # external_sources에 없는 출처
    bad = ok.replace("external: [safety_recall]", "external: [car_recall]")
    with pytest.raises(TemplateError):
        load_template(_write(tmp_path, bad))
    # 실시간 섹션에 external
    bad = ("  - {key: recall, title: 리콜, queries: ['{product} 리콜']}\n"
           "  - {key: live, title: 외부, kind: live, external: [safety_recall]}\n")  # fmt: skip
    with pytest.raises(TemplateError):
        load_template(_write(tmp_path, bad))
