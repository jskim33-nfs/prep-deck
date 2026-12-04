"""compose: 섹션별로 샅샅이 검증한 문장을 고르고 다듬기만 한다 (ARCHITECTURE 4절).

- 모델에게는 섹션 제목·설명, 이번 사건의 칸 값(intake가 개요에서 검사해 뽑은 것), 후보 문장(C1 …)만
  준다. 개요 원문은 주지 않는다 — 개요의 낱말이 근거 없는 문장으로 새어 들어오지 않게.
  칸 값은 "다른 대상(다른 제품·다른 재난)의 후보를 고르지 않게" 하는 주제 표시로만 쓴다.
- 모델은 문장마다 어느 후보에서 왔는지(`from`)를 반드시 적는다. 없는 후보 번호·빈 문장은 버린다.
- 근거 번호는 고른 후보의 근거를 합친 것. 모델이 근거를 지어낼 수 없다.
- 후보 하나를 고치지 않고 그대로 쓴 원문 인용만 quote로 남긴다(다듬으면 summary).
- 모델이 실패하면 후보를 그대로(최대 MAX_SENTENCES) 쓴다. 후보가 없으면 "자료에서 확인되지 않음".
- 핵심 요약은 검증을 통과한 문장 중에서 번호로 고르기만 한다(다시 쓰지 않음).
"""

from __future__ import annotations

import logging
import re

from prep.agent.deck import Claim, Deck, DeckSection, Sentence
from prep.models import JsonModel, ModelError
from prep.templates import Template

log = logging.getLogger(__name__)

MAX_SENTENCES = 6
MAX_SUMMARY = 5
MAX_CLAIMS_TO_MODEL = 24
MAX_SENTENCE_CHARS = 300

_SCHEMA = {
    "type": "object",
    "properties": {
        "sentences": {
            "type": "array",
            "maxItems": MAX_SENTENCES,
            "items": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "from": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["text", "from"],
            },
        }
    },
    "required": ["sentences"],
}

_SYSTEM = "\n".join(
    [
        "회의 자료의 한 섹션을 쓴다.",
        "재료는 내부 자료 검색 엔진이 근거와 함께 돌려준 후보 문장뿐이다.",
        "규칙:",
        f"- 섹션 주제에 맞는 후보만 골라 최대 {MAX_SENTENCES}문장. 맞는 후보가 없으면 빈 목록.",
        "- 후보에 없는 사실·숫자·이름·날짜를 더하지 않는다. 일반 지식으로 채우지 않는다.",
        "- 숫자·단위·고유명사·날짜는 후보 글자 그대로.",
        "- 문장을 짧게 다듬거나 겹치는 후보를 합치는 것만 허용.",
        "- 후보가 이번 사건과 명백히 다른 제품·재난 종류만 다룰 때만 뺀다.",
        "  같은 제품·재난 종류의 통계·과거 사례·절차·보도자료는 고른다.",
        "- 원인을 단정하거나 책임을 판단하는 문장을 만들지 않는다(가설·확인할 점은 가능).",
        "- 각 문장의 from에 재료로 쓴 후보 번호(C1 등)를 모두 적는다.",
    ]
)


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s)


def _user(t: Template, sec: DeckSection, slots: dict[str, str]) -> str:
    s = t.section(sec.key)
    lines = [f"섹션: {s.title}"]
    if s.note:
        lines.append(f"섹션 설명: {s.note}")
    topic = ", ".join(f"{t.slot(k).label}={v}" for k, v in slots.items() if v)
    lines.append(f"이번 사건: {topic or '정보 없음'}")
    lines.append("후보 문장:")
    for c in usable(sec)[:MAX_CLAIMS_TO_MODEL]:
        lines.append(f"{c.id}: {c.text}")
    return "\n".join(lines)


def usable(sec: DeckSection) -> list[Claim]:
    """질문 답(기본값 포함)으로 뺀 후보를 뺀 나머지."""
    return [c for c in sec.claims if c.id not in sec.excluded]


def _merge_evidence(claims: list[Claim]) -> list[str]:
    out: list[str] = []
    for c in claims:
        out += [e for e in c.evidence_ids if e not in out]
    return out


