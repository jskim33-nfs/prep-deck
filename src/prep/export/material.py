"""내보내기 보강 재료 (P-33, 사용자 2026-12-07 — 한글로 받아 본 뒤):

- 원문 발췌(`excerpt`): 덱 문장(요약된 핵심 문구)은 굵게 두고, 그 아래 근거 쪽 원문에서 그 문장과
  가장 맞는 대목과 앞뒤 한 문장씩을 **고치지 않고** 옮긴다. 새 내용을 만들지 않으므로 검증 원칙
  (근거 없는 문장 금지)을 지킨다. 맞는 대목이 충분히 겹치지 않으면 넣지 않는다.
- 그림 고르기(`pick_figures`): 샅샅이 그림·사진을 본 근거 쪽 중, 그림 설명이 그 쪽을 근거로 쓴
  문장·개요 칸과 낱말이 겹치는 것만. 현장 사진·도면을 표보다 먼저. 섹션마다 MAX_PER_SECTION장,
  한 문서에서 MAX_PER_DOC장, 덱 전체 MAX_FIGURES장까지. 규칙을 통과한 후보는 로컬 모델이 그림
  설명 글로 덱 주제에 맞는지 한 번 더 본다(`judge_figures`, 안 맞으면 빼고 다음 후보로).
- 파일 이름(`export_name`): 틀의 file_name(공개 칸만)으로 짧게 — '김치냉장고 화재 감식자료_261207'.

순수 함수(샅샅 호출 없음). 쪽 글·그림 설명은 부르는 쪽(`export.figures`)이 샅샅 API로 받아 넘긴다.
"""

from __future__ import annotations

import re
import string
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from prep.agent.deck import Deck, Sentence
from prep.models import JsonModel, ModelError
from prep.templates import QA_KEY, Template

KST = timezone(timedelta(hours=9))
MAX_FIGURES = 12
MAX_PER_SECTION = 3
MAX_PER_DOC = 2
MAX_EXCERPT_CHARS = 360
MIN_MATCH = 0.3  # 덱 문장 낱말 중 원문 대목에 있는 비율 — 이보다 낮으면 발췌하지 않음
NEIGHBOR_SHARED = 2  # 앞뒤 문장을 붙이려면 덱 문장과 겹치는 낱말 수 (엉뚱한 앞 문장 방지)
MIN_NEW = 0.25  # 발췌 낱말 중 덱 문장에 없는 비율 — 이보다 낮으면 덧붙일 게 없음

_WORD = re.compile(r"[가-힣A-Za-z0-9]{2,}")
_BULLET = re.compile(r"^\s*(?:[○□※▶◦ㆍ•■●◆◇▷\-–]|\d+[.)]|[가-하][.)])\s*")
_CAPTION = re.compile(r"^\s*<?\s*(?:사진|그림|표)\s*\d")
_ENDING = re.compile(r"(?:[.!?。]|다|임|함|음|됨|있음|없음|바람|요)[\"'”’)\]]?\s*$")
# 줄 머리에 와도 앞 낱말에 붙지 않는 한두 글자 낱말
_SHORT_WORDS = frozenset(set("및등또각약총그전후내외수것때중간단즉곧더꼭다이저"))
# 흔해서 관련도를 가르지 못하는 낱말 (그림 고르기)
_COMMON_TEXT = """있습니다 합니다 있으며 하였습니다 되었습니다 발생 발생한 발생하였습니다
화재 사진 현장 모습
이미지 문서 보여 보여줍니다 있는 위해 관련 경우 대한 통해 따라 등의 등을 및 또한 이는
확인 확인할 필요 필요합니다 사항 내용 자료 이번"""
_COMMON = frozenset(_COMMON_TEXT.split())


@dataclass
class PageInfo:
    """근거 쪽의 원문 글과 샅샅 그림 설명 (내보내기 때 샅샅 쪽 API에서)."""

    text: str
    figure: str = ""


# ───────── 원문 발췌 ─────────


