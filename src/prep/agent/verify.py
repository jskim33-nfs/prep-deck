"""verify: 덱 문장마다 근거 확인 (코드, LLM 없음 — ARCHITECTURE 4절, PRD 4.5).

문장이 통과하려면:
1. 근거 번호가 하나 이상
2. 문장의 숫자가 모두 재료(고른 샅샅 문장 + 근거 쪽 글) 안에 그대로 있음 (쉼표·띄어쓰기 무시)
3. 따옴표로 묶은 이름이 재료 안에 있음
4. 문장 낱말의 대부분이 재료 안에 있음 (다듬기만 허용 — 새 내용을 더한 문장 거름)
5. 원인 단정·책임 판단 문구가 없음 (CLAUDE.md 금지 사항)
다듬은 문장이 실패하면 재료가 된 샅샅 문장 그대로 다시 보고, 그래도 실패하면 "확인 필요"로
옮긴다(지우지 않음 — 사용자가 판단할 재료).

등급: 근거 쪽에 원문 글자가 없고 AI 판독·그림 설명만 있으면 그 근거는 R2. 문장 등급은
근거가 모두 R2이거나 샅샅 AI 요약만이면 R2, 아니면 R1. 그다음 틀의 등급 정책을 적용한다
(include · include_marked=표시해서 넣기 · ask=점검 단계 전까지 "확인 필요" · exclude=빼기).
"""

from __future__ import annotations

import logging
import re

from prep.agent.deck import CheckItem, Deck, Sentence
from prep.client.satsat import PageText, SatsatError, SatsatPool
from prep.templates import Template

log = logging.getLogger(__name__)

MIN_WORD_COVERAGE = 0.6
_NUM = re.compile(r"\d[\d,.]*")
_QUOTED = re.compile(r"['‘\"“]([^'’\"”]{2,30})['’\"”]")
_WORD = re.compile(r"[가-힣A-Za-z0-9]{2,}")
# 원인 단정·책임 판단 (가설·확인할 점은 허용 → '추정'·'가능성'·'확인' 문맥은 통과)
_VERDICT = re.compile(
    r"(원인(?:은|이)\s+[^.。]{1,30}?(?:으로|로)\s*(?:확인|판명|판정|확정|밝혀)"
    r"(?:됐|되었|됨|된다|했|하였|졌)"
    r"|원인으로\s*(?:판명|확정|판정)|(?:책임|과실)(?:이|은)\s*(?:있|명백)|에게\s*책임)"
)
# 낱말 비교 때 떼는 조사·어미 (긴 것부터)
_ENDINGS = sorted(
    [
        "이었다",
        "하였다",
        "되었다",
        "였다",
        "이다",
        "했다",
        "한다",
        "된다",
        "됐다",
        "있다",
        "없다",
        "었다",
        "았다",
        "에서",
        "으로",
        "까지",
        "부터",
        "에게",
        "은",
        "는",
        "이",
        "가",
        "을",
        "를",
        "에",
        "의",
        "로",
        "과",
        "와",
        "도",
        "다",
        "며",
        "고",
    ],
    key=len,
    reverse=True,
)


def _flat(s: str) -> str:
    return re.sub(r"[\s,]", "", s)


def _num(n: str) -> str:
    return n.replace(",", "").rstrip(".")


def _stem(w: str) -> str:
    """조사·어미 떼기 ("이재민은" → "이재민", "확인됐다" → "확인")."""
    for _ in range(2):
        for e in _ENDINGS:
            if w.endswith(e) and len(w) > len(e):
                w = w[: -len(e)]
                break
    return w


def _has_word(w: str, src: str) -> bool:
    return w in src or _stem(w) in src or (len(w) >= 3 and w[:-1] in src)


def check_sentence(text: str, source: str) -> str | None:
    """실패 이유 (통과면 None). source = 재료 글을 이어 붙인 것."""
    src = _flat(source)
    src_nums = {_num(n) for n in _NUM.findall(src)}
    for n in _NUM.findall(_flat(text)):
        if _num(n) not in src_nums and _num(n) not in src:
            return "숫자가 근거에 없음"
    for q in _QUOTED.findall(text):
        if _flat(q) not in src:
            return "이름이 근거에 없음"
    plain = _NUM.sub(" ", text)  # 숫자는 위에서 따로 봤다
    words = [w for w in _WORD.findall(plain) if len(_stem(w)) >= 2]
    if words:
        hit = sum(1 for w in words if _has_word(w, src))
        if hit / len(words) < MIN_WORD_COVERAGE:
            return "근거에 없는 내용이 많음"
    if _VERDICT.search(text):
        return "원인·책임 단정 문구"
    return None