def _sentence(sec: DeckSection, text: str, claims: list[Claim]) -> Sentence:
    verbatim = len(claims) == 1 and _norm(text) == _norm(claims[0].text)
    kind = "quote" if verbatim and claims[0].kind == "quote" else "summary"
    sid = f"{sec.key}-{len(sec.sentences) + 1}"
    return Sentence(sid, sec.key, text, _merge_evidence(claims), kind, [c.id for c in claims])


def compose_section(
    t: Template, sec: DeckSection, model: JsonModel | None, slots: dict[str, str] | None = None
) -> bool:
    """섹션 문장을 채운다. 모델 결과를 썼으면 True."""
    sec.sentences = []
    claims_ok = usable(sec)
    if sec.kind != "internal" or not claims_ok:
        if sec.kind == "internal" and sec.status == "ok":
            sec.status = "no_data"
        return False
    by_id = {c.id: c for c in claims_ok}
    picked: list[tuple[str, list[Claim]]] = []
    used_model = False
    if model is not None:
        try:
            out = model.generate_json(_SYSTEM, _user(t, sec, slots or {}), _SCHEMA)
            used_model = True
            items = out.get("sentences")
            for it in items if isinstance(items, list) else []:
                if not isinstance(it, dict) or not isinstance(it.get("text"), str):
                    continue
                text = " ".join(it["text"].split())[:MAX_SENTENCE_CHARS]
                refs = it.get("from") if isinstance(it.get("from"), list) else []
                claims = list(
                    {r: by_id[r] for r in refs if isinstance(r, str) and r in by_id}.values()
                )
                if text and claims:
                    picked.append((text, claims))
        except ModelError:
            log.info("compose %s 모델 실패 → 샅샅 문장 그대로", sec.key)
    if not used_model:
        picked = [(c.text, [c]) for c in claims_ok[:MAX_SENTENCES]]
    for text, claims in picked[:MAX_SENTENCES]:
        sec.sentences.append(_sentence(sec, text, claims))
    if sec.status in ("ok", "no_data"):
        sec.status = "ok" if sec.sentences else "no_data"
    log.info("compose %s 후보 %d → 문장 %d", sec.key, len(sec.claims), len(sec.sentences))
    return used_model


_SUMMARY_SCHEMA = {
    "type": "object",
    "properties": {"ids": {"type": "array", "items": {"type": "string"}, "maxItems": MAX_SUMMARY}},
    "required": ["ids"],
}


def pick_summary(t: Template, deck: Deck, model: JsonModel | None) -> list[str]:
    """핵심 요약: 검증된 문장 번호만 고른다. 모델이 실패하면 섹션마다 첫 문장."""
    pool = list(
        {x.text: x for x in reversed([x for x in deck.all_sentences if x.verified])}.values()
    )[::-1]  # 섹션마다 같은 글이면 처음 것 하나만
    ids = {x.id for x in pool}
    if not pool:
        return []
    if model is not None:
        lines = [f"회의 종류: {t.title}", "회의 직전에 꼭 알아야 할 문장을 중요도 순으로 고른다."]
        for x in pool:
            lines.append(f"{x.id}: {x.text}")
        try:
            out = model.generate_json(
                f"회의 자료의 핵심 요약을 만든다. 아래 문장 번호 중 최대 {MAX_SUMMARY}개를 고른다. "
                "문장을 새로 쓰지 않고 번호만 돌려준다.",
                "\n".join(lines),
                _SUMMARY_SCHEMA,
            )
            got = out.get("ids")
            chosen = [i for i in (got if isinstance(got, list) else []) if i in ids]
            chosen = list(dict.fromkeys(chosen))[:MAX_SUMMARY]
            if chosen:
                return chosen
        except ModelError:
            log.info("summary 모델 실패 → 섹션 첫 문장")
    firsts: list[str] = []
    for s in deck.sections:
        first = next((x.id for x in s.sentences if x.verified and x.id in ids), None)
        if first:
            firsts.append(first)
    return firsts[:MAX_SUMMARY]
