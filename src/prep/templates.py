"""덱 틀 로더 (`templates/*.yaml`): 회의 종류별 섹션·필수 정보 칸·샅샅 서버·등급 정책.

새 회의 종류는 틀 파일만 추가한다 (코드 수정 없음, ARCHITECTURE 8절).
읽을 때 아래를 검사해 잘못된 틀은 서버가 뜨기 전에 막는다.

- 질의 안의 `{칸}`은 그 틀의 칸이어야 한다.
- 등급 정책은 R1~R5 모두, 값은 include · include_marked · ask · exclude.
- 실시간(외부) 섹션은 외부 등급(R3~R5) 중 하나라도 허용할 때만, 외부 출처는 알려진 커넥터만.
- 질의형 외부 검색(auto·confirm)은 질의형 출처가 있고 그 등급을 빼지 않을 때만.
- 공통 섹션(회의 정보·요약·예상 질문·확인 필요·출처)은 코드가 만든다 → 틀에서 같은 이름 금지.
- 칸의 `public: true`만 외부 질의어 재료가 될 수 있다(sources/query.py가 이 표시만 본다).
"""

from __future__ import annotations

import re
import string
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import yaml

from prep.sources import CATALOG

TIERS = ("R1", "R2", "R3", "R4", "R5")
EXTERNAL_TIERS = ("R3", "R4", "R5")
POLICY_VALUES = ("include", "include_marked", "ask", "exclude")
EXTERNAL_QUERY = ("auto", "confirm", "off")
SECTION_KINDS = ("internal", "live")
# 코드가 모든 덱에 붙이는 공통 섹션 (PRD 5절)
RESERVED_SECTIONS = frozenset({"meeting", "summary", "qa", "check", "sources"})
MAX_QUESTIONS_LIMIT = 3  # PRD: 한 번에 최대 3개
MAX_QUERIES_PER_SECTION = 3  # ARCHITECTURE 4: 섹션당 1~3개
MAX_RECENT_DAYS = 365  # 섹션 recent_days 상한
MAX_PICK_DOCS = 3  # 섹션 pick_docs 상한 (문서마다 샅샅 답변 한 번)
DEFAULT_DOC_QUESTION = "{title}의 주요 내용은?"
# 예상 질문과 답 (PRD 5절 5번): 틀의 `qa:`가 있으면 코드가 실시간 구획 뒤에 붙이는 공통 섹션
QA_KEY = "qa"
QA_TITLE = "예상 질문과 답"
QA_NOTE = (
    "회의에서 참석자(유관기관·상급자)가 물을 만한 질문 중 "
    "절차·기준·과거 사례·통계로 답할 수 있는 것. 질문 형태로(…는? …했나?) 쓰고, "
    "이번 사건의 아직 모르는 현장 사실(당시 상태 등)은 묻지 않는다. "
    "개요에 없는 사실·원인 단정은 넣지 않는다"
)
_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_NAME_RE = re.compile(r"^_?[a-z][a-z0-9-]{0,47}$")  # '_'로 시작 = 예시(서버가 읽지 않음)

Policy = Literal["include", "include_marked", "ask", "exclude"]


class TemplateError(ValueError):
    """틀 파일이 형식·정책 규칙을 어길 때 (메시지에 파일 이름과 위치)."""


UNKNOWN_CHOICE = "모름"  # 모든 질문 카드에 코드가 붙이는 선택지 → 틀의 choices에는 쓰지 않음
MAX_CHOICES = 6


@dataclass(frozen=True)
class Choice:
    """선택형 칸의 선택지. value가 칸 값(질의에 쓰임, ''이면 칸을 비운 채 일반 질의 — 예: '다른
    제조사'), key가 답으로 오는 값(기본 value), terms가 개요에 있으면 묻지 않고 채움."""

    label: str
    value: str
    terms: tuple[str, ...] = ()
    key: str = ""

    def __post_init__(self) -> None:
        if not self.key:
            object.__setattr__(self, "key", self.value)


