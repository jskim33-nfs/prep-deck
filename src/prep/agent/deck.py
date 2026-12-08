"""덱 데이터 (ARCHITECTURE 7절의 Evidence·Sentence 등, 저장 전 메모리 모양).

- 근거 번호(E1, E2 …)는 덱 전체에서 하나. 같은 (서버·문서·쪽)은 같은 번호.
- 문장 kind: quote(샅샅 원문 인용을 고치지 않고 그대로) · summary(AI 요약이거나 다듬은 문장).
- 등급 R1(내부 원문) · R2(AI 판독·AI 요약만) — 외부(R3~R5)는 실시간 구획(`external`)에만.
  외부 자료는 문장(Sentence)이 되지 않는다: 받은 그대로 따로 보여 주고 LLM에 넣지 않는다(P-09).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Literal

NO_DATA_TEXT = "자료에서 확인되지 않음"

SentenceKind = Literal["quote", "summary"]
SectionStatus = Literal["ok", "no_data", "blocked", "failed", "not_ready"]
CheckKind = Literal[
    "검증 실패",
    "자료 없음",
    "정보 부족",
    "서버 오류",
    "등급 확인",
    "섹션 제외",
    "기본값 적용",
    "외부 자료 오류",
]
QuestionKind = Literal["값갈림", "대상갈림", "부족", "신뢰", "외부"]
# open: 화면에 띄움 · answered: 사용자가 답함 · defaulted: 기본값으로 처리(언제든 답할 수 있음)
QuestionStatus = Literal["open", "answered", "defaulted"]
FREE_TEXT = "__text__"  # 정보 부족 질문: 선택지 대신 글로 답함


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
    doc_date: str = ""  # 샅샅 문서 날짜 '2025-11-05'·'2025-11'·'2025' (D-46), 모르면 ""
    # 샅샅이 이 쪽에서 그림·사진을 보고 설명을 붙였다 → 내보내기 그림 후보 (P-32, 검증 단계가 채움)
    has_figure: bool = False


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
    qa: str = ""  # '예상 질문과 답' 섹션: 이 문장이 답하는 예상 질문


@dataclass
class CheckItem:
    kind: CheckKind
    section: str
    text: str  # 확인할 문장 또는 설명
    reason: str
    evidence_ids: list[str] = field(default_factory=list)


@dataclass
class ExternalItem:
    """외부 자료 한 건. 제목·설명은 받은 그대로(강조 태그 포함) — 화면이 그릴 때만 처리한다."""

    id: str  # X1 …
    source: str  # prep.sources.CATALOG 이름
    tier: str  # R3 · R4 · R5
    title: str
    url: str  # 원문 링크
    description: str = ""
    published_at: str = ""  # ISO (출처가 준 게시 시각)
    fetched_at: str = ""  # ISO (받은 시각)
    expires_at: str = ""  # ISO — 출처 약관상 지워야 할 때 (네이버 21일, P-09)
    meta: str = ""  # 부처 등 짧은 출처 정보


@dataclass
class ExternalQuery:
    """질의형 출처에 보낸(또는 보내려는) 검색어 — 덱 화면 '외부 검색에 쓴 낱말'."""

    source: str
    text: str
    # local: 주기 수집형 — 받아 둔 목록에서 이 낱말로 골랐다(밖으로 보내지 않음)
    status: Literal["pending", "sent", "declined", "error", "local"] = "pending"
    sent_at: str = ""
    count: int = 0
    error: str = ""
    purged: bool = False  # 보관 기간이 지나 결과를 지움
    received: int = 0  # 거르기 전 받은 건수 (P-32)
    dropped: dict[str, int] = field(default_factory=dict)  # 거른 이유 → 건수 (관련 낮음·중복 …)


@dataclass
class Option:
    key: str  # 답으로 돌아오는 값
    label: str
    claims: list[str] = field(default_factory=list)  # 이 선택지를 받치는 후보(C1 …) — 미리보기
    evidence_ids: list[str] = field(default_factory=list)


@dataclass
class Question:
    """점검 단계의 질문 카드 (ARCHITECTURE 4.1). 기본값은 만들 때 이미 덱에 적용돼 있다."""

    id: str  # Q1 …
    kind: QuestionKind
    section: str  # 섹션 key ("" = 덱 전체, 예: 필수 칸)
    prompt: str
    options: list[Option]
    default: str  # Option.key (정보 부족은 "" = 칸 없이)
    priority: int  # 작을수록 먼저
    status: QuestionStatus = "open"
    answer: str | None = None  # 지금 덱에 적용된 답 (기본값이면 default)
    slot: str = ""  # 정보 부족: 채울 칸
    item: str = ""  # 값 갈림: 항목 이름 · 대상 갈림: 갈리는 칸 이름
    affects: list[str] = field(default_factory=list)  # 다시 만들 섹션
    same_as: str = ""  # 다른 섹션의 같은 갈림 질문 id → 그 답을 따른다(화면에 따로 띄우지 않음)
    # 카드로 묻지 않고 기본값으로 정리, '확인 필요'에 안내만 (보고 차수 갈림 → 최종보, P-26)
    notice: bool = False

    @property
    def free_text(self) -> bool:
        """정보 부족 중 글로 받는 칸 (선택형 칸은 선택지 key가 있다)."""
        return self.kind == "부족" and not any(o.key for o in self.options)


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
    checked: bool = False  # 점검 단계가 이 섹션의 갈림을 봤는가 (다시 조사하면 False)
    excluded: list[str] = field(default_factory=list)  # 질문 답(기본값 포함)으로 뺀 후보 C…
    retried: int = 0  # 못 찾아 질문을 바꿔 다시 물은 수 (PRD 4.2 P1)
    retry_found: int = 0  # 그중 근거를 찾은 수
    stale: int = 0  # recent_days보다 오래된 문서만 근거라 뺀 후보 문장 수 (지난 사건 보고)
    recent_days: int = 0  # 이 섹션이 따진 기간 (틀 설정, 화면 안내용)
    # recent_days보다 오래된 문서만 근거라 본문에서 뺀 샅샅 문장 — 버리지 않고 그 섹션 화면에
    # 접어서 보여 준다(문장이 아니라 참고, 요약·내보내기에 안 들어감) (P-31)
    stale_claims: list[Claim] = field(default_factory=list)
    period_lifted: bool = False  # 개요가 과거 사례를 요구해 기간 제한을 풀었다 (P-31)
    # 검색 상위에서 골라 제목으로 다시 물은 문서 (doc_id, P-28) — 작성 단계가 하나 이상 넣는다
    picked_docs: list[str] = field(default_factory=list)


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
    ask: bool = True  # False = "묻지 말고 진행" (모든 질문 기본값)
    questions: list[Question] = field(default_factory=list)
    tier_answers: dict[str, str] = field(default_factory=dict)  # 등급 → include|exclude (신뢰 질문)
    external: list[ExternalItem] = field(default_factory=list)
    external_queries: list[ExternalQuery] = field(default_factory=list)
    # 사용자 다듬기 (PRD 4.5 P1) — 문장 글(띄어쓰기 뺀) 기준이라 다시 만들어도 같은 글이면 따라간다
    removed: dict[str, list[str]] = field(default_factory=dict)  # 섹션 → 뺀 문장 글
    order: dict[str, list[str]] = field(default_factory=dict)  # 섹션 → 사용자가 정한 순서
    removed_sentences: list[Sentence] = field(default_factory=list)  # 되돌리기용
    # 참고 그림(P-37): 근거 확인 단계에서 한 번 골라 둔다 — 화면과 내보내기가 같은 그림.
    # None = 아직 안 고름(이전 덱 → 내보낼 때 고름).
    # 그림 바이트는 저장하지 않는다(샅샅에서 그때그때)
    figures: dict[str, list[str]] | None = None  # 섹션 → 근거 id
    figure_images: dict[str, str] = field(default_factory=dict)  # 근거 id → 샅샅 그림 경로

    def question(self, qid: str) -> Question | None:
        return next((q for q in self.questions if q.id == qid), None)

    def section(self, key: str) -> DeckSection:
        return next(s for s in self.sections if s.key == key)

    def sentence(self, sid: str) -> Sentence:
        return next(x for s in self.sections for x in s.sentences if x.id == sid)

    @property
    def all_sentences(self) -> list[Sentence]:
        return [x for s in self.sections for x in s.sentences]

    def shown_figures(self) -> dict[str, list[str]]:
        """골라 둔 그림 중 지금도 그 섹션 문장이 쓰는 근거만 (문장을 빼면 그 그림도 빠짐)."""
        out: dict[str, list[str]] = {}
        for s in self.sections:
            used = {e for x in s.sentences for e in x.evidence_ids}
            keep = [e for e in (self.figures or {}).get(s.key, []) if e in used]
            if keep:
                out[s.key] = keep
        return out

    def used_evidence(self) -> list[Evidence]:
        """출처 목록: 덱 문장이 실제로 쓴 근거만, 번호 순."""
        used = {e for x in self.all_sentences for e in x.evidence_ids}
        return [self.evidence[e] for e in sorted(used, key=lambda k: int(k[1:]))]


# ───────── 저장용 변환 (암호화 DB에 JSON으로) ─────────


def no_data_reason(s: DeckSection, *, screen: bool = False) -> str:
    """빈 섹션의 이유. recent_days로 지난 사건 보고만 뺀 경우 그렇다고 알린다.
    screen: 덱 화면용 — 바로 아래 '기간 밖 자료' 상자가 있으니 짧게."""
    if s.stale and not s.sentences:
        if screen and s.stale_claims:
            return f"최근 {s.recent_days}일 안 내부 보고 없음 — 지난 보고는 아래 '기간 밖 자료'에"
        where = ", 덱 화면 '기간 밖 자료'에서 볼 수 있음" if s.stale_claims else ""
        return (f"{NO_DATA_TEXT} — 최근 {s.recent_days}일 안 내부 보고 없음"
                f" (지난 보고 {s.stale}건 뺌{where})")  # fmt: skip
    return NO_DATA_TEXT


def summary_source(deck: Deck, x: Sentence) -> str:
    """핵심 요약 문장 꼬리표: 나온 섹션 제목. 기간 제한을 푼 섹션(P-31)이면 근거 문서 날짜를
    붙인다 — 요약에서 지난 자료가 지금 일처럼 읽히지 않게 ('현재 상황 · 2022')."""
    sec = next((s for s in deck.sections if s.key == x.section), None)
    if sec is None:
        return ""
    if not sec.period_lifted:
        return sec.title
    dates: list[str] = []
    for e in x.evidence_ids:
        d = deck.evidence[e].doc_date if e in deck.evidence else ""
        if d and d not in dates:
            dates.append(d)
    when = ", ".join(sorted(dates)[:2]) if dates else "날짜 모름"
    return f"{sec.title} · {when} 자료"


def filtered_note(q: ExternalQuery) -> str:
    """뉴스 거르기 안내 ('받은 20건 중 5건 — 중복 9·관련 낮음 4·많음 2'), 거른 게 없으면 ""."""
    if not q.dropped or q.received <= q.count:
        return ""
    why = "·".join(f"{k} {n}" for k, n in q.dropped.items())
    return f"받은 {q.received}건 중 {q.count}건 — {why}"


def deck_to_dict(d: Deck) -> dict:
    return asdict(d)


def deck_from_dict(raw: dict) -> Deck:
    sections = [
        DeckSection(
            **{k: v for k, v in s.items() if k not in ("claims", "sentences", "stale_claims")},
            claims=[Claim(**c) for c in s["claims"]],
            stale_claims=[Claim(**c) for c in s.get("stale_claims", [])],
            sentences=[Sentence(**x) for x in s["sentences"]],
        )
        for s in raw["sections"]
    ]
    questions = [
        Question(
            **{k: v for k, v in q.items() if k != "options"},
            options=[Option(**o) for o in q["options"]],
        )
        for q in raw.get("questions", [])
    ]
    skip = ("sections", "evidence", "check", "questions", "external", "external_queries",
            "removed_sentences")  # fmt: skip
    return Deck(
        **{k: v for k, v in raw.items() if k not in skip},
        sections=sections,
        evidence={k: Evidence(**e) for k, e in raw["evidence"].items()},
        check=[CheckItem(**c) for c in raw["check"]],
        questions=questions,
        external=[ExternalItem(**x) for x in raw.get("external", [])],
        external_queries=[ExternalQuery(**x) for x in raw.get("external_queries", [])],
        removed_sentences=[Sentence(**x) for x in raw.get("removed_sentences", [])],
    )
