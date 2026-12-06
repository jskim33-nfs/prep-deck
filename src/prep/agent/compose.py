"""compose: 섹션별로 샅샅이 검증한 문장을 고르고 다듬기만 한다 (ARCHITECTURE 4절).

- 모델에게는 섹션 제목·설명, 이번 사건의 칸 값(intake가 개요에서 검사해 뽑은 것), 후보 문장(C1 …)만
  준다. 개요 원문은 주지 않는다 — 개요의 낱말이 근거 없는 문장으로 새어 들어오지 않게.
  칸 값은 "다른 대상(다른 제품·다른 재난)의 후보를 고르지 않게" 하는 주제 표시로만 쓴다.
- 모델은 문장마다 어느 후보에서 왔는지(`from`)를 반드시 적는다. 없는 후보 번호·빈 문장은 버린다.
- 근거 번호는 고른 후보의 근거를 합친 것. 모델이 근거를 지어낼 수 없다.
- 후보 하나를 고치지 않고 그대로 쓴 원문 인용만 quote로 남긴다(다듬으면 summary).
- 모델이 실패하면 후보를 그대로(최대 MAX_SENTENCES) 쓴다. 후보가 없으면 "자료에서 확인되지 않음".
- 핵심 요약은 검증을 통과한 문장 중에서 번호로 고르기만 한다(다시 쓰지 않음).
- 지난 사건 섹션(틀 history)은 후보를 근거 문서별로 묶어 보여 주고, 한 문서에서 최대
  MAX_PER_DOC문장·최종보 문서는 하나 이상 들어가게 코드가 맞춘다(P-30). 한 보도자료에서 4문장을
  고르고 최종보는 빠진 적이 있다(n03, 2026-12-06). 문서 이름은 로컬 모델에만 들어간다.
"""

from __future__ import annotations

import logging
import re

from prep.agent.deck import Claim, Deck, DeckSection, Evidence, Sentence
from prep.agent.research import report_rank
from prep.models import JsonModel, ModelError
from prep.templates import MAX_QUERIES_PER_SECTION, QA_KEY, Template

log = logging.getLogger(__name__)

MAX_SENTENCES = 6
MAX_SUMMARY = 5
MAX_HISTORY_IN_SUMMARY = 1  # 이번 사건 자료가 없을 때 요약에 넣는 지난 사건 문장 수
MAX_CLAIMS_TO_MODEL = 24
MAX_PER_DOC = 2  # 지난 사건 섹션: 한 근거 문서에서 고르는 문장 수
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


# 모델이 문장 글에 후보 번호를 흘린 것 ('… 시행했습니다. (from: C14', '[C3, C4]') — 새솔도 예시
_REF_TAG = re.compile(r"\s*[(\[]\s*(?:from\s*:?\s*)?C\d+(?:\s*[,·]\s*C\d+)*\s*[)\]]?"
                      r"|\s*\(?\s*from\s*:.*$", re.I)  # fmt: skip


def clean_text(text: str) -> str:
    return " ".join(_REF_TAG.sub("", text).split())


_HISTORY_RULES = "\n".join(
    [
        "지난 사건 섹션 규칙:",
        "- 후보는 근거 문서별로 묶여 있다. 문서(사건)마다 고르게 고르고,",
        f"  한 문서에서 최대 {MAX_PER_DOC}문장(주요 피해 1·대응 1).",
        "- 사건 이름·기간을 문장 앞에 붙이지 않는다(후보에 없는 날짜가 섞인다).",
        "- 같은 사건의 보고가 여럿이면 가장 늦은 보고(최종보) 문장을 먼저 고른다.",
    ]
)


def _user(
    t: Template, sec: DeckSection, slots: dict[str, str], evidence: dict[str, Evidence] | None
) -> str:
    s = t.section(sec.key)
    lines = [f"섹션: {s.title}"]
    if s.note:
        lines.append(f"섹션 설명: {s.note}")
    topic = ", ".join(f"{t.slot(k).label}={v}" for k, v in slots.items() if v)
    lines.append(f"이번 사건: {topic or '정보 없음'}")
    lines.append("후보 문장:")
    claims = on_topic(t, sec)[:MAX_CLAIMS_TO_MODEL]
    if s.history and evidence:
        groups: dict[str, list[Claim]] = {}
        for c in claims:
            groups.setdefault(primary_doc(c, evidence), []).append(c)
        for title, cs in groups.items():
            lines.append(f"[문서: {title or '알 수 없음'}]")
            lines += [f"{c.id}: {c.text}" for c in cs]
    else:
        lines += [f"{c.id}: {c.text}" for c in claims]
    return "\n".join(lines)


