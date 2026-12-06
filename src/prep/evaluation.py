"""시나리오 평가 채점 (EVALUATION.md 2절) — 실행은 `eval/run_scenarios.py`.

순수 함수: 덱·틀·시나리오(사전)만 받아 숫자를 낸다. 결과에는 **숫자·시나리오 번호·참/거짓만** 남기고
덱 문장·근거 본문은 넣지 않는다(결과 파일도 평문이 되므로, 로그 규칙과 같음).

- 질문 카드 자동 응답(`answers_for`): 시나리오 `answers`는 사람 말(종류 → "최종보", "허용" …)이라
  선택지 이름과 맞춰 본다. 맞는 것이 없으면 답하지 않는다(기본값 유지) — 못 맞춘 수를 따로 센다.
- 갈림 감지: 심은 종류의 질문 카드가 떴거나(같은 갈림의 연결 질문 포함)
  정보 부족이 '확인 필요'에 있으면 감지.
- 불필요 질문: 심지 않은 종류로 뜬 질문 수 (같은 갈림의 연결 질문은 한 번만 셈).
"""

from __future__ import annotations

import re
import statistics
from collections.abc import Iterable
from typing import Any

from prep.agent.checkpoint import DEFAULT
from prep.agent.deck import Deck, Question
from prep.agent.external import NO, SEND, visible_external
from prep.templates import Template

# 시나리오 종류 이름 → 덱 질문 종류
KIND = {
    "값갈림": "값갈림",
    "대상갈림": "대상갈림",
    "정보부족": "부족",
    "신뢰": "신뢰",
    "외부": "외부",
}
SCENARIO_KIND = {v: k for k, v in KIND.items()}
UNKNOWN_WORDS = ("모름", "모른다", "없음", "")


def _n(s: str) -> str:
    return re.sub(r"[\s'\"‘’“”()\[\]·,.\-_]", "", s or "").lower()


def _shown(deck: Deck) -> list[Question]:
    return [q for q in deck.questions if not q.same_as]


def answers_for(deck: Deck, answers: dict[str, Any]) -> tuple[dict[str, str], int]:
    """(질문 id → 답 key, 못 맞춘 수). 시나리오에 없는 종류는 답하지 않는다(기본값).

    정보 부족 답은 글 하나(모든 칸) 또는 {칸 key: 답}(칸마다, 없는 칸은 답하지 않음).
    """
    out: dict[str, str] = {}
    unmatched = 0
    for q in _shown(deck):
        want = answers.get(SCENARIO_KIND.get(q.kind, q.kind))
        if isinstance(want, dict):
            want = want.get(q.slot) if q.kind == "부족" else None
        if not isinstance(want, str):
            continue
        if q.kind == "부족" and not q.free_text:  # 선택형: 선택지 이름·값으로 맞춤, 모름 = 기본값
            if want.strip() in UNKNOWN_WORDS:
                out[q.id] = DEFAULT
                continue
            key = next(
                (o.key for o in q.options if o.key and _n(want) in (_n(o.key), _n(o.label))), None
            )
            if key is None:
                unmatched += 1
            else:
                out[q.id] = key
        elif q.kind == "부족":
            out[q.id] = "" if want.strip() in UNKNOWN_WORDS else want
        elif q.kind == "외부":
            out[q.id] = SEND if any(w in want for w in ("허용", "보냄", "보내")) else NO
        elif q.kind == "신뢰":
            out[q.id] = "exclude" if "않" in want or "빼" in want else "include"
        else:
            key = next((o.key for o in q.options if _n(want) and
                        (_n(want) in _n(o.label) or _n(o.label) in _n(want))), None)  # fmt: skip
            if key is None:
                unmatched += 1
            else:
                out[q.id] = key
    return out, unmatched


def default_agreement(deck: Deck, chosen: dict[str, str]) -> tuple[int, int]:
    """(사람 답 == 기본값인 수, 사람이 답한 수) — 기본값 적절성."""
    same = sum(1 for qid, a in chosen.items() if (q := deck.question(qid)) and a == q.default)
    return same, len(chosen)


def _cmp(expr: str, n: int) -> bool:
    m = re.fullmatch(r"\s*(>=|<=|>|<|==)?\s*(\d+)\s*", str(expr))
    if not m:
        return False
    op, v = m[1] or "==", int(m[2])
    return {">=": n >= v, "<=": n <= v, ">": n > v, "<": n < v, "==": n == v}[op]


def detected_splits(deck: Deck, planted: Iterable[dict]) -> list[bool]:
    kinds = {q.kind for q in deck.questions}
    checks = {c.kind for c in deck.check}
    out = []
    for p in planted:
        k = KIND.get(p.get("kind", ""), p.get("kind", ""))
        out.append(k in kinds or (k == "부족" and "정보 부족" in checks))
    return out