def _join_lines(text: str) -> list[str]:
    """쪽 글 → 문단 목록. 글머리표·사진 설명은 문단을 나누고, 줄바꿈은 이어 붙인다.
    한국어 문서는 낱말 중간에서도 줄이 바뀌므로 다음 줄 첫 낱말이 한두 글자면 띄우지 않는다
    ('진\\n행 중임' → '진행 중임', '반복적인\\n릴레이의' → '반복적인 릴레이의')."""
    paras: list[str] = []
    cur = ""
    lines = [" ".join(r.split()) for r in text.splitlines()]
    body = [i for i, ln in enumerate(lines) if ln]
    edge = set(body[:4]) | set(body[-2:])  # 쪽 머리·꼬리 (문서 제목·기관 이름 줄)
    for n, line in enumerate(lines):
        # 머리·꼬리 줄 중 맺음말도 없고 조사로 끝나지도 않는 것(문장 중간이 아닌 것)만 뺀다
        mid = re.search(r"[의를을에인고며서와과로는은이가된한]$", line)
        if (
            n in edge
            and len(line) >= 8
            and not (_ENDING.search(line) or mid or _BULLET.match(line))
        ):
            if cur:
                paras.append(cur)
            cur = ""
            continue
        if not line:
            if cur:
                paras.append(cur)
            cur = ""
            continue
        if _CAPTION.match(line) or re.fullmatch(r"\d+", line):
            if cur:
                paras.append(cur)
            cur = ""
            continue
        if _BULLET.match(line) and cur:
            paras.append(cur)
            cur = ""
        if not cur:
            cur = line
            continue
        first = re.sub(r"[.,!?。·)\]]+$", "", line.split(" ", 1)[0])
        glue = len(first) <= 2 and first not in _SHORT_WORDS and re.match(r"[가-힣]", first)
        cur += line if glue and not re.search(r"[.!?。]$", cur) else " " + line
    if cur:
        paras.append(cur)
    return paras


def _units(text: str) -> list[str]:
    """문장 단위 (머리글처럼 맺음말이 없는 줄은 뺀다 — 'SOP제목 …', '국립과학수사연구원 …')."""
    out: list[str] = []
    for p in _join_lines(text):
        for s in re.split(r"(?<=[.!?。])\s+(?=\S)", p):
            s = s.strip()
            if len(s) >= 8 and _ENDING.search(s):
                out.append(s)
    return out


def _stem(w: str) -> str:
    from prep.agent.verify import _stem as stem  # 조사·어미 떼기 (검증과 같은 규칙)

    return stem(w)


def _words(s: str) -> set[str]:
    return {_stem(w) for w in _WORD.findall(s) if len(_stem(w)) >= 2}


def excerpt(target: str, page_text: str) -> str:
    """target(덱 문장 + 재료 샅샅 문장)과 가장 맞는 원문 대목 + 앞뒤 한 문장. 없으면 ""."""
    units = _units(page_text)
    want = _words(target)
    if not units or not want:
        return ""
    scores = [len(want & _words(u)) / len(want) for u in units]
    i = max(range(len(units)), key=lambda k: scores[k])
    if scores[i] < MIN_MATCH:
        return ""
    picked = [i]
    for j in (i - 1, i + 1):  # 앞뒤 한 문장씩 — 같은 이야기일 때만(낱말이 겹침), 길이 안에서
        if not 0 <= j < len(units) or len(want & _words(units[j])) < NEIGHBOR_SHARED:
            continue
        if sum(len(units[k]) for k in picked) + len(units[j]) <= MAX_EXCERPT_CHARS:
            picked.append(j)
    text = " ".join(units[k] for k in sorted(picked))
    if len(text) > MAX_EXCERPT_CHARS:
        text = text[: MAX_EXCERPT_CHARS - 1].rstrip() + "…"
    got = _words(text)
    if not got or len(got - want) / len(got) < MIN_NEW:
        return ""  # 덱 문장과 거의 같다 — 덧붙일 게 없음
    return text


def sentence_excerpt(deck: Deck, x: Sentence, pages: dict[str, PageInfo]) -> str:
    """덱 문장의 원문 발췌 — 근거 중 원문 글이 있는 첫 쪽에서."""
    sec = next((s for s in deck.sections if s.key == x.section), None)
    claims = [c.text for c in sec.claims if c.id in x.from_claims] if sec else []
    target = " ".join([x.text, *claims])
    for eid in x.evidence_ids:
        p = pages.get(eid)
        if p is not None and p.text.strip():
            found = excerpt(target, p.text)
            if found:
                return found
    return ""