def primary_doc(c: Claim, evidence: dict[str, Evidence]) -> str:
    """후보의 대표 근거 문서 제목 — 보고 문서가 있으면 가장 늦은 보고, 없으면 첫 근거."""
    titles = [evidence[e].title for e in c.evidence_ids if e in evidence]
    if not titles:
        return ""
    return max(titles, key=lambda x: (report_rank(x), -titles.index(x)))


def _balance_history(
    picked: list[tuple[str, list[Claim]]], claims_ok: list[Claim], evidence: dict[str, Evidence]
) -> list[tuple[str, list[Claim]]]:
    """지난 사건 섹션: 한 문서에서 MAX_PER_DOC문장까지, 최종보 문서가 하나도 안 들어갔으면
    그 문서 첫 후보를 그대로 넣는다(자리가 있을 때)."""
    out: list[tuple[str, list[Claim]]] = []
    count: dict[str, int] = {}
    for text, cs in picked:
        doc = primary_doc(cs[0], evidence)
        if count.get(doc, 0) >= MAX_PER_DOC:
            continue
        count[doc] = count.get(doc, 0) + 1
        out.append((text, cs))
    for c in claims_ok:
        doc = primary_doc(c, evidence)
        if len(out) >= MAX_SENTENCES:
            break
        if report_rank(doc) == 1000 and doc not in count:
            count[doc] = 1
            out.append((c.text, [c]))
    return out


def _docs_of(claims: list[Claim], evidence: dict[str, Evidence]) -> set[str]:
    return {evidence[e].doc_id for c in claims for e in c.evidence_ids if e in evidence}


def _cover_picked_docs(
    sec: DeckSection,
    picked: list[tuple[str, list[Claim]]],
    claims_ok: list[Claim],
    evidence: dict[str, Evidence],
) -> list[tuple[str, list[Claim]]]:
    """검색 상위에서 골라 다시 물은 문서(P-28)가 후보는 있는데 문장에 하나도 안 들어갔으면, 그
    문서 첫 후보를 그대로 넣는다(근거·글자 그대로라 새 사실 없음). 자리가 없으면 같은 문서에서
    두 문장 이상 나온 것 중 마지막 문장을 비운다. 평가(2026-12-07): f04 전기차 SOP(FA-708)·f05
    벽면 콘센트 사례가 검색 1~3위로 골라져 후보 3~4개가 있었는데 모델이 하나도 고르지 않았다."""
    out = list(picked)
    for doc in sec.picked_docs:
        if doc in _docs_of([c for _, cs in out for c in cs], evidence):
            continue
        first = next((c for c in claims_ok if doc in _docs_of([c], evidence)), None)
        if first is None:
            continue
        if len(out) >= MAX_SENTENCES:
            seen: dict[str, int] = {}
            for _, cs in out:
                for d in _docs_of(cs, evidence):
                    seen[d] = seen.get(d, 0) + 1
            # 그 문장의 문서가 모두 다른 문장에도 있으면 비워도 어떤 문서도 빠지지 않는다
            drop = next((i for i in range(len(out) - 1, -1, -1)
                         if all(seen.get(d, 0) > 1 for d in _docs_of(out[i][1], evidence))),
                        None)  # fmt: skip
            if drop is None:
                continue
            del out[drop]
        out.append((first.text, [first]))
    return out


