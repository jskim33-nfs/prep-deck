"""덱 데이터 (ARCHITECTURE 7절의 Evidence·Sentence 등, 저장 전 메모리 모양).

- 근거 번호(E1, E2 …)는 덱 전체에서 하나. 같은 (서버·문서·쪽)은 같은 번호.
- 문장 kind: quote(샅샅 원문 인용을 고치지 않고 그대로) · summary(AI 요약이거나 다듬은 문장).
- 등급 R1(내부 원문) · R2(AI 판독·AI 요약만) — 외부(R3~R5)는 실시간 구획에서만 (다음 작업).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Literal

NO_DATA_TEXT = "자료에서 확인되지 않음"

SentenceKind = Literal["quote", "summary"]
SectionStatus = Literal["ok", "no_data", "blocked", "failed", "not_ready"]
CheckKind = Literal["검증 실패", "자료 없음", "정보 부족", "서버 오류", "등급 확인", "섹션 제외"]


@dataclass
class Evidence:
    id: str  # E1 …
    server: str
    doc_id: str
    page_no: int
    title: str
    url: str  # 샅샅 원본 화면
    tier: str = "R1"  # 검증 단계가 쪽 글을 보고 R2로 낮출 수 있음
    ai_read: bool = False  # 쪽 원문 글자 없이 AI 판독·그림 설명만


@dataclass
class Claim:
    """샅샅 답변 문장 하나 (작성 단계의 후보)."""

    id: str  # C1 … (섹션 안)
    text: str
    kind: SentenceKind
    evidence_ids: list[str]
    server: str
    query: str


@dataclass
class Sentence:
    id: str  # 섹션key-번호
    section: str
    text: str
    evidence_ids: list[str]
    kind: SentenceKind
    from_claims: list[str] = field(default_factory=list)
    tier: str = "R1"
    marked: bool = False  # 등급 정책 include_marked → 화면에 표시
    verified: bool = False


@dataclass
class CheckItem:
    kind: CheckKind
    section: str
    text: str  # 확인할 문장 또는 설명
    reason: str
    evidence_ids: list[str] = field(default_factory=list)


@dataclass
class DeckSection:
    key: str
    title: str
    kind: str  # internal | live
    status: SectionStatus = "ok"
    queries: list[str] = field(default_factory=list)
    claims: list[Claim] = field(default_factory=list)
    sentences: list[Sentence] = field(default_factory=list)
    errors: dict[str, str] = field(default_factory=dict)  # 서버 → 오류 종류
    blocked_by: list[str] = field(default_factory=list)


@dataclass
class Deck:
    template: str
    title: str
    overview: str
    slots: dict[str, str]
    sections: list[DeckSection]
    evidence: dict[str, Evidence] = field(default_factory=dict)
    summary: list[str] = field(default_factory=list)  # Sentence.id
    check: list[CheckItem] = field(default_factory=list)
    missing_required: list[str] = field(default_factory=list)
    timings: dict[str, float] = field(default_factory=dict)  # 단계 → 초

    def section(self, key: str) -> DeckSection:
        return next(s for s in self.sections if s.key == key)

    def sentence(self, sid: str) -> Sentence:
        return next(x for s in self.sections for x in s.sentences if x.id == sid)

    @property
    def all_sentences(self) -> list[Sentence]:
        return [x for s in self.sections for x in s.sentences]

    def used_evidence(self) -> list[Evidence]:
        """출처 목록: 덱 문장이 실제로 쓴 근거만, 번호 순."""
        used = {e for x in self.all_sentences for e in x.evidence_ids}
        return [self.evidence[e] for e in sorted(used, key=lambda k: int(k[1:]))]


# ───────── 저장용 변환 (암호화 DB에 JSON으로) ─────────


def deck_to_dict(d: Deck) -> dict:
    return asdict(d)


def deck_from_dict(raw: dict) -> Deck:
    sections = [
        DeckSection(
            **{k: v for k, v in s.items() if k not in ("claims", "sentences")},
            claims=[Claim(**c) for c in s["claims"]],
            sentences=[Sentence(**x) for x in s["sentences"]],
        )
        for s in raw["sections"]
    ]
    return Deck(
        **{k: v for k, v in raw.items() if k not in ("sections", "evidence", "check")},
        sections=sections,
        evidence={k: Evidence(**e) for k, e in raw["evidence"].items()},
        check=[CheckItem(**c) for c in raw["check"]],
    )
