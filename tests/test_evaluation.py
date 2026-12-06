"""시나리오 평가 채점·실행 (EVALUATION.md): 답 맞추기, 지표, 결과에 덱 문장 없음."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from prep.agent.deck import Deck, Option, Question
from prep.agent.external import NO, SEND
from prep.agent.pipeline import build_deck
from prep.config import REPO_ROOT, SatsatServer, Settings
from prep.evaluation import answers_for, default_agreement, score, summarize, table_row
from test_deck_flow import FIRE, OV, PAGES, FakeSatsat, RuleModel, pool


def _q(qid: str, kind: str, options: list[tuple[str, str]], default: str) -> Question:
    return Question(qid, kind, "", "?", [Option(k, lb) for k, lb in options], default, 1,
                    status="defaulted", answer=default)  # fmt: skip


def test_answers_matched_to_option_labels() -> None:
    d = Deck("x", "x", "", {}, [])
    d.questions = [
        _q("Q1", "값갈림", [("a", "1보 (2023. 8. 1.)"), ("b", "최종보 (2023. 8. 9.)")], "b"),
        _q("Q2", "대상갈림", [("all", "모두 포함 (표시)"), ("t1", "태풍 '도래솔'")], "all"),
        _q("Q3", "외부", [(SEND, "보내기"), (NO, "보내지 않기")], NO),
        _q("Q4", "신뢰", [("include", "표시해서 넣기"), ("exclude", "넣지 않기")], "exclude"),
        _q("Q5", "부족", [], ""),
        _q("Q6", "값갈림", [("a", "가"), ("b", "나")], "a"),
    ]
    d.questions.append(_q("Q7", "값갈림", [("a", "x")], "a"))
    d.questions[-1].same_as = "Q1"  # 연결 질문은 답하지 않음
    chosen, unmatched = answers_for(d, {"값갈림": "최종보", "대상갈림": "도래솔", "외부": "허용",
                                        "신뢰": "넣지 않음", "정보부족": "모름"})  # fmt: skip
    assert chosen == {"Q1": "b", "Q2": "t1", "Q3": SEND, "Q4": "exclude", "Q5": ""}
    assert unmatched == 1  # Q6: '최종보'에 맞는 선택지 없음 → 기본값 유지
    assert default_agreement(d, chosen) == (3, 5)  # Q1·Q4·Q5(모름 = 칸 없이)가 기본값과 같음


SC = {
    "id": "t01",
    "template": "fire-briefing",
    "overview": OV,
    "must_cite": [{"doc": "화재감정 SOP", "section": "hypotheses"},
                  {"doc": "없는 문서", "section": "cases"},
                  {"doc": "예방 보도자료", "section": "hypotheses"}],  # 다른 섹션 근거 → 못 맞춤
    "planted": [{"kind": "정보부족", "item": "제품 모델명"}],
    "no_answer_sections": ["recall"],
    "must_not_claim": [{"value": "52", "as": "이번 사건 값"}],
    "answers": {"정보부족": "모름"},
}  # fmt: skip


def _texts() -> list[str]:
    deck = build_deck(FIRE, OV, model=RuleModel(), pool=pool(FakeSatsat()), user="kim")
    return [x.text for x in deck.all_sentences] + [p["text"] for p in PAGES.values() if p["text"]]


def test_score_counts_and_has_no_deck_text() -> None:
    deck = build_deck(FIRE, OV, model=RuleModel(), pool=pool(FakeSatsat()), user="kim")
    r = score(deck, FIRE, SC)
    assert r["must_cite"] == [1, 3] and r["must_cite_hit"] == [True, False, False]
    assert r["sentences"] == r["with_evidence"] > 0
    assert r["fabricated"] == 0  # 리콜 섹션은 비어 있음
    assert r["confused"] == 0  # 'current' 섹션 없음 → 요약에만 있으면 셈
    # 요약에 든 문장의 값은 혼동으로 센다 — 단 지난 사건 섹션(history) 문장은 표시가 붙어 빼고 셈
    x = deck.sections[0].sentences[0]
    deck.summary = [x.id]
    assert (
        score(deck, FIRE, SC | {"must_not_claim": [{"value": x.text[:6], "as": "t"}]})["confused"]
        == 1
    )
    import dataclasses

    hist = dataclasses.replace(FIRE, sections=tuple(
        dataclasses.replace(s, history=s.key == x.section) for s in FIRE.sections))  # fmt: skip
    assert (
        score(deck, hist, SC | {"must_not_claim": [{"value": x.text[:6], "as": "t"}]})["confused"]
        == 0
    )
    blob = json.dumps(r, ensure_ascii=False)
    assert not any(t[:12] in blob for t in _texts())  # 결과에 덱 문장 없음
    # 지어내기: 자료가 있는 섹션을 '없어야 함'으로 두면 셈
    assert score(deck, FIRE, SC | {"no_answer_sections": ["hypotheses"]})["fabricated"] >= 1
    s = summarize([r, r | {"planted": [0, 0], "extra_questions": 2}])
    assert s["must_cite_rate"] == round(2 / 6, 3) and s["extra_questions_clean"] == 2
    row = table_row("2026-12-04", "시험", s)
    assert row.startswith("| 2026-12-04 | 시험 | 2 | 33% (2/6) |")


def _load_runner():
    path = REPO_ROOT / "eval" / "run_scenarios.py"
    spec = importlib.util.spec_from_file_location("run_scenarios", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(mod)
    return mod


def _settings(tmp: Path, token: str = "sst_x") -> Settings:
    return Settings(data_dir=tmp / "data", satsat=(
        SatsatServer("fire", "http://127.0.0.1:8000", token),
        SatsatServer("admin", "http://127.0.0.1:8001", token)))  # fmt: skip


def test_runner_end_to_end_with_fakes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run = _load_runner()
    scen = tmp_path / "s.jsonl"
    live = {"id": "x01", "template": "disaster-meeting", "live": True, "overview": "가"}
    scen.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in (SC, live)),
                    encoding="utf-8")  # fmt: skip
    out = tmp_path / "res"
    argv = ["--scenarios", str(scen), "--out", str(out), "--change", "시험"]
    code = run.main(argv, settings=_settings(tmp_path), transport=FakeSatsat(), model=RuleModel())
    assert code == 0
    printed = capsys.readouterr().out
    assert (
        "t01" in printed
        and "x01    건너뜀 — 외부 시나리오" in printed
        and "| 시험 | 1 |" in printed
    )
    files = list(out.glob("*.json"))
    assert len(files) == 1
    res = json.loads(files[0].read_text(encoding="utf-8"))
    row = res["rows"][0]
    assert row["satsat_calls"] > 0 and row["llm_calls"] > 0 and row["must_cite"][0] == 1
    blob = files[0].read_text(encoding="utf-8") + printed
    assert not any(t[:12] in blob for t in _texts())  # 결과·출력에 덱 문장 없음
    assert OV not in blob


def test_runner_refuses_without_tokens(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run = _load_runner()
    assert run.main([], settings=_settings(tmp_path, token="")) == 2
    assert "token issue prep" in capsys.readouterr().out