@dataclass(frozen=True)
class Slot:
    key: str
    label: str
    required: bool = False
    public: bool = False  # 외부 질의어 재료로 쓸 수 있는 공개 칸 (사건·재난 이름, 지역, 제품)
    ask_if_split: bool = False  # 자료가 이 칸으로 갈리면 사용자에게 묻는다 (대상 갈림)
    # 필수는 아니지만 비어 있으면 묻는다 (정보 부족, 예: 제품 모델명 — 리콜 해당 여부가 갈림)
    ask_if_missing: bool = False
    ask_when: str = ""  # ask_if_missing을 이 칸이 채워졌을 때만 (예: 제품이 있을 때만 모델을 묻기)
    # ask_if_missing을 이 섹션에서 자료가 나왔을 때만 (예: 리콜 자료가 있을 때만 모델을 묻기 —
    # 리콜이 없으면 모델을 알아도 덱이 달라지지 않음)
    ask_if_found: str = ""
    # ask_when 칸 값에 이 낱말 중 하나가 있을 때만 (예: 제품이 차량일 때만 차종·연료를 묻기)
    ask_when_terms: tuple[str, ...] = ()
    # 선택형 칸: 질문 카드가 글 대신 선택지로 (+ 코드가 '모름'을 붙임)
    choices: tuple[Choice, ...] = ()
    hint: str = ""  # 개요에서 뽑을 때 LLM에 줄 설명

    def choice_for(self, text: str) -> Choice | None:
        """값·이름이 선택지와 같거나 개요 낱말(terms·value)이 든 선택지가 하나뿐이면 그것."""
        flat = re.sub(r"\s+", "", text)
        same = [
            c
            for c in self.choices
            if c.value and flat in (re.sub(r"\s+", "", c.value), re.sub(r"\s+", "", c.label))
        ]
        if same:
            return same[0]
        hits = [c for c in self.choices
                if any(w and w in flat for w in (c.value, *c.terms))]  # fmt: skip
        return hits[0] if len(hits) == 1 else None


@dataclass(frozen=True)
class Section:
    key: str
    title: str
    kind: Literal["internal", "live"] = "internal"
    queries: tuple[str, ...] = ()  # 하위 질문 틀 (`{칸}` 채움). live 섹션은 비움
    satsat: tuple[str, ...] = ()  # 이 섹션만 부를 샅샅 서버 (비우면 틀 전체 설정)
    note: str = ""  # 작성 단계에 줄 섹션 설명 (무엇을 모으는지)
    # 점검 단계가 '대상 갈림'(다른 모델·지역 등)을 묻는가. 원래 여러 사건을 모으는 섹션은 false
    target_split: bool = True
    # 이 섹션은 최근 며칠 안 문서만 근거로 (샅샅 문서 날짜, D-46). 0 = 따지지 않음.
    # '현재 상황'처럼 지금 사건만 모으는 섹션에 — 같은 지역 지난 사건 보고를 지금 일로 쓰지 않게
    recent_days: int = 0
    # 지난 사건 자료를 모으는 섹션(과거 대응 등). 이번 사건 자료(recent_days 섹션)가 비면
    # 핵심 요약에 이 섹션 문장은 1개까지만 — 지난 사건 숫자가 이번 일처럼 요약 맨 위에 오지 않게
    history: bool = False
    # 검색 상위 문서를 골라 그 제목으로 다시 묻기 (P-28). 문서 이름을 나열한 질의는 샅샅 답변이
    # 못 만들고, 답변은 상위 근거 중 한두 문서만 쓴다 → 검색이 찾은 문서를 제목으로 콕 집어 묻는다.
    # 같은 보고 묶음(1보·2보·최종보)은 최종보 하나만. 0 = 안 함
    pick_docs: int = 0
    doc_question: str = ""  # 고른 문서에 물을 질문 틀, {title} 하나 (기본 DEFAULT_DOC_QUESTION)
    # 이 낱말 중 하나가 든 후보만 이 섹션 재료로 (비우면 모두). 리콜 섹션에 멀티탭 발화 원리
    # 문장이 들어간 적이 있다(평가 f05, 2026-12-07) — 주제가 좁은 섹션에
    claim_terms: tuple[str, ...] = ()
    # 이 섹션 안에 따로(외부 표시를 달고) 보일 주기 수집 출처
    # — 예: 리콜 섹션의 공식 리콜 목록 (P-43).
    # 그 출처는 실시간 구획에서 빠진다. 문장이 되지 않고 LLM에 들어가지 않는 것은 그대로
    external: tuple[str, ...] = ()
    external_title: str = ""  # 섹션 안 외부 묶음 제목 (예: 공식 리콜 목록)
    internal_title: str = ""  # 그 아래 내부 문장 묶음 제목 (예: 내부 자료의 결함·리콜 언급)

    def servers(self, default: tuple[str, ...]) -> tuple[str, ...]:
        return self.satsat or default