# ───────── 그림 고르기 ─────────


def _fig_terms(deck: Deck, eid: str) -> set[str]:
    words: set[str] = set()
    for x in deck.all_sentences:
        if eid in x.evidence_ids:
            words |= _words(x.text)
    for v in deck.slots.values():
        words |= _words(v)
    return {w for w in words if w not in _COMMON}


def _fig_rank(figure: str, terms: set[str], own_doc: bool = False) -> tuple[int, int] | None:
    """(현장 사진·도면인가, 겹친 낱말 수). 관련 낮으면 None.
    own_doc(문서 제목에 개요 칸 낱말 — 이 지역·재난의 문서)이면 그 쪽의 '현장 사진'은 낱말이 안
    겹쳐도 넣는다 — 새솔도 최종보의 눈꽃군 제설 현장 사진(문장은 고립 마을 이야기라 겹침 0).
    재해연보 같은 전국 문서의 다른 곳 사진(강원 덱의 강남역 침수)은 넣지 않는다 (2026-12-07)."""
    hit = len(terms & _words(figure))
    photo = 1 if re.search(r"사진|도면|구조도|그림\s*\d", figure) else 0
    site = own_doc and re.search(r"현장\S*\s*(?:사진|모습)", figure)
    if hit < 2 and not (photo and hit >= 1) and not site:
        return None
    return photo, hit


def figure_candidates(deck: Deck, pages: dict[str, PageInfo]) -> list[str]:
    """낱말 규칙을 통과한 그림 후보 전부(장수 제한 전) — 모델 주제 판정에 넘길 것."""
    out: list[str] = []
    for eids in pick_figures(deck, pages, unlimited=True).values():
        out += [e for e in eids if e not in out]
    return out


def pick_figures(
    deck: Deck,
    pages: dict[str, PageInfo],
    allow: set[str] | None = None,
    *,
    unlimited: bool = False,
) -> dict[str, list[str]]:
    """섹션 key → 넣을 근거 id (문장 순서대로 후보를 모아 관련도 순).
    allow: 이 근거만(모델 주제 판정을 통과하고 받아 온 그림). unlimited: 장수 제한 없이."""
    out: dict[str, list[str]] = {}
    seen: set[tuple[str, str, int]] = set()
    per_doc: dict[tuple[str, str], int] = {}
    total = 0
    slot_words = {w for v in deck.slots.values() for w in v.split() if len(w) >= 2}
    for s in deck.sections:
        if s.kind != "internal" or not s.sentences:
            continue
        cands: list[tuple[tuple[int, int], int, str]] = []
        for x in s.sentences:
            for eid in x.evidence_ids:
                ev = deck.evidence.get(eid)
                p = pages.get(eid)
                if ev is None or p is None or not ev.has_figure or not p.figure.strip():
                    continue
                if allow is not None and eid not in allow:
                    continue
                key = (ev.server, ev.doc_id, ev.page_no)
                if key in seen or any(c[2] == eid for c in cands):
                    continue
                own = any(w in ev.title for w in slot_words)
                rank = _fig_rank(p.figure, _fig_terms(deck, eid), own)
                if rank is not None:
                    cands.append((rank, -len(cands), eid))
        cands.sort(reverse=True)
        limit = 1 if s.key == QA_KEY else MAX_PER_SECTION
        for _, _, eid in cands:
            ev = deck.evidence[eid]
            doc = (ev.server, ev.doc_id)
            if unlimited:
                out.setdefault(s.key, []).append(eid)
                continue
            if total >= MAX_FIGURES or len(out.get(s.key, [])) >= limit:
                break
            if per_doc.get(doc, 0) >= MAX_PER_DOC:
                continue
            per_doc[doc] = per_doc.get(doc, 0) + 1
            seen.add((ev.server, ev.doc_id, ev.page_no))
            out.setdefault(s.key, []).append(eid)
            total += 1
    return out


