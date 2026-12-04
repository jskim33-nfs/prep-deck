"""plan: 섹션별 하위 질문 (ARCHITECTURE 4절).

1. 틀의 기본 질문에 칸 값을 채운다. 칸이 비어 너무 막연해진 질문은 뺀다.
2. 로컬 LLM이 개요에 맞춰 섹션마다 질문을 보강한다(섹션당 합쳐서 3개까지).
3. LLM이 실패해도 틀 질문만으로 계속한다(덱은 기본값으로 끝까지, PRD 원칙).
   칸이 비어 틀 질문이 모두 빠지고 보강도 없는 섹션은 억지 질문을 만들지 않고
   막힌 칸(`blocked_by`)만 남긴다 → 점검 단계가 '정보 부족' 질문을,
   작성 단계가 "자료에서 확인되지 않음"을 쓴다.

하위 질문은 샅샅(내부)에만 간다. 샅샅 감사 로그에 남으므로 모델 질문도 개인정보 거름을 거친다.
외부 질의어는 여기서 만들지 않는다(sources/query.py 한 곳).
실시간(live) 섹션은 하위 질문이 없다.
"""

from __future__ import annotations

import logging
import re
import string
from dataclasses import asdict, dataclass, field
from typing import Literal

from prep.agent.intake import scrub_public
from prep.models import JsonModel, ModelError
from prep.templates import MAX_QUERIES_PER_SECTION, Template

log = logging.getLogger(__name__)

MIN_QUERY_CHARS = 4
MAX_QUERY_CHARS = 120
MAX_OVERVIEW_CHARS = 1000


@dataclass(frozen=True)
class SubQuery:
    text: str
    origin: Literal["template", "model"]


@dataclass
class SectionPlan:
    key: str
    title: str
    kind: str  # internal | live
    servers: tuple[str, ...]  # 부를 샅샅 서버 (live는 빈 값)
    queries: list[SubQuery] = field(default_factory=list)
    blocked_by: list[str] = field(default_factory=list)  # 비어서 틀 질문을 막은 칸


@dataclass
class Plan:
    sections: list[SectionPlan]
    model_ok: bool = True

    def section(self, key: str) -> SectionPlan:
        return next(s for s in self.sections if s.key == key)

    @property
    def query_count(self) -> int:
        return sum(len(s.queries) for s in self.sections)


def _placeholders(q: str) -> list[str]:
    return [f for _, f, _, _ in string.Formatter().parse(q) if f]


def _key(q: str) -> str:
    return re.sub(r"\s+", "", q)


def _dedupe_words(text: str) -> str:
    """같은 낱말 반복 지우기 ("김치냉장고 김치냉장고 주변" → "김치냉장고 주변")."""
    out: list[str] = []
    seen: set[str] = set()
    for w in text.split():
        k = re.sub(r"[\'\"‘’“”]", "", w)
        if k in seen:
            continue
        seen.add(k)
        out.append(w)
    return " ".join(out)


def _empty_slots(t: Template, slots: dict[str, str], section_key: str) -> list[str]:
    names: list[str] = []
    for q in t.section(section_key).queries:
        names += [n for n in _placeholders(q) if not slots.get(n) and n not in names]
    return names


def render_template_queries(t: Template, slots: dict[str, str], section_key: str) -> list[str]:
    """틀 질문 채우기. 자리의 절반 넘게 비었거나 결과가 너무 짧으면 뺀다."""
    out: list[str] = []
    for q in t.section(section_key).queries:
        names = _placeholders(q)
        empty = [n for n in names if not slots.get(n)]
        if names and len(empty) * 2 > len(names):
            continue
        text = _dedupe_words(t.render(q, slots))
        if len(_key(text)) < MIN_QUERY_CHARS or _key(text) in {_key(x) for x in out}:
            continue
        out.append(text)
    return out


def _schema(keys: list[str]) -> dict:
    arr = {"type": "array", "items": {"type": "string"}, "maxItems": MAX_QUERIES_PER_SECTION}
    return {"type": "object", "properties": {k: arr for k in keys}, "required": keys}


def _prompt(t: Template) -> str:
    return "\n".join(
        [
            f"회의 종류: {t.title}.",
            "회의 자료의 섹션마다 내부 자료 검색 엔진에 물을 질문을 보강한다.",
            "규칙:",
            "- 섹션마다 이미 있는 질문과 겹치지 않는 질문만, 섹션당 0~2개.",
            "- 개요의 낱말(장소·제품·재난 종류·지역)을 써서 짧고 구체적으로. 한 질문에 한 가지만.",
            "- 개요에 없는 사실(원인·수치·이름)을 질문에 넣지 않는다. 원인을 단정하는 질문 금지.",
            "- 필요 없으면 빈 목록.",
        ]
    )


def _user(t: Template, overview: str, slots: dict[str, str], current: dict[str, list[str]]) -> str:
    lines = [f"사건 개요: {overview}", "뽑은 정보: " + ", ".join(
        f"{t.slot(k).label}={v}" for k, v in slots.items() if v) or "없음", "섹션:"]  # fmt: skip
    for s in t.sections:
        if s.kind != "internal":
            continue
        lines.append(f"- {s.key} ({s.title})" + (f": {s.note}" if s.note else ""))
        for q in current[s.key]:
            lines.append(f"    이미 있음: {q}")
    return "\n".join(lines)


def make_plan(t: Template, overview: str, slots: dict[str, str], model: JsonModel | None) -> Plan:
    overview = overview.strip()[:MAX_OVERVIEW_CHARS]
    internal = [s for s in t.sections if s.kind == "internal"]
    current = {s.key: render_template_queries(t, slots, s.key) for s in internal}

    extra: dict = {}
    model_ok = model is not None
    if model is not None and internal:
        try:
            extra = model.generate_json(
                _prompt(t), _user(t, overview, slots, current), _schema([s.key for s in internal])
            )
        except ModelError:
            model_ok = False
            log.info("plan 모델 실패 → 틀 질문만")

    sections: list[SectionPlan] = []
    for s in t.sections:
        if s.kind == "live":
            sections.append(SectionPlan(s.key, s.title, "live", ()))
            continue
        qs = [SubQuery(q, "template") for q in current[s.key]]
        seen = {_key(q.text) for q in qs}
        proposed = extra.get(s.key, [])
        for q in proposed if isinstance(proposed, list) else []:
            if len(qs) >= MAX_QUERIES_PER_SECTION:
                break
            if not isinstance(q, str):
                continue
            q = scrub_public(" ".join(q.split()))  # 모델이 개요의 번지·전화를 옮겨도 지움
            k = _key(q)
            if not MIN_QUERY_CHARS <= len(k) <= MAX_QUERY_CHARS or k in seen:
                continue
            seen.add(k)
            qs.append(SubQuery(q, "model"))
        blocked = [] if qs else _empty_slots(t, slots, s.key)
        sections.append(SectionPlan(s.key, s.title, "internal", s.servers(t.satsat), qs, blocked))
    plan = Plan(sections, model_ok)
    log.info("plan 섹션 %d, 하위 질문 %d", len(sections), plan.query_count)
    return plan


def plan_to_dict(p: Plan) -> dict:
    return asdict(p)


def plan_from_dict(raw: dict) -> Plan:
    return Plan(
        [
            SectionPlan(
                s["key"],
                s["title"],
                s["kind"],
                tuple(s["servers"]),
                [SubQuery(q["text"], q["origin"]) for q in s["queries"]],
                list(s["blocked_by"]),
            )  # fmt: skip
            for s in raw["sections"]
        ],
        raw["model_ok"],
    )