@dataclass(frozen=True)
class Template:
    name: str
    title: str
    satsat: tuple[str, ...]
    slots: tuple[Slot, ...]
    sections: tuple[Section, ...]
    policy: Mapping[str, Policy]
    max_questions: int = MAX_QUESTIONS_LIMIT
    external_query: Literal["auto", "confirm", "off"] = "off"
    external_sources: tuple[str, ...] = ()
    # 질의형 외부 검색어 틀 (`{칸}`은 public 칸만 — sources/query.py가 채운다)
    news_query: str = ""
    # 내려받는 파일 이름 틀 (`{칸}`은 public 칸만, 빈 칸은 빠짐) — 'PREP-날짜-ID' 대신 (P-33)
    file_name: str = ""
    # 자료 제목 틀 (`{칸}`은 public 칸만, 빈 칸은 빠짐) — 개요 문장 대신 짧게 (P-37)
    heading: str = ""
    # 예상 질문 틀 (`{칸}` 채움). 있으면 sections 끝에 '예상 질문과 답' 섹션이 붙는다
    qa: tuple[str, ...] = ()
    # 화면에서 문장 속에 굵게 보일 낱말 (단계·특보 이름 등, prep.emphasis). 숫자·날짜는 규칙으로
    emphasis: tuple[str, ...] = ()
    description: str = ""
    source_path: Path | None = field(default=None, compare=False)

    def slot(self, key: str) -> Slot:
        for s in self.slots:
            if s.key == key:
                return s
        raise KeyError(key)

    def section(self, key: str) -> Section:
        for s in self.sections:
            if s.key == key:
                return s
        raise KeyError(key)

    @property
    def public_slot_keys(self) -> tuple[str, ...]:
        return tuple(s.key for s in self.slots if s.public)

    @property
    def homed_sources(self) -> frozenset[str]:
        """실시간 구획이 아니라 내부 섹션 안에 보이는 외부 출처들 (P-43)."""
        return frozenset(x for s in self.sections for x in s.external)

    @property
    def has_live(self) -> bool:
        return any(s.kind == "live" for s in self.sections)

    def render(self, query: str, values: Mapping[str, str]) -> str:
        """하위 질문 틀의 `{칸}`을 채운다. 빈 칸은 지우고 공백을 정리한다(계획 단계가 보강)."""
        out = query.format_map(_Blank({k: str(v).strip() for k, v in values.items() if v}))
        return re.sub(r"\s+", " ", out).strip()


class _Blank(dict):
    def __missing__(self, key: str) -> str:
        return ""


# ───────── 읽기·검사 ─────────


