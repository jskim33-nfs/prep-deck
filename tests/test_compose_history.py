"""지난 사건 섹션 작성: 문서별로 묶어 보여 주고, 한 문서 최대 2문장·최종보 하나 이상 (P-30).

실제 평가(2026-12-06, n03): 모델이 한 보도자료에서 4문장을 고르고, 후보에 있던 최종보는
하나도 고르지 않았다. 자료는 모두 합성.
"""

from __future__ import annotations

from prep.agent.compose import MAX_PER_DOC, compose_section, primary_doc
from prep.agent.deck import Claim, DeckSection, Evidence
from prep.config import REPO_ROOT
from prep.templates import load_templates

DIS = load_templates(REPO_ROOT / "templates")["disaster-meeting"]
EV = {
    "E1": Evidence("E1", "admin", "a" * 64, 1, "보도자료_합성도 산불 대응 결과(3.28.)", "u"),
    "E2": Evidence("E2", "admin", "b" * 64, 1, "합성군 산불 상황보고(최종보)", "u"),
    "E3": Evidence("E3", "admin", "c" * 64, 1, "합성군 산불 상황보고(2보)", "u"),
}


class PickModel:
    model_id = "pick"

    def __init__(self, ids: list[str]) -> None:
        self.ids = ids
        self.user = ""
        self.system = ""

    def generate_json(self, system: str, user: str, schema: dict) -> dict:
        self.system, self.user = system, user
        return {"sentences": [{"text": f"{i} 문장", "from": [i]} for i in self.ids]}


def _sec() -> DeckSection:
    sec = DeckSection("past", "과거 유사 재난 대응", "internal")
    for i in range(4):  # 보도자료 4문장
        sec.claims.append(Claim(f"C{i + 1}", f"보도자료 내용 {i}", "quote", ["E1"], "admin", "q"))
    sec.claims.append(Claim("C5", "최종보 피해 내용", "quote", ["E3", "E2"], "admin", "q"))
    sec.claims.append(Claim("C6", "2보 피해 내용", "quote", ["E3"], "admin", "q"))
    return sec


def test_primary_doc_prefers_latest_report() -> None:
    assert primary_doc(_sec().claims[4], EV) == "합성군 산불 상황보고(최종보)"
    assert primary_doc(_sec().claims[0], EV).startswith("보도자료")


def test_history_section_caps_per_doc_and_adds_final_report() -> None:
    sec = _sec()
    model = PickModel(["C1", "C2", "C3", "C4", "C6"])  # 최종보(C5)를 고르지 않음
    compose_section(DIS, sec, model, {}, EV)
    froms = [x.from_claims for x in sec.sentences]
    assert froms == [["C1"], ["C2"], ["C6"], ["C5"]]  # 보도자료는 2문장까지, 최종보는 채워 넣음
    assert sum(1 for f in froms if f[0] in ("C1", "C2", "C3", "C4")) == MAX_PER_DOC
    assert sec.sentences[-1].text == "최종보 피해 내용"  # 채워 넣은 문장은 후보 그대로
    # 모델에는 문서별로 묶어 보여 주고 지난 사건 규칙을 덧붙인다
    assert "[문서: 합성군 산불 상황보고(최종보)]" in model.user and "최종보" in model.system


def test_other_sections_unchanged() -> None:
    sec = _sec()
    sec.key = "current"
    model = PickModel(["C1", "C2", "C3", "C4"])
    compose_section(DIS, sec, model, {}, EV)
    assert len(sec.sentences) == 4 and "[문서:" not in model.user
