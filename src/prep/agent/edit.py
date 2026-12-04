"""덱 다듬기 (PRD 4.5 P1): 섹션 하나만 다시 만들기 · 문장 빼기·되돌리기 · 순서 바꾸기.

- 다시 만들기는 질문 답과 같은 길로 일꾼에게 간다: 답 대기열에 `REBUILD + 섹션 key`를 넣고,
  일꾼이 `rebuild`로 그 섹션의 계획·조사 결과·갈림 질문을 지운 뒤 조사 단계부터 다시.
- 빼기·순서는 문장 글(띄어쓰기 뺀) 기준으로 덱에 적어 둔다 → 질문 답·다시 만들기로 문장을 새로
  쓰더라도 같은 글이면 계속 빠지고 순서도 따른다(`apply_edits`, 검증 단계 끝에 매번).
  글이 달라진 새 문장은 사용자가 아직 보지 않은 것이라 그대로 둔다.
- 사용자가 뺀 문장은 '확인 필요'로 가지 않는다(사람의 판단). 섹션 끝 '뺀 문장 — 되돌리기'로만.
"""

from __future__ import annotations

import logging
import re

from prep.agent.checkpoint import _replan
from prep.agent.deck import Deck, Sentence
from prep.agent.plan import Plan
from prep.models import JsonModel
from prep.templates import Template

log = logging.getLogger(__name__)

REBUILD = "__rebuild__:"  # 답 대기열에서 '이 섹션 다시 만들기'를 뜻하는 질문 id 앞머리


class EditError(ValueError):
    pass


def text_key(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _num(sid: str) -> int:
    tail = sid.rsplit("-", 1)[-1]
    return int(tail) if tail.isdigit() else 0


def editable(t: Template | None, key: str) -> bool:
    return t is not None and any(s.key == key and s.kind == "internal" for s in t.sections)


def rebuild(
    t: Template, deck: Deck, plan: Plan | None, key: str, model: JsonModel | None
) -> tuple[str | None, Plan | None]:
    """섹션 하나 다시: 새 계획(모델 보강 포함)·조사 결과·그 섹션 갈림 질문을 지우고 조사부터."""
    if not editable(t, key):
        return None, plan
    plan = _replan(t, deck, plan, [key], model)
    log.info("섹션 다시 만들기 %s", key)
    return "research", plan


def apply_edits(deck: Deck) -> None:
    """적어 둔 빼기·순서를 지금 문장에 적용한다 (검증 끝·편집 직후)."""
    keep_removed: list[Sentence] = []
    for s in deck.sections:
        rm = set(deck.removed.get(s.key, []))
        if rm:
            out = [x for x in s.sentences if text_key(x.text) in rm]
            s.sentences = [x for x in s.sentences if text_key(x.text) not in rm]
            old = [x for x in deck.removed_sentences
                   if x.section == s.key and text_key(x.text) in rm]  # fmt: skip
            have = {text_key(x.text) for x in out}
            keep_removed += out + [x for x in old if text_key(x.text) not in have]
        order = deck.order.get(s.key)
        if order:
            pos = {k: i for i, k in enumerate(order)}
            s.sentences.sort(key=lambda x: pos.get(text_key(x.text), len(pos)))  # 새 문장은 끝
    deck.removed_sentences = keep_removed
    live = {x.id for x in deck.all_sentences}
    deck.summary = [i for i in deck.summary if i in live]


def edit_section(
    deck: Deck,
    t: Template | None,
    key: str,
    *,
    remove: list[str] | None = None,
    order: list[str] | None = None,
    restore: bool = False,
) -> None:
    """remove: 뺄 문장 id · order: 섹션의 문장 id 전부를 새 순서로 ·
    restore: 뺀 문장 모두 되돌리기."""
    if not editable(t, key):
        raise EditError("다듬을 수 없는 섹션입니다.")
    sec = deck.section(key)
    if restore:
        back = [x for x in deck.removed_sentences if x.section == key]
        deck.removed.pop(key, None)
        deck.removed_sentences = [x for x in deck.removed_sentences if x.section != key]
        sec.sentences = sorted(sec.sentences + back, key=lambda x: _num(x.id))
        if key in deck.order:  # 순서에 있던 문장은 제자리로, 처음 보는 문장은 끝에
            have = set(deck.order[key])
            deck.order[key] += [k for x in back if (k := text_key(x.text)) not in have]
    if remove:
        ids = {x.id: x for x in sec.sentences}
        bad = [i for i in remove if i not in ids]
        if bad:
            raise EditError("섹션에 없는 문장입니다.")
        keys = deck.removed.setdefault(key, [])
        keys += [text_key(ids[i].text) for i in remove if text_key(ids[i].text) not in keys]
    if order is not None:
        ids = {x.id: x for x in sec.sentences}
        if sorted(order) != sorted(ids):
            raise EditError("순서에는 섹션의 문장이 모두 한 번씩 있어야 합니다.")
        deck.order[key] = [text_key(ids[i].text) for i in order]
    apply_edits(deck)