def load_template(path: Path) -> Template:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise TemplateError(f"{path.name}: YAML 형식 오류") from e
    if not isinstance(raw, dict):
        raise TemplateError(f"{path.name}: 최상위는 사전이어야 합니다.")
    t = _build(raw, path.name)
    if t.name != path.stem:
        raise TemplateError(f"{path.name}: name '{t.name}'이 파일 이름과 다릅니다.")
    return _validate(t, path.name, path)


def load_templates(directory: Path, *, include_examples: bool = False) -> dict[str, Template]:
    """폴더의 틀 전부. `_`로 시작하는 파일(예시)은 기본 제외."""
    out: dict[str, Template] = {}
    for p in sorted(directory.glob("*.yaml")):
        if p.name.startswith("_") and not include_examples:
            continue
        t = load_template(p)
        out[t.name] = t
    if not out:
        raise TemplateError(f"{directory}: 덱 틀이 없습니다.")
    return out


def missing_servers(t: Template, configured: Iterable[str]) -> list[str]:
    """틀이 부르는데 설정(PREP_SATSAT)에 없는 샅샅 서버 이름."""
    have = set(configured)
    need = list(t.satsat) + [n for s in t.sections for n in s.satsat]
    return sorted({n for n in need if n not in have})


def disallowed_sources(t: Template, allowlist: Iterable[str]) -> list[str]:
    """틀이 쓰려는데 허용 목록(PREP_EXTERNAL_SOURCES)에 없는 외부 출처 → 그 출처는 연결하지 않음."""
    allowed = set(allowlist)
    return [s for s in t.external_sources if s not in allowed]


def _choice(c: object) -> Choice:
    if isinstance(c, str):
        return Choice(c, c)
    if not isinstance(c, dict):
        raise TypeError("선택지는 글 또는 {label, value, terms}")
    label = str(c.get("label") or c.get("value") or "")
    value = str(c["value"] if c.get("value") is not None else label)
    terms = tuple(str(w) for w in c.get("terms") or [])
    return Choice(label, value, terms, str(c.get("key") or ""))


def _build(raw: dict, fname: str) -> Template:
    def need(d: dict, k: str, where: str) -> object:
        if k not in d or d[k] in (None, ""):
            raise TemplateError(f"{fname}: {where}에 '{k}'가 없습니다.")
        return d[k]

    try:
        slots = tuple(
            Slot(
                key=str(need(s, "key", "slots")),
                label=str(need(s, "label", "slots")),
                required=bool(s.get("required", False)),
                public=bool(s.get("public", False)),
                ask_if_split=bool(s.get("ask_if_split", False)),
                ask_if_missing=bool(s.get("ask_if_missing", False)),
                ask_when=str(s.get("ask_when") or ""),
                ask_if_found=str(s.get("ask_if_found") or ""),
                ask_when_terms=tuple(str(w) for w in s.get("ask_when_terms") or []),
                choices=tuple(_choice(c) for c in s.get("choices") or []),
                hint=str(s.get("hint", "")),
            )
            for s in raw.get("slots") or []
        )
        sections = tuple(
            Section(
                key=str(need(s, "key", "sections")),
                title=str(need(s, "title", "sections")),
                kind=s.get("kind", "internal"),
                queries=tuple(str(q) for q in s.get("queries") or []),
                satsat=tuple(str(x) for x in s.get("satsat") or []),
                note=str(s.get("note", "")),
                target_split=bool(s.get("target_split", True)),
                recent_days=int(s.get("recent_days") or 0),
                history=bool(s.get("history", False)),
                pick_docs=int(s.get("pick_docs") or 0),
                doc_question=str(s.get("doc_question") or ""),
                claim_terms=tuple(str(w) for w in s.get("claim_terms") or []),
                external=tuple(str(x) for x in s.get("external") or []),
                external_title=str(s.get("external_title") or ""),
                internal_title=str(s.get("internal_title") or ""),
            )
            for s in need(raw, "sections", "최상위")
        )
        return Template(
            name=str(need(raw, "name", "최상위")),
            title=str(need(raw, "title", "최상위")),
            satsat=tuple(str(x) for x in need(raw, "satsat", "최상위")),
            slots=slots,
            sections=sections,
            policy=dict(need(raw, "policy", "최상위")),
            max_questions=int(raw.get("max_questions", MAX_QUESTIONS_LIMIT)),
            # YAML 1.1은 따옴표 없는 off를 False로 읽는다 → off로 되돌림 (그 밖의 참·거짓은 오류)
            external_query="off"
            if raw.get("external_query") is False
            else raw.get("external_query", "off"),
            external_sources=tuple(str(x) for x in raw.get("external_sources") or []),
            news_query=str(raw.get("news_query", "")).strip(),
            file_name=str(raw.get("file_name", "")).strip(),
            heading=str(raw.get("heading", "")).strip(),
            qa=tuple(str(q) for q in raw.get("qa") or []),
            emphasis=tuple(str(w).strip() for w in raw.get("emphasis") or [] if str(w).strip()),
            description=str(raw.get("description", "")),
        )
    except (AttributeError, TypeError, ValueError) as e:
        if isinstance(e, TemplateError):
            raise
        raise TemplateError(f"{fname}: 항목 형식이 올바르지 않습니다.") from e