# 문장은 실측으로 골랐다(2026-12-07, 예시 덱 6개): '판단이 서지 않으면 true'·'같은 지역'을 넣으면
# 제품인증 안내 그림을 통과시키고 전기차 충돌 영상을 뺐다. 대상(about)을 먼저 적게 하면 안정적
FIT_SYSTEM = (
    "회의 개요의 주제와 같은 종류의 사고·재난·제품·현장을 다룬 그림만 참고 그림으로 맞다(true). "
    "주제와 다른 제품이나 다른 종류의 일을 다룬 그림은 false. "
    "그림마다 먼저 다루는 대상(about)을 짧게 적어라."
)
FIT_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "fits": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "n": {"type": "integer"},
                    "about": {"type": "string"},
                    "fits": {"type": "boolean"},
                },
                "required": ["n", "about", "fits"],
            },
        }
    },
    "required": ["fits"],
}
FIT_DESC_CHARS = 400


def judge_figures(
    deck: Deck, pages: dict[str, PageInfo], eids: list[str], model: JsonModel | None
) -> set[str]:
    """로컬 모델이 덱 주제와 안 맞는다고 본 그림 후보(뺄 것). 그림 설명 글로 한 번에 묻는다
    (이미지를 직접 보이면 쪽 전체 렌더라 판정이 들쭉날쭉 — 2026-12-07 실측). 모델이 없거나
    실패하면 아무것도 빼지 않는다(낱말 규칙 결과 그대로)."""
    if model is None or not eids:
        return set()
    lines = []
    for n, eid in enumerate(eids, 1):
        ev = deck.evidence[eid]
        desc = " ".join(pages[eid].figure.split())[:FIT_DESC_CHARS]
        lines.append(f"{n}. 문서 '{ev.title}' {ev.page_no}쪽: {desc}")
    user = f"회의 개요: {deck.overview}\n\n그림 목록:\n" + "\n".join(lines)
    try:
        got = model.generate_json(FIT_SYSTEM, user, FIT_SCHEMA)
    except ModelError:
        return set()
    out: set[str] = set()
    for item in got.get("fits", []) if isinstance(got, dict) else []:
        try:
            n, fits = int(item["n"]), item["fits"]
        except (KeyError, TypeError, ValueError):
            continue
        if fits is False and 1 <= n <= len(eids):
            out.add(eids[n - 1])
    return out


# ───────── 파일 이름 ─────────

_BAD_NAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def _fill_public(pattern: str, deck: Deck, t: Template | None) -> str:
    """틀 글을 공개 칸으로 채운다(빈 칸은 빠지고 겹친 낱말은 한 번). 채운 칸이 없으면 ""."""
    words: list[str] = []
    public = set(t.public_slot_keys) if t is not None else set()
    filled = 0
    for literal, field, _, _ in string.Formatter().parse(pattern):
        words += literal.split()
        if field and field in public and deck.slots.get(field):
            words += deck.slots[field].split()
            filled += 1
    return " ".join(dict.fromkeys(words)) if filled else ""


def deck_heading(deck: Deck, t: Template | None) -> str:
    """자료 제목 (P-37): 틀 heading을 공개 칸으로 — '아파트 주방 김치냉장고 화재 감식 준비 자료'.
    틀에 없거나 채울 칸이 없으면 개요 문장 그대로."""
    made = _fill_public(t.heading, deck, t) if t is not None and t.heading else ""
    return made or deck.overview


def export_name(deck: Deck, t: Template | None, created_at: str = "") -> str:
    """확장자 없는 파일 이름. 틀 file_name을 공개 칸으로 채우고(빈 칸은 빠짐) 날짜(YYMMDD)를
    붙인다."""
    name = _fill_public(t.file_name if t is not None else "", deck, t) or deck.title or "회의자료"
    name = _BAD_NAME.sub("", name).strip()[:40].strip() or "회의자료"
    try:
        stamp = datetime.fromisoformat(created_at).astimezone(KST).strftime("%y%m%d")
    except ValueError:
        stamp = ""
    return f"{name}_{stamp}" if stamp else name
