"""덱 → 내보내기 문서 (기관 보고서 서식, 출처는 문서 끝 미주) — PRD 4.5, 완료 기준 10.

순수 함수: 덱·틀만 받아 문단 목록을 만든다. 실제 HWP·PDF는 `export.hwp`가 그린다.

- 문장마다 그 근거를 각주로 (문서 이름·쪽·샅샅 서버). 내부 주소(URL)는 넣지 않는다 —
  받는 유관기관은 샅샅에 들어올 수 없고, 내부 호스트 이름을 문서에 남기지 않기 위해.
- 실시간(외부) 구획: 등급 정책상 보이는 것만(화면과 같음). 네이버 뉴스는 **제목·원문 링크만**(P-09),
  공공 자료는 받은 본문 그대로 + 각주(기관·게시·수집 시각·링크).
- 외부 자료 제목의 강조 태그·글자 참조는 그릴 때만 푼다(내용을 고치지 않음).
- 확인 필요·결정 기록·출처 목록까지 화면과 같은 순서.
- 주는 짧게(문서 이름·쪽), 같은 근거가 다시 나오면 '앞 주 n)과 같음'(한글 미주). 출처 목록은 작은
  글씨(small)로 서버까지 — 본문에 집중하게 (P-32, 사용자 2026-12-06).
- 본문 문장은 핵심 문구로 굵게, 그 아래 근거 쪽 원문 발췌(앞뒤 문장 포함, 고치지 않음)를 보통 글씨로
  (P-33). 그림은 관련도로 골라 섹션마다 여러 장, 두 장씩 나란히 (`export.material`).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Literal

from prep.agent.deck import NO_DATA_TEXT, Deck, Sentence, filtered_note, summary_source
from prep.agent.external import in_place, visible_external
from prep.export.material import PageInfo, deck_heading, pick_figures, sentence_excerpt
from prep.sources import CATALOG
from prep.sources.collect import plain_html
from prep.sources.news_filter import age_label, live_age_note
from prep.templates import QA_KEY, Template

KST = timezone(timedelta(hours=9))
ROMAN = ["Ⅰ", "Ⅱ", "Ⅲ", "Ⅳ", "Ⅴ", "Ⅵ", "Ⅶ", "Ⅷ", "Ⅸ", "Ⅹ", "Ⅺ", "Ⅻ"]
SERVER = {"fire": "화재 샅샅", "admin": "행정 샅샅"}
TIER = {"R3": "공공 공식", "R4": "언론", "R5": "SNS"}
BlockKind = Literal[
    "title", "meta", "heading", "item", "sub", "note", "plain", "small", "figure", "excerpt"
]


@dataclass
class Block:
    kind: BlockKind
    text: str
    notes: list[str] = field(default_factory=list)  # 이 문단 끝에 붙일 주
    images: list[bytes] = field(default_factory=list)  # figure: 나란히 놓을 png (text는 설명 줄)
    strong: str = ""  # text 앞에 굵게 쓸 부분 (핵심 문구) — 나머지 text는 보통 글씨


@dataclass
class ExportDoc:
    title: str
    blocks: list[Block]

    @property
    def footnotes(self) -> list[str]:
        return [n for b in self.blocks for n in b.notes]


_ENT = {"&quot;": '"', "&amp;": "&", "&lt;": "<", "&gt;": ">", "&#39;": "'", "&apos;": "'"}


def as_given(text: str) -> str:
    """외부 자료 글자: 출처가 준 <b> 강조를 빼고 글자 참조를 풀어 쓴다(화면과 같은 처리)."""
    t = re.sub(r"</?b>", "", text or "", flags=re.I)
    return re.sub(r"&(quot|amp|lt|gt|#39|apos);", lambda m: _ENT[m.group(0)], t)


def kst(iso: str) -> str:
    if not iso:
        return ""
    try:
        return datetime.fromisoformat(iso).astimezone(KST).strftime("%Y. %m. %d. %H:%M")
    except ValueError:
        return ""


def _ev_note(deck: Deck, eid: str, *, full: bool = False) -> str:
    """각주(짧게: 문서 이름·쪽) / 출처 목록(full: 서버까지)."""
    e = deck.evidence[eid]
    ai = " (AI 판독)" if e.ai_read else ""
    where = f" · {SERVER.get(e.server, e.server)}" if full else ""
    return f"{e.title or '(제목 없음)'} {e.page_no}쪽{where}{ai}"


def _shorten_repeats(blocks: list[Block]) -> None:
    """같은 주가 다시 나오면 '앞 주 n)과 같음' (한글 미주 번호는 넣은 차례대로 1부터)."""
    first: dict[str, int] = {}
    n = 0
    for blk in blocks:
        for i, note in enumerate(blk.notes):
            n += 1
            if note in first:
                blk.notes[i] = f"앞 주 {first[note]})과 같음"
            else:
                first[note] = n


def _sentence(deck: Deck, x: Sentence, marker: str, source: str = "") -> Block:
    mark = " (AI 판독 — 원본 확인)" if x.marked else ""
    mark += f" [{source}]" if source else ""
    notes = [_ev_note(deck, e) for e in x.evidence_ids if e in deck.evidence]
    return Block("item" if marker == "□" else "sub", f"{marker} {x.text}{mark}", notes)


def _expanded(deck: Deck, x: Sentence, pages: dict[str, PageInfo]) -> list[Block]:
    """본문 문장: 핵심 문구(굵게) + 근거 원문 발췌(보통 글씨, 앞뒤 문장 포함) (P-33)."""
    mark = " (AI 판독 — 원본 확인)" if x.marked else ""
    notes = [_ev_note(deck, e) for e in x.evidence_ids if e in deck.evidence]
    out = [Block("sub", mark, notes, strong=f"○ {x.text}")]
    if found := sentence_excerpt(deck, x, pages):
        out.append(Block("excerpt", f"원문: {found}"))
    return out


def _figure_blocks(
    deck: Deck, eids: list[str], figures: dict[str, bytes], start: int
) -> list[Block]:
    """그림을 두 장씩 나란히, 아래에 '그림 n. 문서 n쪽' 설명 줄."""
    out: list[Block] = []
    got = [e for e in eids if e in figures]
    for i in range(0, len(got), 2):
        pair = got[i : i + 2]
        caps = []
        for k, e in enumerate(pair):
            ev = deck.evidence[e]
            side = ("(왼쪽)", "(오른쪽)")[k] if len(pair) > 1 else ""
            caps.append(f"그림 {start + i + k}{side}. {ev.title or '(제목 없음)'} {ev.page_no}쪽")
        out.append(Block("figure", "\n".join(caps), images=[figures[e] for e in pair]))
    return out


def build_export(
    deck: Deck, t: Template | None, *, created_at: str = "",
    pages: dict[str, PageInfo] | None = None, figures: dict[str, bytes] | None = None,
) -> ExportDoc:  # fmt: skip
    """pages: 근거 id → 쪽 글·그림 설명(원문 발췌·그림 고르기용) · figures: 근거 id → png
    (pick_figures 중 받은 것). 없으면 발췌·그림 없이."""
    pages, figures = pages or {}, figures or {}
    if deck.figures is not None:  # 덱을 만들 때 골라 둔 그림(P-37) 중 받아 온 것
        fig_of = {k: [e for e in v if e in figures] for k, v in deck.shown_figures().items()}
    else:  # 이전 덱: 받아 온(주제 판정 통과) 그림으로만 다시 고름
        fig_of = pick_figures(deck, pages, set(figures))
    fig_no = 1
    b: list[Block] = []
    title = deck_heading(deck, t)  # 개요 문장 대신 짧은 제목 (P-37)
    b.append(Block("title", title))
    made = kst(created_at)
    b.append(Block("meta", f"{deck.title} · 작성 {made}" if made else deck.title))
    if title != deck.overview:
        b.append(Block("meta", f"개요: {deck.overview}"))
    b.append(Block("meta", "PREP 자동 작성 — 모든 문장의 근거는 문서 끝 미주에 있습니다. "
                   "원인·책임 판단이 아닌 회의 준비 자료입니다."))  # fmt: skip
    if deck.slots:
        labels = {s.key: s.label for s in t.slots} if t else {}
        for k, v in deck.slots.items():
            if v:
                b.append(Block("plain", f"- {labels.get(k, k)}: {v}"))

    no = 0

    def heading(title: str) -> None:
        nonlocal no
        b.append(Block("heading", f"{ROMAN[no] if no < len(ROMAN) else no + 1}. {title}"))
        no += 1

    def history(section: str) -> None:
        for q in deck.questions:
            if q.section != section or q.status == "open" or q.same_as or q.kind == "신뢰":
                continue
            by = "사용자 선택" if q.status == "answered" else "기본값"
            if q.kind == "외부":
                label = "보냄" if q.answer == "send" else "보내지 않음"
                b.append(Block("note", f"※ 외부 검색: {label} ({by})"))
                continue
            pick = next((o.label for o in q.options if o.key and o.key == q.answer), "")
            label = (pick or q.answer) if q.kind == "부족" else pick
            b.append(Block("note", f"※ {q.item}: {label or '그 정보 없이'} 기준으로 정리함 ({by})"))

    heading("핵심 요약")
    by_id = {x.id: x for x in deck.all_sentences}
    summary = [by_id[i] for i in deck.summary if i in by_id]
    if summary:
        b += [_sentence(deck, x, "□", summary_source(deck, x)) for x in summary]
    else:
        b.append(Block("plain", "요약할 문장이 없습니다. 확인 필요를 보세요."))
    history("")

    for s in deck.sections:
        heading(s.title)
        history(s.key)
        ts = next((x for x in t.sections if x.key == s.key), None) if t else None
        if s.kind == "live":
            b += _live(deck, t)
        elif ts is not None and ts.external:  # 공식 목록(외부) 먼저, 내부 근거 문장은 아래 (P-43)
            b.append(Block("item", f"가. {ts.external_title or '외부 공개 목록'}"))
            b += _live(deck, t, frozenset(ts.external))
            b.append(Block("item", f"나. {ts.internal_title or '내부 자료'}"))
            if s.sentences:
                for x in s.sentences:
                    b += _expanded(deck, x, pages)
            else:
                b.append(Block("plain", NO_DATA_TEXT))
        elif s.key == QA_KEY and s.status != "blocked" and s.queries:
            for q in s.queries:  # 질문(묻는 말, 각주 없음) 아래 근거 달린 답
                b.append(Block("item", f"문) {q}"))
                answers = [x for x in s.sentences if x.qa == q]
                for x in answers:
                    b += _expanded(deck, x, pages)
                if not answers:
                    b.append(Block("plain", f"{NO_DATA_TEXT} — 회의 전에 답을 준비하세요"))
        elif s.sentences:
            for x in s.sentences:
                b += _expanded(deck, x, pages)
            figs = _figure_blocks(deck, fig_of.get(s.key, []), figures, fig_no)
            fig_no += sum(len(f.images) for f in figs)
            b += figs
        elif s.status == "blocked":
            b.append(Block("plain", "필요한 정보가 개요에 없어 찾지 않았습니다."))
        else:
            b.append(Block("plain", NO_DATA_TEXT))

    if deck.check:
        heading("확인 필요")
        titles = {s.key: s.title for s in deck.sections}
        for c in deck.check:
            where = titles.get(c.section, "")
            text = f"{where}: {c.text}" if where and c.text != where else c.text
            notes = [_ev_note(deck, e) for e in c.evidence_ids if e in deck.evidence]
            b.append(Block("sub", f"- [{c.kind}] {text} — {c.reason}", notes))

    used = deck.used_evidence()
    heading("출처")
    if used:
        for i, e in enumerate(used, 1):
            b.append(Block("small", f"{i}. {_ev_note(deck, e.id, full=True)}"))
    else:
        b.append(Block("plain", "본문에 쓴 근거가 없습니다."))
    _shorten_repeats(b)
    return ExportDoc(title, b)


def _live(deck: Deck, t: Template | None, only: frozenset[str] | None = None) -> list[Block]:
    """외부 자료 묶음. only: 내부 섹션 안에 보일 출처(리콜 목록, P-43), None이면 실시간 구획."""
    if t is None:
        return []
    out = [Block("note", "※ 외부 공개 자료입니다. 내부 자료와 섞어 문장을 만들지 않았고, "
                 "받은 그대로 옮겼습니다(등급·출처·시각 표시).")]  # fmt: skip
    for q in deck.external_queries:
        if not in_place(t, q.source, only):
            continue
        label = CATALOG[q.source].label
        if q.status == "local":
            out.append(Block("note", f"※ 받아 둔 목록에서 고른 낱말 '{q.text}' ({label}, "
                             "밖으로 보내지 않음)"))  # fmt: skip
        elif q.status == "sent":
            gone = " — 보관 기간이 지나 결과를 지움" if q.purged else ""
            if not gone and (f := filtered_note(q)):
                gone = f" — {f}"
            out.append(Block("note", f"※ 외부 검색에 쓴 낱말 '{q.text}' ({label}, "
                             f"보낸 때 {kst(q.sent_at)}){gone}"))  # fmt: skip
    items = [x for x in visible_external(t, deck) if in_place(t, x.source, only)]
    items.sort(key=lambda x: x.published_at, reverse=True)
    items.sort(key=lambda x: x.tier)
    if note := live_age_note(items):
        out.append(Block("note", f"※ {note}"))
    for x in items:
        src = CATALOG[x.source]
        # 등급은 이름만(코드 R3·R4는 사용자에게 낯섦, 2026-12-06 사용자)
        head = f"- [{TIER.get(x.tier, x.tier)}] {as_given(x.title)}"
        age = age_label(x.published_at, x.fetched_at, x.source)[1]
        if age:  # 과거 보도가 지금 상황처럼 읽히지 않게 (P-32 보강)
            head += f" ({age})"
        when = ", ".join(filter(None, [f"게시 {kst(x.published_at)}" if x.published_at else "",
                                       f"수집 {kst(x.fetched_at)}"]))  # fmt: skip
        # '기상청 기상특보 · 기상청'처럼 겹치지 않게
        meta = x.meta if x.meta and x.meta not in src.label else ""
        who = " · ".join(filter(None, [src.label, meta]))
        note = f"{who}, {when}, {x.url}"
        if x.source == "naver_news":  # 약관: 제목·원문 링크만 (P-09)
            # 주는 짧게: '네이버 뉴스, 게시일, 링크' (수집 시각은 위 '보낸 때'에 있음, P-37)
            day = kst(x.published_at)[:12].rstrip()
            note = ", ".join(filter(None, ["네이버 뉴스", f"{day}." if day else "", x.url]))
            out.append(Block("sub", head, [note]))
            continue
        out.append(Block("sub", head, [note]))
        if x.description:
            desc = plain_html(x.description) if x.source == "safety_recall" else x.description
            out.append(Block("plain", as_given(desc)))
    if not items:
        out.append(Block("plain", "덱에 넣은 외부 자료가 없습니다."))
    return out