def on_topic(t: Template, sec: DeckSection) -> list[Claim]:
    """쓸 수 있는 후보 중 틀 섹션 claim_terms 낱말이 든 것만 (비우면 모두)."""
    claims = usable(sec)
    terms = t.section(sec.key).claim_terms if sec.key != QA_KEY else ()
    return [c for c in claims if any(w in c.text for w in terms)] if terms else claims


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
    t: Template, sec: DeckSection, model: JsonModel | None, slots: dict[str, str] | None = None,
    evidence: dict[str, Evidence] | None = None,
) -> bool:  # fmt: skip
    """섹션 문장을 채운다. 모델 결과를 썼으면 True."""
    sec.sentences = []
    claims_ok = on_topic(t, sec)
    if sec.kind != "internal" or not claims_ok:
        if sec.kind == "internal" and sec.status == "ok":
            sec.status = "no_data"
        return False
    if sec.key == QA_KEY:
        return _compose_qa(sec, claims_ok, model, slots or {}, t)
    by_id = {c.id: c for c in claims_ok}
    history = t.section(sec.key).history and evidence is not None
    picked: list[tuple[str, list[Claim]]] = []
    used_model = False
    if model is not None:
        try:
            system = _SYSTEM + ("\n" + _HISTORY_RULES if history else "")
            out = model.generate_json(system, _user(t, sec, slots or {}, evidence), _SCHEMA)
            used_model = True
            items = out.get("sentences")
            for it in items if isinstance(items, list) else []:
                if not isinstance(it, dict) or not isinstance(it.get("text"), str):
                    continue
                text = clean_text(it["text"])[:MAX_SENTENCE_CHARS]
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
    if history:
        picked = _balance_history(picked, claims_ok, evidence or {})
    picked = _cover_picked_docs(sec, picked[:MAX_SENTENCES], claims_ok, evidence or {})
    for text, claims in picked[:MAX_SENTENCES]:
        sec.sentences.append(_sentence(sec, text, claims))
    if sec.status in ("ok", "no_data"):
        sec.status = "ok" if sec.sentences else "no_data"
    log.info("compose %s 후보 %d → 문장 %d", sec.key, len(sec.claims), len(sec.sentences))
    return used_model


# ───────── 예상 질문과 답 ─────────

MAX_QA_SENTENCES = 2  # 질문마다

