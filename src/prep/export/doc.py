"""덱 → 내보내기 문서 (기관 보고서 서식, 출처는 각주) — PRD 4.5, 완료 기준 10.

순수 함수: 덱·틀만 받아 문단 목록을 만든다. 실제 HWP·PDF는 `export.hwp`가 그린다.

- 문장마다 그 근거를 각주로 (문서 이름·쪽·샅샅 서버). 내부 주소(URL)는 넣지 않는다 —
  받는 유관기관은 샅샅에 들어올 수 없고, 내부 호스트 이름을 문서에 남기지 않기 위해.
- 실시간(외부) 구획: 등급 정책상 보이는 것만(화면과 같음). 네이버 뉴스는 **제목·원문 링크만**(P-09),
  공공 자료는 받은 본문 그대로 + 각주(기관·게시·수집 시각·링크).
- 외부 자료 제목의 강조 태그·글자 참조는 그릴 때만 푼다(내용을 고치지 않음).
- 확인 필요·결정 기록·출처 목록까지 화면과 같은 순서.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Literal

from prep.agent.deck import NO_DATA_TEXT, Deck, Sentence
from prep.agent.external import visible_external
from prep.sources import CATALOG
from prep.templates import QA_KEY, Template

KST = timezone(timedelta(hours=9))
ROMAN = ["Ⅰ", "Ⅱ", "Ⅲ", "Ⅳ", "Ⅴ", "Ⅵ", "Ⅶ", "Ⅷ", "Ⅸ", "Ⅹ", "Ⅺ", "Ⅻ"]
SERVER = {"fire": "화재 샅샅", "admin": "행정 샅샅"}
TIER = {"R3": "공공 공식", "R4": "언론", "R5": "SNS"}
BlockKind = Literal["title", "meta", "heading", "item", "sub", "note", "plain"]


@dataclass
class Block:
    kind: BlockKind
    text: str
    notes: list[str] = field(default_factory=list)  # 이 문단 끝에 붙일 각주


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


def _ev_note(deck: Deck, eid: str) -> str:
    e = deck.evidence[eid]
    ai = " (AI 판독)" if e.ai_read else ""
    return f"{e.title or '(제목 없음)'} {e.page_no}쪽 · {SERVER.get(e.server, e.server)}{ai}"


def _sentence(deck: Deck, x: Sentence, marker: str, source: str = "") -> Block:
    mark = " (AI 판독 — 원본 확인)" if x.marked else ""
    mark += f" [{source}]" if source else ""
    notes = [_ev_note(deck, e) for e in x.evidence_ids if e in deck.evidence]
    return Block("item" if marker == "□" else "sub", f"{marker} {x.text}{mark}", notes)


def build_export(deck: Deck, t: Template | None, *, created_at: str = "") -> ExportDoc:
    b: list[Block] = []
    b.append(Block("title", deck.overview))
    made = kst(created_at)
    b.append(Block("meta", f"{deck.title} · 작성 {made}" if made else deck.title))
    b.append(Block("meta", "PREP 자동 작성 — 모든 문장에 근거를 각주로 달았습니다. "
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
            label = (
                q.answer
                if q.kind == "부족"
                else next((o.label for o in q.options if o.key == q.answer), "")
            )
            b.append(Block("note", f"※ {q.item}: {label or '그 정보 없이'} 기준으로 정리함 ({by})"))

    heading("핵심 요약")
    by_id = {x.id: x for x in deck.all_sentences}
    summary = [by_id[i] for i in deck.summary if i in by_id]
    if summary:
        titles = {s.key: s.title for s in deck.sections}
        b += [_sentence(deck, x, "□", titles.get(x.section, "")) for x in summary]
    else:
        b.append(Block("plain", "요약할 문장이 없습니다. 확인 필요를 보세요."))
    history("")

    for s in deck.sections:
        heading(s.title)
        history(s.key)
        if s.kind == "live":
            b += _live(deck, t)
        elif s.key == QA_KEY and s.status != "blocked" and s.queries:
            for q in s.queries:  # 질문(묻는 말, 각주 없음) 아래 근거 달린 답
                b.append(Block("item", f"문) {q}"))
                answers = [x for x in s.sentences if x.qa == q]
                b += [_sentence(deck, x, "○") for x in answers]
                if not answers:
                    b.append(Block("plain", f"{NO_DATA_TEXT} — 회의 전에 답을 준비하세요"))
        elif s.sentences:
            b += [_sentence(deck, x, "○") for x in s.sentences]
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
            b.append(Block("plain", f"{i}. {_ev_note(deck, e.id)}"))
    else:
        b.append(Block("plain", "본문에 쓴 근거가 없습니다."))
    return ExportDoc(deck.overview, b)


def _live(deck: Deck, t: Template | None) -> list[Block]:
    if t is None:
        return []
    out = [Block("note", "※ 외부 공개 자료입니다. 내부 자료와 섞어 문장을 만들지 않았고, "
                 "받은 그대로 옮겼습니다(등급·출처·시각 표시).")]  # fmt: skip
    for q in deck.external_queries:
        label = CATALOG[q.source].label
        if q.status == "local":
            out.append(Block("note", f"※ 받아 둔 목록에서 고른 낱말 '{q.text}' ({label}, "
                             "밖으로 보내지 않음)"))  # fmt: skip
        elif q.status == "sent":
            gone = " — 보관 기간이 지나 결과를 지움" if q.purged else ""
            out.append(Block("note", f"※ 외부 검색에 쓴 낱말 '{q.text}' ({label}, "
                             f"보낸 때 {kst(q.sent_at)}){gone}"))  # fmt: skip
    items = sorted(visible_external(t, deck), key=lambda x: x.published_at, reverse=True)
    items.sort(key=lambda x: x.tier)
    for x in items:
        src = CATALOG[x.source]
        head = f"- [{x.tier} {TIER.get(x.tier, '')}] {as_given(x.title)}"
        when = ", ".join(filter(None, [f"게시 {kst(x.published_at)}" if x.published_at else "",
                                       f"수집 {kst(x.fetched_at)}"]))  # fmt: skip
        # '기상청 기상특보 · 기상청'처럼 겹치지 않게
        meta = x.meta if x.meta and x.meta not in src.label else ""
        who = " · ".join(filter(None, [src.label, meta]))
        note = f"{who}, {when}, {x.url}"
        if x.source == "naver_news":  # 약관: 제목·원문 링크만 (P-09)
            out.append(Block("sub", head, [note]))
            continue
        out.append(Block("sub", head, [note]))
        if x.description:
            out.append(Block("plain", as_given(x.description)))
    if not items:
        out.append(Block("plain", "덱에 넣은 외부 자료가 없습니다."))
    return out