def _validate(t: Template, fname: str, path: Path | None) -> Template:
    def bad(msg: str) -> TemplateError:
        return TemplateError(f"{fname}: {msg}")

    if not _NAME_RE.match(t.name):
        raise bad("name은 영문 소문자·숫자·'-'입니다.")
    if not t.satsat:
        raise bad("satsat(부를 샅샅 서버)이 비어 있습니다.")
    for n in (*t.satsat, *(n for s in t.sections for n in s.satsat)):
        if not _KEY_RE.match(n):
            raise bad(f"샅샅 서버 이름 '{n}'이 올바르지 않습니다.")
    for s in t.sections:
        if s.satsat and not set(s.satsat) <= set(t.satsat):
            raise bad(f"섹션 '{s.key}'의 satsat은 틀의 satsat 안에서만 고릅니다.")

    keys = [s.key for s in t.slots]
    if len(set(keys)) != len(keys):
        raise bad("칸(slot) key가 겹칩니다.")
    for k in keys:
        if not _KEY_RE.match(k):
            raise bad(f"칸 key '{k}'가 올바르지 않습니다.")
    for sl in t.slots:
        if sl.ask_if_missing and sl.required:
            raise bad(f"칸 '{sl.key}'는 required라 ask_if_missing이 필요 없습니다.")
        if sl.ask_when and (
            not sl.ask_if_missing or sl.ask_when == sl.key or sl.ask_when not in keys
        ):
            raise bad(f"칸 '{sl.key}'의 ask_when은 ask_if_missing 칸에, 다른 칸 key로 씁니다.")
        if sl.ask_when_terms and not sl.ask_when:
            raise bad(f"칸 '{sl.key}'의 ask_when_terms는 ask_when과 함께 씁니다.")
        if sl.choices:
            ckeys = [c.key for c in sl.choices]
            if not 2 <= len(ckeys) <= MAX_CHOICES or len(set(ckeys)) != len(ckeys):
                raise bad(f"칸 '{sl.key}'의 선택지는 겹치지 않게 2~{MAX_CHOICES}개입니다.")
            if not any(c.value.strip() for c in sl.choices):
                raise bad(f"칸 '{sl.key}' 선택지 중 하나는 칸 값(value)이 있어야 합니다.")
            if any(UNKNOWN_CHOICE in (c.key, c.label) or not c.key.strip() for c in sl.choices):
                raise bad(
                    f"칸 '{sl.key}' 선택지에 빈 값·'{UNKNOWN_CHOICE}'는 두지 않습니다(코드가 붙임)."
                )

    skeys = [s.key for s in t.sections]
    if len(set(skeys)) != len(skeys):
        raise bad("섹션 key가 겹칩니다.")
    for s in t.sections:
        if not _KEY_RE.match(s.key):
            raise bad(f"섹션 key '{s.key}'가 올바르지 않습니다.")
        if s.key in RESERVED_SECTIONS:
            raise bad(f"섹션 '{s.key}'는 공통 섹션 이름이라 쓸 수 없습니다.")
        if s.kind not in SECTION_KINDS:
            raise bad(f"섹션 '{s.key}'의 kind는 internal·live입니다.")
        if s.kind == "internal" and not s.queries:
            raise bad(f"섹션 '{s.key}'에 하위 질문(queries)이 없습니다.")
        if s.kind == "live" and s.queries:
            raise bad(f"실시간 섹션 '{s.key}'에는 queries를 두지 않습니다(외부 질의어는 query.py).")
        if len(s.queries) > MAX_QUERIES_PER_SECTION:
            raise bad(f"섹션 '{s.key}'의 하위 질문은 {MAX_QUERIES_PER_SECTION}개까지입니다.")
        if not 0 <= s.recent_days <= MAX_RECENT_DAYS or (s.recent_days and s.kind == "live"):
            raise bad(f"섹션 '{s.key}'의 recent_days는 내부 섹션에만 0~{MAX_RECENT_DAYS}일입니다.")
        if not 0 <= s.pick_docs <= MAX_PICK_DOCS or (s.pick_docs and s.kind == "live"):
            raise bad(f"섹션 '{s.key}'의 pick_docs는 내부 섹션에만 0~{MAX_PICK_DOCS}개입니다.")
        if s.doc_question and (not s.pick_docs or _doc_q_names(s.doc_question, fname) != ["title"]):
            raise bad(f"섹션 '{s.key}'의 doc_question은 pick_docs와 함께, 자리는 {{title}} 하나만.")
        if s.history and (s.kind == "live" or s.recent_days):
            raise bad(f"섹션 '{s.key}'의 history는 recent_days 없는 내부 섹션에만 둡니다.")
        for q in s.queries:
            for name in _placeholders(q, fname):
                if name not in keys:
                    raise bad(f"섹션 '{s.key}' 질문의 '{{{name}}}'은 정의된 칸이 아닙니다.")

    internal = {s.key for s in t.sections if s.kind == "internal"}
    for sl in t.slots:
        if sl.ask_if_found and (not sl.ask_if_missing or sl.ask_if_found not in internal):
            raise bad(
                f"칸 '{sl.key}'의 ask_if_found는 ask_if_missing 칸에, 내부 섹션 key로 씁니다."
            )

    if set(t.policy) != set(TIERS):
        raise bad("policy에는 R1~R5가 모두 있어야 합니다.")
    for tier, v in t.policy.items():
        if v not in POLICY_VALUES:
            raise bad(f"policy {tier} 값 '{v}'는 {'·'.join(POLICY_VALUES)} 중 하나입니다.")
    if t.policy["R1"] == "exclude":
        raise bad("R1(내부 원문)은 뺄 수 없습니다.")
    if not 0 <= t.max_questions <= MAX_QUESTIONS_LIMIT:
        raise bad(f"max_questions는 0~{MAX_QUESTIONS_LIMIT}입니다.")

    if t.external_query not in EXTERNAL_QUERY:
        raise bad("external_query는 auto·confirm·off입니다.")
    for name in t.external_sources:
        if name not in CATALOG:
            raise bad(f"알 수 없는 외부 출처 '{name}'")
    if len(set(t.external_sources)) != len(t.external_sources):
        raise bad("external_sources가 겹칩니다.")
    homed: list[str] = []
    for s in t.sections:
        for x in s.external:
            if s.kind != "internal" or x not in t.external_sources or CATALOG[x].mode != "collect":
                raise bad(f"섹션 '{s.key}'의 external은 내부 섹션에, external_sources에 있는 "
                          "주기 수집 출처만 씁니다.")  # fmt: skip
            if x in homed:
                raise bad(f"외부 출처 '{x}'를 두 섹션에 두었습니다.")
            homed.append(x)
    usable = [n for n in t.external_sources if t.policy[CATALOG[n].tier] != "exclude"]
    if t.external_sources and not usable:
        raise bad("외부 출처를 두었지만 그 등급을 모두 빼서 쓸 수 없습니다.")
    query_sources = [n for n in usable if CATALOG[n].mode == "query"]
    if t.external_query != "off" and not query_sources:
        raise bad("external_query를 켜려면 등급을 빼지 않은 질의형 출처가 있어야 합니다.")
    if t.external_query == "off" and any(CATALOG[n].mode == "query" for n in t.external_sources):
        raise bad("external_query가 off인데 질의형 출처가 있습니다.")
    live = [s for s in t.sections if s.kind == "live"]
    if len(live) > 1:
        raise bad("실시간(외부) 섹션은 하나만 둡니다.")
    in_live = [n for n in usable if n not in homed]  # 내부 섹션 안에 보이는 것(P-43)은 빼고
    if live and not in_live:
        raise bad("실시간 섹션이 있는데 쓸 수 있는 외부 출처가 없습니다.")
    if in_live and not live:
        raise bad("외부 출처를 쓰려면 실시간(kind: live) 섹션이 있어야 합니다(내부와 섞지 않음).")
    if t.external_query != "off" and not t.public_slot_keys:
        raise bad("질의형 외부 검색을 켜려면 public 칸이 하나 이상 있어야 합니다.")
    if t.external_query != "off" and not t.news_query:
        raise bad("질의형 외부 검색을 켜려면 news_query(검색어 틀)가 있어야 합니다.")
    if t.news_query:
        names = _placeholders(t.news_query, fname)
        if not names:
            raise bad("news_query에는 칸 자리({칸})가 하나 이상 있어야 합니다.")
        for n in names:
            if n not in t.public_slot_keys:  # 사람·주소 칸이 검색어로 나가지 않게
                raise bad(f"news_query의 '{{{n}}}'는 public 칸이 아닙니다.")
    for key, pattern in (("file_name", t.file_name), ("heading", t.heading)):
        for n in _placeholders(pattern, fname) if pattern else []:
            if n not in t.public_slot_keys:  # 파일 이름·제목은 받는 사람 모두에게 보인다
                raise bad(f"{key}의 '{{{n}}}'는 public 칸이 아닙니다.")
    if len(t.qa) > MAX_QUERIES_PER_SECTION:
        raise bad(f"qa(예상 질문)는 {MAX_QUERIES_PER_SECTION}개까지입니다.")
    for q in t.qa:
        for name in _placeholders(q, fname):
            if name not in keys:
                raise bad(f"qa 질문의 '{{{name}}}'은 정의된 칸이 아닙니다.")

    sections = t.sections
    if t.qa:  # 공통 섹션 — 실시간 구획 뒤(PRD 5절 순서), 여러 질문을 모으므로 대상 갈림은 묻지 않음
        qa = Section(QA_KEY, QA_TITLE, "internal", t.qa, note=QA_NOTE, target_split=False)
        sections = (*sections, qa)
    return Template(**{**t.__dict__, "sections": sections, "source_path": path})


def _doc_q_names(q: str, fname: str) -> list[str]:
    return _placeholders(q, fname)


def _placeholders(q: str, fname: str) -> list[str]:
    try:
        names = [f for _, f, _, _ in string.Formatter().parse(q) if f is not None]
    except ValueError as e:
        raise TemplateError(f"{fname}: 질문 '{q}'의 중괄호가 짝이 맞지 않습니다.") from e
    for n in names:
        if not n or not _KEY_RE.match(n):
            raise TemplateError(f"{fname}: 질문 '{q}'의 자리 '{{{n}}}'가 올바르지 않습니다.")
    return names