_QA_SCHEMA = {
    "type": "object",
    "properties": {
        "answers": {
            "type": "array",
            "maxItems": MAX_QUERIES_PER_SECTION * MAX_QA_SENTENCES,
            "items": {
                "type": "object",
                "properties": {
                    "q": {"type": "integer"},
                    "text": {"type": "string"},
                    "from": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["q", "text", "from"],
            },
        }
    },
    "required": ["answers"],
}

_QA_SYSTEM = "\n".join(
    [
        "회의 자료의 '예상 질문과 답'을 쓴다.",
        f"질문마다 그 질문 아래 후보 문장만 재료로 답을 {MAX_QA_SENTENCES}문장 이내로 쓴다.",
        "규칙:",
        "- 후보에 없는 사실·숫자·이름·날짜를 더하지 않는다. 일반 지식으로 채우지 않는다.",
        "- 숫자·단위·고유명사·날짜는 후보 글자 그대로. 짧게 다듬거나 합치는 것만 허용.",
        "- 후보가 질문에 답하지 못하면 그 질문은 쓰지 않는다(빈 답이 정답).",
        "- 원인을 단정하거나 책임을 판단하는 문장을 만들지 않는다.",
        "- q에 질문 번호(1부터), from에 재료로 쓴 후보 번호(C1 등)를 모두 적는다.",
    ]
)


def qa_groups(sec: DeckSection, claims: list[Claim]) -> list[tuple[str, list[Claim]]]:
    """예상 질문마다 그 질문으로 받은 후보 (같은 문장이 두 질문에서 나오면 앞 질문 것)."""
    return [(q, [c for c in claims if _norm(c.query) == _norm(q)]) for q in sec.queries]


def _compose_qa(
    sec: DeckSection, claims: list[Claim], model: JsonModel | None, slots: dict[str, str],
    t: Template,
) -> bool:  # fmt: skip
    groups = qa_groups(sec, claims)
    picked: list[tuple[int, str, list[Claim]]] = []
    used_model = False
    if model is not None:
        topic = ", ".join(f"{t.slot(k).label}={v}" for k, v in slots.items() if v)
        lines = [f"이번 사건: {topic or '정보 없음'}"]
        for i, (q, cs) in enumerate(groups, 1):
            lines.append(f"질문 {i}: {q}")
            lines += [f"  {c.id}: {c.text}" for c in cs[: MAX_CLAIMS_TO_MODEL // len(groups)]]
        try:
            out = model.generate_json(_QA_SYSTEM, "\n".join(lines), _QA_SCHEMA)
            used_model = True
            items = out.get("answers")
            for it in items if isinstance(items, list) else []:
                if not isinstance(it, dict) or not isinstance(it.get("text"), str):
                    continue
                qi = it.get("q")
                if not isinstance(qi, int) or not 1 <= qi <= len(groups):
                    continue
                own = {c.id: c for c in groups[qi - 1][1]}  # 그 질문의 후보만 재료
                refs = it.get("from") if isinstance(it.get("from"), list) else []
                cs = list({r: own[r] for r in refs if isinstance(r, str) and r in own}.values())
                text = clean_text(it["text"])[:MAX_SENTENCE_CHARS]
                if text and cs:
                    picked.append((qi - 1, text, cs))
        except ModelError:
            log.info("compose qa 모델 실패 → 샅샅 문장 그대로")
    if not used_model:
        picked = [(i, cs[0].text, [cs[0]]) for i, (_, cs) in enumerate(groups) if cs]
    picked.sort(key=lambda p: p[0])  # 질문 순서대로
    count: dict[int, int] = {}
    for qi, text, cs in picked:
        if count.get(qi, 0) >= MAX_QA_SENTENCES:
            continue
        count[qi] = count.get(qi, 0) + 1
        x = _sentence(sec, text, cs)
        x.qa = groups[qi][0]
        sec.sentences.append(x)
    if sec.status in ("ok", "no_data"):
        sec.status = "ok" if sec.sentences else "no_data"
    log.info("compose qa 질문 %d 후보 %d → 문장 %d", len(groups), len(claims), len(sec.sentences))
    return used_model


_SUMMARY_SCHEMA = {
    "type": "object",
    "properties": {"ids": {"type": "array", "items": {"type": "string"}, "maxItems": MAX_SUMMARY}},
    "required": ["ids"],
}


def pick_summary(t: Template, deck: Deck, model: JsonModel | None) -> list[str]:
    """핵심 요약: 검증된 문장 번호만 고른다. 모델이 실패하면 섹션마다 첫 문장."""
    pool = list(
        {
            x.text: x
            for x in reversed([x for x in deck.all_sentences if x.verified and x.section != QA_KEY])
        }.values()
    )[::-1]  # 섹션마다 같은 글이면 처음 것 하나만 · 예상 질문의 답은 본문과 겹쳐 요약에 넣지 않음
    ids = {x.id for x in pool}
    if not pool:
        return []
    cap = _history_cap(t, deck)
    titles = {s.key: s.title for s in deck.sections}
    if model is not None:
        lines = [f"회의 종류: {t.title}", "회의 직전에 꼭 알아야 할 문장을 중요도 순으로 고른다."]
        if cap is not None:
            lines.append(
                "이번 사건의 내부 보고가 아직 없다. 지난 사건 문장은 이번 사건 일이 아니다."
            )
        for x in pool:
            lines.append(f"{x.id}: [{titles.get(x.section, x.section)}] {x.text}")
        try:
            out = model.generate_json(
                f"회의 자료의 핵심 요약을 만든다. 아래 문장 번호 중 최대 {MAX_SUMMARY}개를 고른다. "
                "문장을 새로 쓰지 않고 번호만 돌려준다.",
                "\n".join(lines),
                _SUMMARY_SCHEMA,
            )
            got = out.get("ids")
            chosen = [i for i in (got if isinstance(got, list) else []) if i in ids]
            chosen = _cap_history(list(dict.fromkeys(chosen)), t, deck, cap)[:MAX_SUMMARY]
            if chosen:
                return chosen
        except ModelError:
            log.info("summary 모델 실패 → 섹션 첫 문장")
    firsts: list[str] = []
    for s in deck.sections:
        first = next((x.id for x in s.sentences if x.verified and x.id in ids), None)
        if first:
            firsts.append(first)
    return _cap_history(firsts, t, deck, cap)[:MAX_SUMMARY]


def _history_cap(t: Template, deck: Deck) -> int | None:
    """이번 사건 섹션(recent_days)이 있는데 모두 비었으면 지난 사건 섹션 문장 상한, 아니면 None."""
    recent = {s.key for s in t.sections if s.recent_days}
    if not recent or any(x.verified for s in deck.sections if s.key in recent for x in s.sentences):
        return None
    return MAX_HISTORY_IN_SUMMARY


def _cap_history(ids: list[str], t: Template, deck: Deck, cap: int | None) -> list[str]:
    if cap is None:
        return ids
    hist = {s.key for s in t.sections if s.history}
    sec = {x.id: x.section for x in deck.all_sentences}
    out: list[str] = []
    n = 0
    for i in ids:
        if sec.get(i) in hist:
            if n >= cap:
                continue
            n += 1
        out.append(i)
    return out
