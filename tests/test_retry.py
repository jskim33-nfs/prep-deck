"""못 찾은 하위 질문 바꿔 묻기 (PRD 4.2 P1).

한 번만, 서버 오류엔 안 함, 개인정보 거름, 원래 질문의 답으로.
"""

from __future__ import annotations

from prep.agent.pipeline import build_deck
from prep.agent.plan import make_rephraser
from test_deck_flow import FIRE, OV, SLOTS, FakeSatsat, RuleModel, pool

RECALL_Q = "김치냉장고 리콜"
ALT = "김치냉장고 화재 사례"


class RetryModel(RuleModel):
    def __init__(self, alt: str = ALT + " 010-1234-5678") -> None:
        super().__init__()
        self.alt = alt
        self.asked: list[str] = []

    def generate_json(self, system: str, user: str, schema: dict) -> dict:
        if "query" in schema["properties"]:
            q = user.split("원래 질문: ")[1]
            self.asked.append(q)
            return {"query": self.alt if q == RECALL_Q else ""}
        return super().generate_json(system, user, schema)


def test_empty_query_is_rephrased_once_and_kept_under_original() -> None:
    fake, model = FakeSatsat(), RetryModel()
    deck = build_deck(FIRE, OV, model=model, pool=pool(fake), user="kim")
    rec = deck.section("recall")
    assert rec.retried == 1 and rec.retry_found == 1
    assert [c.query for c in rec.claims] == [RECALL_Q]  # 원래 하위 질문의 답으로
    assert ALT in fake.queries and not any("010-" in q for q in fake.queries)  # 개인정보 거름
    assert fake.queries.count(ALT) == 1  # 한 번만
    # 찾은 하위 질문은 바꾸지 않는다
    assert "김치냉장고 화재 감정 SOP 확인할 점" not in model.asked
    # 바꿔 물어 받은 글에 리콜 이야기가 없으면 리콜 섹션(claim_terms)에 쓰지 않는다
    assert rec.sentences == [] and rec.status == "no_data"


def test_no_retry_on_server_error_or_same_query() -> None:
    model = RetryModel()
    deck = build_deck(FIRE, OV, model=model, pool=pool(FakeSatsat(fail={"fire"})), user="kim")
    assert RECALL_Q not in model.asked  # 서버 오류는 질문 탓이 아님
    assert deck.section("recall").retried == 0

    same = RetryModel(alt=RECALL_Q + " ")
    deck = build_deck(FIRE, OV, model=same, pool=pool(FakeSatsat()), user="kim")
    rec = deck.section("recall")
    assert rec.retried == 0 and rec.status == "no_data"  # 그래도 없으면 '자료 없음'


def test_without_model_no_retry() -> None:
    assert make_rephraser(FIRE, dict(SLOTS), None) is None
    deck = build_deck(FIRE, OV, model=None, pool=pool(FakeSatsat()), user="kim")
    assert all(s.retried == 0 for s in deck.sections)
