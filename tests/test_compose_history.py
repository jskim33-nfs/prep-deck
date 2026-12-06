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


def test_reference_tags_removed_from_model_text() -> None:
    from prep.agent.compose import clean_text

    assert clean_text("재난문자 전파를 시행했습니다. (from: C14") == "재난문자 전파를 시행했습니다."
    assert clean_text("대피소 14곳 운영 [C3, C4]") == "대피소 14곳 운영"
    assert clean_text("CCTV 14대(C1) 설치") == "CCTV 14대 설치"


def test_failed_rewrite_falls_back_to_satsat_sentence() -> None:
    # 새솔도(P-32): 모델이 후보에 없는 기간('2026년 11월 26일~')을 붙여 지난 사건 섹션이 통째로
    # '검증 실패'로 비었다 → 재료가 된 샅샅 문장 그대로면 통과하므로 그것으로 되돌린다
    from prep.agent.deck import Deck
    from prep.agent.verify import verify_deck
    from prep.client.satsat import SatsatError

    class NoPages:
        def get(self, server: str):  # noqa: ANN201
            return self

        def page(self, *a: object, **k: object) -> None:
            raise SatsatError("admin", "없음")

    sec = DeckSection("past", "과거 유사 재난 대응", "internal")
    sec.claims = [
        Claim("C1", "총 9개 마을 주민 312명이 대피했다.", "quote", ["E2"], "admin", "q"),
        Claim("C2", "제설 장비를 전진 배치했다.", "quote", ["E2"], "admin", "q"),
    ]
    model = PickModel([])
    model.generate_json = lambda *a: {"sentences": [  # type: ignore[method-assign]
        {"text": "합성 대설(2026년 11월 26일~): 9개 마을 주민 312명이 대피했다.", "from": ["C1"]},
        {"text": "제설 장비를 240대 전진 배치했다.", "from": ["C2"]}]}  # fmt: skip
    compose_section(DIS, sec, model, {}, EV)
    deck = Deck("disaster-meeting", "t", "ov", {}, [sec], evidence=dict(EV))
    verify_deck(DIS, deck, NoPages(), user="kim")  # type: ignore[arg-type]
    texts = [x.text for x in sec.sentences]
    assert "총 9개 마을 주민 312명이 대피했다." in texts and "제설 장비를 전진 배치했다." in texts
    assert sec.status == "ok" and not [c for c in deck.check if c.kind == "검증 실패"]


def test_picked_docs_get_at_least_one_sentence() -> None:
    """검색 상위에서 골라 다시 물은 문서(P-28)는 후보가 있으면 한 문장 이상 (평가 f04·f05)."""
    fire = load_templates(REPO_ROOT / "templates")["fire-briefing"]
    sec = DeckSection("cases", "유사 감정 사례", "internal")
    for i in range(7):  # 보도자료 7문장
        sec.claims.append(Claim(f"C{i + 1}", f"보도자료 내용 {i}", "quote", ["E1"], "fire", "q"))
    sec.claims.append(Claim("C8", "골라 물은 문서 내용", "quote", ["E3"], "fire", "q2"))
    sec.picked_docs = ["c" * 64]
    # 자리가 있으면 덧붙임
    compose_section(fire, sec, PickModel(["C1", "C2"]), {}, EV)
    assert [x.from_claims for x in sec.sentences] == [["C1"], ["C2"], ["C8"]]
    assert sec.sentences[-1].text == "골라 물은 문서 내용"
    # 꽉 차면 같은 문서에서 여러 문장 나온 것 중 마지막을 비우고 넣음
    compose_section(fire, sec, PickModel(["C1", "C2", "C3", "C4", "C5", "C6"]), {}, EV)
    assert [x.from_claims[0] for x in sec.sentences] == ["C1", "C2", "C3", "C4", "C5", "C8"]
    # 이미 들어갔으면 그대로
    compose_section(fire, sec, PickModel(["C8", "C1"]), {}, EV)
    assert [x.from_claims[0] for x in sec.sentences] == ["C8", "C1"]


def test_claim_terms_keep_only_on_topic_claims() -> None:
    """리콜 섹션(claim_terms): 리콜 이야기가 없는 후보는 쓰지 않는다 (평가 f05)."""
    fire = load_templates(REPO_ROOT / "templates")["fire-briefing"]
    assert "리콜" in fire.section("recall").claim_terms
    sec = DeckSection("recall", "제품 리콜", "internal")
    c1 = Claim("C1", "멀티탭 접점부 발열로 절연이 파괴된다.", "quote", ["E1"], "fire", "q")
    c2 = Claim("C2", "합성 멀티탭 모델은 2025년 리콜을 했다.", "quote", ["E1"], "fire", "q")
    sec.claims = [c1, c2]
    compose_section(fire, sec, PickModel(["C1", "C2"]), {}, EV)
    assert [x.from_claims for x in sec.sentences] == [["C2"]]
    sec.claims = sec.claims[:1]
    compose_section(fire, sec, PickModel(["C1"]), {}, EV)
    assert sec.sentences == [] and sec.status == "no_data"