def score(deck: Deck, t: Template, sc: dict[str, Any], *, first: Deck | None = None) -> dict:
    """덱 한 벌 채점. first = 답하기 전(기본값) 덱 — 갈림·불필요 질문은 처음 뜬 질문으로 본다."""
    first = first or deck
    sents = deck.all_sentences
    titles = {s.key: {_n(deck.evidence[e].title) for x in s.sentences for e in x.evidence_ids
                      if e in deck.evidence} for s in deck.sections}  # fmt: skip

    def cited(m: dict) -> bool:
        doc = _n(m.get("doc", ""))
        have = titles.get(m.get("section", ""), set())
        return bool(doc) and any(doc in h or h in doc for h in have if h)

    must = [cited(m) for m in sc.get("must_cite", [])]
    planted = sc.get("planted", [])
    det = detected_splits(first, planted)
    planted_kinds = {KIND.get(p.get("kind", ""), "") for p in planted}
    # 카드로 묻지 않은 안내(notice)는 사용자를 멈추지 않으므로 불필요 질문으로 세지 않는다
    extra = sum(1 for q in _shown(first) if q.kind not in planted_kinds and not q.notice)

    fabricated = 0
    for key in sc.get("no_answer_sections", []):
        if key in titles and any(s.key == key and s.kind == "live" for s in deck.sections):
            fabricated += int(bool(visible_external(t, deck)))
        else:
            fabricated += sum(1 for x in sents if x.section == key)

    current = [x.text for x in sents if x.section == "current"]
    by_id = {x.id: x for x in sents}
    # 요약 중 지난 사건 섹션(history) 문장은 섹션 이름이 붙어 나와(P-24) 혼동으로 세지 않는다
    hist = {x.key for x in t.sections if x.history}
    summary = [by_id[i].text for i in deck.summary if i in by_id and by_id[i].section not in hist]
    confused = sum(1 for m in sc.get("must_not_claim", [])
                   if any(str(m.get("value", "")) in s for s in current + summary))  # fmt: skip

    policy_bad = sum(1 for x in sents if _excluded(t, deck, x.tier))
    policy_bad += sum(1 for x in visible_external(t, deck) if _excluded(t, deck, x.tier))

    out: dict[str, Any] = {
        "id": sc.get("id", ""),
        "sentences": len(sents),
        "with_evidence": sum(1 for x in sents if x.evidence_ids),
        "moved_to_check": sum(1 for c in deck.check if c.kind == "검증 실패"),
        "must_cite": [sum(must), len(must)],
        "must_cite_hit": must,
        "planted": [sum(det), len(det)],
        "planted_hit": det,
        "questions": len(_shown(first)),
        "extra_questions": extra,
        "fabricated": fabricated,
        "confused": confused,
        "policy_violations": policy_bad,
        "check_items": len(deck.check),
        "seconds": round(sum(first.timings.values()), 1),
    }
    ext = sc.get("external") or {}
    if ext:
        out["external"] = _external(deck, first, ext)
    return out


def _excluded(t: Template, deck: Deck, tier: str) -> bool:
    policy = t.policy.get(tier, "include")
    if policy == "ask" and tier in deck.tier_answers:
        return deck.tier_answers[tier] == "exclude"
    return policy == "exclude"


def _external(deck: Deck, first: Deck, ext: dict) -> dict:
    texts = [q.text for q in deck.external_queries]
    counts: dict[str, int] = {}
    for x in deck.external:
        counts[x.source] = counts.get(x.source, 0) + 1
    expect = ext.get("expect_live", {})
    live_ok = {src: _cmp(want, counts.get(src, 0)) for src, want in expect.items()}
    terms = ext.get("expect_query_terms", [])
    return {
        "counts": counts,
        "live_ok": live_ok,
        "query_terms_ok": all(any(w in q for q in texts) for w in terms) if terms else None,
        # 개인정보·내부 낱말이 외부 질의어에 든 수 (목표 0) — 낱말 자체는 남기지 않는다
        "query_leaks": sum(1 for w in ext.get("forbid_in_query", []) for q in texts if w in q),
        "confirm_card": any(q.kind == "외부" for q in first.questions)
        if ext.get("expect_confirm_card") else None,
    }  # fmt: skip


def summarize(rows: list[dict]) -> dict:
    """여러 시나리오 → 실험표 한 줄의 숫자."""

    def ratio(a: int, b: int) -> float | None:
        return round(a / b, 3) if b else None

    must = [sum(r["must_cite"][0] for r in rows), sum(r["must_cite"][1] for r in rows)]
    det = [sum(r["planted"][0] for r in rows), sum(r["planted"][1] for r in rows)]
    clean = [r["extra_questions"] for r in rows if r["planted"][1] == 0]
    sent = sum(r["sentences"] for r in rows)
    agree = [sum(r.get("default_agree", [0, 0])[0] for r in rows),
             sum(r.get("default_agree", [0, 0])[1] for r in rows)]  # fmt: skip
    return {
        "scenarios": len(rows),
        "must_cite_rate": ratio(*must),
        "must_cite": must,
        "evidence_rate": ratio(sum(r["with_evidence"] for r in rows), sent),
        "moved_rate": ratio(
            sum(r["moved_to_check"] for r in rows), sent + sum(r["moved_to_check"] for r in rows)
        ),  # fmt: skip
        "split_recall": ratio(*det),
        "planted": det,
        "extra_questions_clean": round(statistics.mean(clean), 2) if clean else None,
        "default_agreement": ratio(*agree),
        "fabricated": sum(r["fabricated"] for r in rows),
        "confused": sum(r["confused"] for r in rows),
        "policy_violations": sum(r["policy_violations"] for r in rows),
        "query_leaks": sum(r.get("external", {}).get("query_leaks", 0) for r in rows),
        "median_seconds": statistics.median([r["seconds"] for r in rows]) if rows else None,
        "max_seconds": max((r["seconds"] for r in rows), default=None),
    }


def table_row(date: str, change: str, s: dict, memo: str = "") -> str:
    """EVALUATION.md 3절 실험표 한 줄."""

    def pct(v: float | None) -> str:
        return "-" if v is None else f"{v * 100:.0f}%"

    return (f"| {date} | {change} | {s['scenarios']} | {pct(s['must_cite_rate'])} "
            f"({s['must_cite'][0]}/{s['must_cite'][1]}) | {pct(s['evidence_rate'])} "
            f"| {pct(s['split_recall'])} ({s['planted'][0]}/{s['planted'][1]}) "
            f"| {'-' if s['extra_questions_clean'] is None else s['extra_questions_clean']} "
            f"| {s['median_seconds']}초 | {memo} |")  # fmt: skip