class PageCache:
    def __init__(self, pool: SatsatPool, user: str) -> None:
        self.pool, self.user = pool, user
        self.pages: dict[tuple[str, str, int], PageText | None] = {}

    def get(self, server: str, doc_id: str, page_no: int) -> PageText | None:
        key = (server, doc_id, page_no)
        if key not in self.pages:
            try:
                self.pages[key] = self.pool.get(server).page(doc_id, page_no, user=self.user)
            except SatsatError:
                self.pages[key] = None  # 쪽 글을 못 받으면 샅샅 문장만으로 대조
        return self.pages[key]


def verify_deck(t: Template, deck: Deck, pool: SatsatPool, *, user: str) -> dict[str, int]:
    """덱 문장 검증. 등급 정책 ask로 보류한 문장 수(등급별)를 돌려준다 → 신뢰 질문."""
    pages = PageCache(pool, user)
    held: dict[str, int] = {}
    # 근거 등급: 쪽에 원문 글자가 없고 AI 판독만 → R2
    for ev in deck.evidence.values():
        p = pages.get(ev.server, ev.doc_id, ev.page_no)
        ev.has_figure = p is not None and p.has_figure
        if p is not None and not p.text.strip() and (p.ocr_text.strip() or p.figure.strip()):
            ev.ai_read, ev.tier = True, "R2"
    moved = dropped = fell_back = 0
    for sec in deck.sections:
        by_claim = {c.id: c for c in sec.claims}
        kept: list[Sentence] = []
        for x in sec.sentences:
            claims = [by_claim[c] for c in x.from_claims if c in by_claim]
            parts = [c.text for c in claims]
            for eid in x.evidence_ids:
                ev = deck.evidence[eid]
                p = pages.get(ev.server, ev.doc_id, ev.page_no)
                if p is not None:
                    parts += [p.text, p.ocr_text, p.figure]
            reason = "근거 없음" if not x.evidence_ids else check_sentence(x.text, "\n".join(parts))
            others = {c for y in sec.sentences if y is not x for c in y.from_claims}
            if reason and claims and x.kind == "summary" and not set(x.from_claims) <= others:
                # 다듬은 문장이 떨어지면 재료가 된 샅샅 문장 그대로 다시 본다 — 모델이 후보에
                # 없는 날짜·번호를 섞어 섹션이 통째로 비던 것(새솔도 지난 대응, P-32)
                orig = " ".join(c.text for c in claims)
                if check_sentence(orig, "\n".join(parts)) is None:
                    x.text, reason = orig, None
                    one_quote = len(claims) == 1 and claims[0].kind == "quote"
                    x.kind = "quote" if one_quote else "summary"
                    fell_back += 1
            if reason:
                deck.check.append(CheckItem("검증 실패", sec.key, x.text, reason, x.evidence_ids))
                moved += 1
                continue
            evs = [deck.evidence[e] for e in x.evidence_ids]
            only_ai = all(c.kind == "summary" for c in claims)  # 샅샅 AI 요약만
            x.tier = "R2" if all(e.tier == "R2" for e in evs) or only_ai else "R1"
            policy = t.policy.get(x.tier, "include")
            if policy == "ask" and x.tier in deck.tier_answers:  # 신뢰 질문에 답함
                policy = "include_marked" if deck.tier_answers[x.tier] == "include" else "exclude"
            if policy == "exclude":
                dropped += 1
                continue
            if policy == "ask":  # 신뢰 질문으로 (기본: 넣지 않음)
                held[x.tier] = held.get(x.tier, 0) + 1
                moved += 1
                continue
            x.marked = policy == "include_marked"
            x.verified = True
            kept.append(x)
        sec.sentences = kept
        if sec.kind == "internal" and sec.status == "ok" and not kept:
            sec.status = "no_data"
    log.info("verify 통과 %d(원문으로 되돌림 %d) 확인필요로 %d 정책제외 %d",
             len(deck.all_sentences), fell_back, moved, dropped)  # fmt: skip
    return held
