"""예상 질문과 답 (PRD 5절 5번): 틀의 qa → 공통 섹션, 질문마다 근거 달린 답, 없으면 확인 필요."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from prep.agent.compose import compose_section
from prep.agent.deck import Claim, DeckSection
from prep.agent.pipeline import build_deck
from prep.config import REPO_ROOT
from prep.export.doc import build_export
from prep.templates import QA_KEY, TemplateError, load_template
from prep.web.app import deck_view
from test_deck_flow import DOC_A, DOC_C, FIRE, OV, PAGES, FakeSatsat, RuleModel, pool

Q_COUNT = "김치냉장고 화재는 최근 몇 년간 얼마나 발생했나?"
Q_KEEP = "합동 감식 때 김치냉장고 잔해는 어떻게 수거·보존하나?"
Q_TELL = "김치냉장고 화재를 막으려면 사용자에게 무엇을 안내하나?"


class QaSatsat(FakeSatsat):
    """예상 질문 둘에는 답, 셋째는 자료 없음."""

    def __call__(self, method: str, url: str, headers: dict, body: bytes | None, timeout: float):
        if url.endswith("/api/answer"):
            q = json.loads(body or b"{}")["q"]
            hit = {
                ("admin", "얼마나 발생"): ("2025년 김치냉장고 화재는 52건이다.", DOC_C, 2),
                ("fire", "수거"): ("컴프레서 기동 릴레이 주변 용융흔을 확인한다.", DOC_A, 3),
            }
            server = "fire" if ":8000" in url else "admin"
            for (sv, word), (text, doc, p) in hit.items():
                if sv == server and word in q:
                    self.queries.append(q)
                    title = PAGES[(doc, p)]["title"]
                    return 200, json.dumps({"found": True,
                        "sentences": [{"text": text, "evidence": [1], "kind": "quote"}],
                        "evidence": [{"n": 1, "doc_id": doc, "page_no": p, "title": title}],
                    }).encode()  # fmt: skip
        return super().__call__(method, url, headers, body, timeout)


class QaModel(RuleModel):
    """예상 질문 답: 질문마다 첫 후보 + 심은 반칙(다른 질문의 후보, 없는 질문 번호)."""

    def __init__(self) -> None:
        super().__init__()
        self.qa_user = ""

    def generate_json(self, system: str, user: str, schema: dict) -> dict:
        if QA_KEY in schema["properties"]:  # 계획: 예상 질문 하나 보강 (개요의 전화번호는 지워져야)
            return {QA_KEY: [Q_TELL + " 010-1234-5678"]}
        if "answers" not in schema["properties"]:
            return super().generate_json(system, user, schema)
        self.qa_user = user
        groups: dict[int, list[tuple[str, str]]] = {}
        cur = 0
        for line in user.splitlines():
            if m := re.match(r"질문 (\d+): ", line):
                cur = int(m[1])
                groups[cur] = []
            elif m := re.match(r"\s+(C\d+): (.+)$", line):
                groups[cur].append((m[1], m[2]))
        out = []
        for qi, cs in groups.items():
            if cs:
                out.append({"q": qi, "text": cs[0][1], "from": [cs[0][0]]})
        other = next((cs[0][0] for cs in groups.values() if cs), "C1")
        empty = next((qi for qi, cs in groups.items() if not cs), 99)
        out.append({"q": empty, "text": "다른 질문 후보로 지어낸 답", "from": [other]})
        out.append({"q": 99, "text": "없는 질문", "from": ["C1"]})
        return {"answers": out}


def _deck(model: RuleModel | None = None):
    return build_deck(FIRE, OV, model=model or RuleModel(), pool=pool(QaSatsat()), user="kim")


def test_template_appends_qa_section_last() -> None:
    keys = [s.key for s in FIRE.sections]
    assert keys[-1] == QA_KEY and keys[-2] == "live"  # PRD 5절: 실시간 구획 다음
    qa = FIRE.section(QA_KEY)
    assert qa.kind == "internal" and not qa.target_split and len(qa.queries) == 2  # 셋째는 보강


@pytest.mark.parametrize(
    ("qa", "msg"),
    [(["a", "b", "c", "d"], "3개까지"), (["{nope} 사례는?"], "정의된 칸이 아닙니다")],
)
def test_template_qa_rules(tmp_path: Path, qa: list[str], msg: str) -> None:
    src = (REPO_ROOT / "templates" / "_example.yaml").read_text(encoding="utf-8")
    p = tmp_path / "_example.yaml"
    p.write_text(src + "qa: " + json.dumps(qa, ensure_ascii=False) + "\n", encoding="utf-8")
    with pytest.raises(TemplateError, match=msg):
        load_template(p)


def test_answers_grouped_by_question_and_unanswered_go_to_check() -> None:
    deck = _deck()  # 보강 없음 + 모델이 qa 답을 비워 돌려줌 → 이 경우도 확인 필요로
    assert deck.section(QA_KEY).sentences == []
    pending = [c.text for c in deck.check if c.section == QA_KEY]
    assert pending == [Q_COUNT, Q_KEEP]

    model = QaModel()
    deck = _deck(model)
    qa = deck.section(QA_KEY)
    assert qa.queries == [Q_COUNT, Q_KEEP, Q_TELL]  # 모델 보강, 개인정보 패턴 지움
    assert {x.qa for x in qa.sentences} == {Q_COUNT, Q_KEEP}
    # 질문마다 그 질문의 후보만 재료 — 다른 질문 후보로 쓴 답·없는 질문 번호는 버림
    assert all("지어낸" not in x.text and "없는 질문" not in x.text for x in qa.sentences)
    by_q = {x.qa: x for x in qa.sentences}
    assert deck.evidence[by_q[Q_COUNT].evidence_ids[0]].doc_id == DOC_C
    assert deck.evidence[by_q[Q_KEEP].evidence_ids[0]].doc_id == DOC_A
    assert all(x.verified for x in qa.sentences)
    # 답 없는 질문만 확인 필요로 (섹션 제외 줄은 따로 만들지 않음)
    items = [(c.kind, c.text) for c in deck.check if c.section == QA_KEY]
    assert items == [("자료 없음", Q_TELL)]
    # 요약에는 넣지 않음 (본문과 겹침)
    assert not any(s.startswith(QA_KEY + "-") for s in deck.summary)
    assert "질문 1: " + Q_COUNT in model.qa_user and OV not in model.qa_user  # 개요 원문은 안 줌


def test_qa_without_model_uses_first_claim_per_question() -> None:
    sec = DeckSection(QA_KEY, "예상 질문과 답", "internal", queries=["가 질문?", "나 질문?"])
    sec.claims = [Claim("C1", "가 답1", "quote", ["E1"], "fire", "가  질문?"),
                  Claim("C2", "가 답2", "quote", ["E1"], "fire", "가 질문?"),
                  Claim("C3", "나 답", "summary", ["E2"], "admin", "나 질문?")]  # fmt: skip
    compose_section(FIRE, sec, None)
    assert [(x.qa, x.text, x.kind) for x in sec.sentences] == [
        ("가 질문?", "가 답1", "quote"),
        ("나 질문?", "나 답", "summary"),
    ]


def test_view_and_export_show_question_then_answers() -> None:
    deck = _deck(QaModel())
    v = deck_view(deck, FIRE, {})
    qa = next(s for s in v["sections"] if s["key"] == QA_KEY)
    assert [g["question"] for g in qa["qa"]] == [Q_COUNT, Q_KEEP, Q_TELL]
    assert [len(g["answers"]) for g in qa["qa"]] == [1, 1, 0]
    assert all(g["answers"][0]["evidence"] for g in qa["qa"][:2])
    # 다른 섹션의 하위 질문은 화면에 보내지 않는다
    assert all("qa" not in s for s in v["sections"] if s["key"] != QA_KEY)

    doc = build_export(deck, FIRE)
    lines = [b.strong + b.text for b in doc.blocks]
    i = lines.index(f"문) {Q_COUNT}")
    assert lines[i + 1].startswith("○ 2025년") and doc.blocks[i + 1].notes  # 답은 각주
    assert not doc.blocks[i].notes  # 질문(묻는 말)은 근거 없음
    j = lines.index(f"문) {Q_TELL}")
    assert lines[j + 1] == "자료에서 확인되지 않음 — 회의 전에 답을 준비하세요"
    heads = [b.text for b in doc.blocks if b.kind == "heading"]
    assert (
        heads.index(next(h for h in heads if "예상 질문과 답" in h))
        == heads.index(next(h for h in heads if "외부 공개 자료" in h)) + 1
    )
