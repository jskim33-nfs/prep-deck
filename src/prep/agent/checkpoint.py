"""checkpoint: 갈림·부족·신뢰를 점검해 질문 카드를 만든다 (ARCHITECTURE 4.1, PRD 4.3).

원칙
- 질문은 **답에 따라 덱이 달라질 때만**. 모든 질문에 기본값이 있고,
  기본값은 만들 때 이미 덱에 적용한다
  → 답을 기다리지 않고 덱은 끝까지 나오고, "모두 기본값으로"는 질문을 닫기만 하면 된다.
- 한 번에 최대 `max_questions`(틀, 최대 3)개만 띄운다(중요도 순). 나머지·"묻지 말고 진행"은
  기본값으로 처리해 "확인 필요"에 남긴다(언제든 답할 수 있음).
- 모델은 갈림 후보를 찾기만 하고, 값·이름이 후보 문장에 실제로 있는지는 코드가 확인한다.

종류 (중요도)
- 정보 부족(0: 필수 칸 / 1: 틀의 ask_if_missing 칸 / 2: 칸이 비어 막힌 섹션): 칸을 글로 받는다.
  기본 = 칸 없이 진행. ask_when이 있으면 그 칸이 채워졌을 때만(제품이 있을 때만 모델 묻기).
  ask_if_found가 있으면 그 섹션에서 자료가 나왔을 때만(리콜 자료가 있을 때만 모델 묻기).
- 값 갈림(1): 같은 항목의 숫자가 근거마다 다름. 기본 = 최종보·확정 등 가장 최근, 모르면 모두 표시.
  보고 차수(1보…최종보·확정)로 가장 최근이 하나로 정해지면 카드로 묻지 않고 그 기준으로 정리,
  '확인 필요'에 안내만 남긴다(notice, P-26). 날짜·출처처럼 차수로 안 갈리면 묻는다.
- 대상 갈림(3): 같은 종류의 다른 대상(모델·지역 등, 틀의 ask_if_split 칸)으로 비슷한 비중으로 갈림.
  기본 = 모두 넣고 대상을 밝혀 쓰기. 여러 사례를 모으는 섹션(target_split: false)은 묻지 않는다.
- 신뢰 낮음(4): 등급 정책이 ask인 문장. 기본 = 넣지 않음.
"""

from __future__ import annotations

import logging
import re

from prep.agent.deck import Claim, Deck, DeckSection, Option, Question
from prep.agent.intake import scrub_public
from prep.agent.plan import Plan, make_plan
from prep.agent.research import report_rank, series_key
from prep.models import JsonModel, ModelError
from prep.sources import CATALOG
from prep.templates import Template

log = logging.getLogger(__name__)

ALL = "all"
DEFAULT = "__default__"  # 답으로 오면 "기본값으로 두기"
SPLIT_KINDS = ("값갈림", "대상갈림")
MAX_ANSWER_CHARS = 60
MIN_TARGET_RATIO = 0.5  # 대상 갈림: 작은 묶음이 큰 묶음의 절반 이상일 때만 묻는다
TIER_TEXT = {"R2": "AI 판독(스캔 이미지)·AI 요약", "R4": "언론 보도", "R5": "SNS"}

_SCHEMA = {
    "type": "object",
    "properties": {
        "value_splits": {
            "type": "array",
            "maxItems": 2,
            "items": {
                "type": "object",
                "properties": {
                    "item": {"type": "string"},
                    "values": {
                        "type": "array",
                        "maxItems": 4,
                        "items": {
                            "type": "object",
                            "properties": {
                                "value": {"type": "string"},
                                "basis": {"type": "string"},
                                "claims": {"type": "array", "items": {"type": "string"}},
                            },
                            "required": ["value", "basis", "claims"],
                        },
                    },
                },
                "required": ["item", "values"],
            },
        },
        "target_splits": {
            "type": "array",
            "maxItems": 1,
            "items": {
                "type": "object",
                "properties": {
                    "targets": {
                        "type": "array",
                        "maxItems": 4,
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string"},
                                "claims": {"type": "array", "items": {"type": "string"}},
                            },
                            "required": ["name", "claims"],
                        },
                    }
                },
                "required": ["targets"],
            },
        },
    },
    "required": ["value_splits", "target_splits"],
}


def _flat(s: str) -> str:
    return re.sub(r"[\s,'\"‘’“”]", "", s)


def _nums(s: str) -> set[str]:
    return {n.rstrip(".") for n in re.findall(r"\d[\d.]*", s.replace(",", ""))}


# ───────── 갈림 찾기 ─────────


def _system(split_dim: str) -> str:
    lines = [
        "회의 자료의 한 섹션에 쓸 후보 문장들을 점검한다. 갈림이 없으면 빈 목록이 정답이다.",
        "value_splits: 같은 사건의 같은 항목(예: 이재민 수, 피해 면적)에",
        "  후보마다 다른 숫자가 있을 때만.",
        "- 서로 다른 사건·다른 항목의 숫자는 갈림이 아니다.",
        "- value에는 후보 글자 그대로의 숫자와 단위.",
        "- basis에는 후보에 적힌 기준(1보·최종보·날짜 등, 없으면 빈 문자열).",
    ]
    if split_dim:
        lines += [
            f"target_splits: 후보들이 '{split_dim}'에서 서로 다른 대상",
            "  (예: 다른 모델명·다른 지역)으로 나뉠 때만.",
            "- name은 후보 글자 그대로의 대상 이름. 대상이 하나뿐이면 빈 목록.",
        ]
    else:
        lines.append("target_splits는 항상 빈 목록.")
    lines.append("claims에는 그 값·대상을 담은 후보 번호(C1 등)를 모두 적는다.")
    return "\n".join(lines)


def _valid_claims(refs: object, by_id: dict[str, Claim]) -> list[Claim]:
    if not isinstance(refs, list):
        return []
    return list({r: by_id[r] for r in refs if isinstance(r, str) and r in by_id}.values())


def _basis_rank(basis: str) -> int:
    if "최종" in basis:
        return 1000
    if "확정" in basis:
        return 900
    m = re.search(r"(\d+)\s*보", basis)
    if m:
        return int(m.group(1))
    return -1


def _evidence_of(claims: list[Claim]) -> list[str]:
    out: list[str] = []
    for c in claims:
        out += [e for e in c.evidence_ids if e not in out]
    return out


def _report_titles(deck: Deck, claims: list[Claim]) -> list[str]:
    """후보 근거 중 보고 문서('(2보)'·'(최종보)' 등) 제목."""
    titles = [deck.evidence[e].title for c in claims for e in c.evidence_ids if e in deck.evidence]
    return [t for t in titles if report_rank(t) >= 0]


def _title_basis(deck: Deck, claims: list[Claim]) -> str:
    """근거 문서 제목에서 읽은 가장 늦은 보고 차수 ('최종보'·'확정'·'2보'), 없으면 ''."""
    ranks = [report_rank(t) for t in _report_titles(deck, claims)]
    if not ranks:
        return ""
    best = max(ranks)
    return "최종보" if best == 1000 else "확정" if best == 900 else f"{best}보"


def _same_event(
    deck: Deck, vals: list[tuple[str, str, list[Claim]]]
) -> list[tuple[str, str, list[Claim]]]:
    """다른 사건의 값은 갈림이 아니다: 보고 묶음(series_key)이 다른 값과 하나도 겹치지 않는
    값은 뺀다(그 후보는 덱에 그대로). d02에서 하늬강 사망 2명·1명과 중부권 최종보 3명이 한
    항목으로 묶인 적이 있다. 보고 문서가 아닌 근거만 있는 값은 판단하지 않고 둔다."""
    series = [{series_key(t) for t in _report_titles(deck, cs)} for _, _, cs in vals]
    keep = []
    for i, v in enumerate(vals):
        others = set().union(*(s for j, s in enumerate(series) if j != i))
        if series[i] and others and not series[i] & others:
            continue
        keep.append(v)
    return keep


def _value_question(
    deck: Deck, sec: DeckSection, raw: dict, by_id: dict[str, Claim], history: bool = False
) -> Question | None:
    item = " ".join(str(raw.get("item", "")).split())
    if not 2 <= len(item) <= 30:
        return None
    vals: list[tuple[str, str, list[Claim]]] = []
    seen_nums: set[frozenset[str]] = set()
    used: set[str] = set()
    for v in raw.get("values") or []:
        if not isinstance(v, dict):
            continue
        value = " ".join(str(v.get("value", "")).split())[:30]
        claims = [c for c in _valid_claims(v.get("claims"), by_id) if c.id not in used]
        nums = frozenset(_nums(value))
        # 값의 숫자가 받치는 후보마다 그대로 있어야 (지어낸 값 거름)
        if not nums or not claims or nums in seen_nums:
            continue
        if not all(nums <= _nums(c.text) for c in claims):
            continue
        basis = " ".join(str(v.get("basis", "")).split())[:20]
        titles = " ".join(deck.evidence[e].title for c in claims for e in c.evidence_ids)
        if basis and _flat(basis) not in _flat(" ".join(c.text for c in claims) + titles):
            basis = ""  # 후보·근거 제목에 없는 기준은 버림
        seen_nums.add(nums)
        used |= {c.id for c in claims}
        vals.append((value, basis, claims))
    vals = _same_event(deck, vals)
    if len(vals) < 2:
        return None
    # 기준: 모델이 비워도 근거 문서 제목의 보고 차수('(2보)'·'(최종보)')로 코드가 정한다
    vals = [(v, b or _title_basis(deck, cs), cs) for v, b, cs in vals]
    options = [
        Option(f"v{i + 1}", f"{v} ({b})" if b else v, [c.id for c in cs], _evidence_of(cs))
        for i, (v, b, cs) in enumerate(vals)
    ]
    ranks = [_basis_rank(b) for _, b, _ in vals]
    best = max(ranks)
    # 차수로 정리하려면 모든 값이 보고 차수를 가져야 — 차수 없는 집계(군 단위 등)를 최종보로
    # 덮지 않게(n03: 군 집계 660ha와 사건 전체 최종보 2,140ha)
    ordered = min(ranks) >= 0 and ranks.count(best) == 1
    default = options[ranks.index(best)].key if ordered else ALL
    all_claims = [c for _, _, cs in vals for c in cs]
    options.append(Option(ALL, "모두 넣고 출처별로 표시", [c.id for c in all_claims],
                          _evidence_of(all_claims)))  # fmt: skip
    if ordered and best >= 1:
        # 보고 차수로 설명되는 갈림 → 묻지 않고 가장 최근 보고(최종보) 기준, 안내만 (P-26)
        basis = vals[ranks.index(best)][1]
        prompt = (f"'{item}'은(는) {basis} 기준으로 정리했습니다. "
                  "이전 보고 시점의 값이 필요하시면 '답하기'로 골라 주세요.")  # fmt: skip
        return Question("", "값갈림", sec.key, prompt, options, default, 1, status="defaulted",
                        item=item, affects=[sec.key], notice=True)  # fmt: skip
    if history:
        # 지난 사건 섹션은 참고 수치 — 어느 값을 골라도 이번 회의 결정이 달라지지 않으므로
        # 묻지 않고 출처별로 모두 넣고 안내만 (P-29)
        prompt = (f"'{item}'은(는) 자료마다 값이 달라 출처별로 모두 넣었습니다. "
                  "한 기준만 필요하시면 '답하기'로 골라 주세요.")  # fmt: skip
        return Question("", "값갈림", sec.key, prompt, options, ALL, 1, status="defaulted",
                        item=item, affects=[sec.key], notice=True)  # fmt: skip
    prompt = f"'{item}' 값이 자료마다 다릅니다. 어느 기준으로 정리할까요?"
    return Question("", "값갈림", sec.key, prompt,
                    options, default, 1, item=item, affects=[sec.key])  # fmt: skip


# 시군구까지인 지역 칸에서 읍·면·동·리로만 갈린 대상은 묻지 않는다 — 가람 국가산단 예시에서
# '윤슬동, 미르동 …'이 지역 갈림 카드로 떴다 (P-32)
# 앞 두 글자 이상 — 태풍 '누리'의 '리'를 마을 이름으로 잘못 읽어 대상 갈림을 버린 적 있음(평가 d01)
_SUB_PLACE = re.compile(r"(?<![가-힣])[가-힣]{2,6}(?:읍|면|동|리)(?![가-힣])")
_DISTRICT = re.compile(r"[가-힣]{1,8}(?:시|군|구|도)(?![가-힣])")


def _below_district(name: str) -> bool:
    return bool(_SUB_PLACE.search(name)) and not _DISTRICT.search(name)


def _target_question(
    sec: DeckSection, raw: dict, by_id: dict[str, Claim], dim: str
) -> Question | None:
    targets: list[tuple[str, list[Claim]]] = []
    used: set[str] = set()
    for tr in raw.get("targets") or []:
        if not isinstance(tr, dict):
            continue
        name = " ".join(str(tr.get("name", "")).split())[:30]
        claims = [c for c in _valid_claims(tr.get("claims"), by_id) if c.id not in used]
        if len(_flat(name)) < 2 or not claims:
            continue
        if "시군구" in dim and _below_district(name):
            continue
        if not any(_flat(name) in _flat(c.text) for c in claims):
            continue  # 대상 이름이 후보에 없음
        if any(_flat(name) == _flat(n) for n, _ in targets):
            continue
        used |= {c.id for c in claims}
        targets.append((name, claims))
    if len(targets) < 2:
        return None
    sizes = [len(cs) for _, cs in targets]
    if min(sizes) / max(sizes) < MIN_TARGET_RATIO:
        return None  # 한쪽이 대부분 → 묻지 않고 모두 넣음(대상을 밝혀 씀)
    options = [Option(f"t{i + 1}", n, [c.id for c in cs], _evidence_of(cs))
               for i, (n, cs) in enumerate(targets)]  # fmt: skip
    all_claims = [c for _, cs in targets for c in cs]
    options.append(Option(ALL, "모두 넣고 대상을 밝혀 쓰기", [c.id for c in all_claims],
                          _evidence_of(all_claims)))  # fmt: skip
    names = "·".join(n for n, _ in targets)
    return Question("", "대상갈림", sec.key,
                    f"자료가 서로 다른 {dim}({names})으로 나뉩니다. 어느 쪽으로 정리할까요?",
                    options, ALL, 3, item=dim, affects=[sec.key])  # fmt: skip


def _section_splits(t: Template, deck: Deck, sec: DeckSection, model: JsonModel) -> list[Question]:
    claims = [c for c in sec.claims if c.id not in sec.excluded]
    if len(claims) < 2:
        return []
    split_slots = [s.label for s in t.slots if s.ask_if_split]
    dim = "·".join(split_slots) if t.section(sec.key).target_split and split_slots else ""
    user = "\n".join([f"섹션: {sec.title}", "후보 문장:", *(f"{c.id}: {c.text}" for c in claims)])
    try:
        out = model.generate_json(_system(dim), user, _SCHEMA)
    except ModelError:
        log.info("checkpoint %s 모델 실패 → 질문 없음", sec.key)
        return []
    by_id = {c.id: c for c in claims}
    qs: list[Question] = []
    items: set[str] = set()
    for raw in out.get("value_splits") or []:
        history = t.section(sec.key).history
        q = _value_question(deck, sec, raw, by_id, history) if isinstance(raw, dict) else None
        if q and q.item not in items:
            items.add(q.item)
            qs.append(q)
    for raw in (out.get("target_splits") or []) if dim else []:
        q = _target_question(sec, raw, by_id, dim) if isinstance(raw, dict) else None
        if q:
            qs.append(q)
            break
    return qs


def _gate_open(t: Template, deck: Deck, key: str) -> bool:
    """ask_when 칸이 채워졌고(ask_when_terms가 있으면 그 낱말이 든 값) 묻는다."""
    sl = t.slot(key)
    if not sl.ask_when:
        return True
    v = deck.slots.get(sl.ask_when, "")
    return bool(v) and (not sl.ask_when_terms or any(w in v for w in sl.ask_when_terms))


def _slot_questions(t: Template, deck: Deck, plan: Plan | None) -> list[Question]:
    asked = {q.slot for q in deck.questions if q.kind == "부족"}
    blocked = {k for s in deck.sections for k in s.blocked_by}
    wanted = [sl.key for sl in t.slots if sl.ask_if_missing and not deck.slots.get(sl.key)]
    keys = [k for k in [*deck.missing_required, *wanted, *sorted(blocked)] if k not in asked]
    # 막힌 칸이라도 ask_when 조건이 안 맞으면 묻지 않는다(제품을 모르는데 모델부터 묻지 않게,
    # 차량이 아닌데 차종을 묻지 않게)
    keys = [k for k in keys if _gate_open(t, deck, k)]
    # ask_if_found: 그 섹션에서 자료가 나왔을 때만
    found = {sec.key for sec in deck.sections if sec.claims}
    keys = [k for k in keys if not t.slot(k).ask_if_found or t.slot(k).ask_if_found in found]
    out: list[Question] = []
    for key in dict.fromkeys(keys):
        affects = [s.key for s in t.sections if s.kind == "internal"
                   and any("{" + key + "}" in q for q in s.queries)]  # fmt: skip
        if not affects:
            continue  # 답해도 덱이 달라지지 않음 → 묻지 않는다
        slot = t.slot(key)
        if slot.choices:  # 선택형: 선택지 key = 칸 값. '모름'은 화면이 기본값 답으로 붙인다
            options = [Option(c.key, c.label) for c in slot.choices]
            prompt = f"{slot.label}을(를) 골라 주세요."
        else:
            options = [Option("", "모름 — 그 정보 없이 정리")]
            hint = f" ({slot.hint})" if slot.hint else ""
            prompt = f"{slot.label}을(를) 알려 주세요.{hint}"
        out.append(Question(
            "", "부족", "", prompt, options, "",
            0 if slot.required else 1 if slot.ask_if_missing else 2,
            slot=key, item=slot.label, affects=affects,
        ))  # fmt: skip
    return out


def _excluded_by(deck: Deck, sec_key: str) -> list[str]:
    """섹션의 값·대상 질문 답(또는 기본값)으로 빠지는 후보."""
    out: list[str] = []
    for q in deck.questions:
        if q.section != sec_key or q.kind not in ("값갈림", "대상갈림"):
            continue
        ans = q.answer if q.answer is not None else q.default
        if ans == ALL:
            continue
        keep = next((o for o in q.options if o.key == ans), None)
        if keep is None:
            continue
        for o in q.options:
            if o.key not in (ans, ALL):
                out += [c for c in o.claims if c not in keep.claims and c not in out]
    return out


def assign_status(t: Template, deck: Deck) -> None:
    """띄울 질문 고르기: 묻는 모드면 중요도 순 max_questions개만 open, 나머지는 defaulted."""
    waiting = [q for q in deck.questions if q.status == "open" and not q.same_as]
    waiting.sort(key=lambda q: (q.priority, int(q.id[1:])))
    limit = t.max_questions if deck.ask else 0
    for i, q in enumerate(waiting):
        if i >= limit:
            q.status = "defaulted"
    _sync_linked(deck)


def _sync_linked(deck: Deck) -> None:
    """같은 갈림 질문(same_as)은 원래 질문의 답·상태를 따른다 (선택지 순서가 같음)."""
    for q in deck.questions:
        src = deck.question(q.same_as) if q.same_as else None
        if src is not None:
            q.answer, q.status = src.answer, src.status


def _same_split(a: Question, b: Question) -> bool:
    return (a.kind == b.kind and a.kind in SPLIT_KINDS and a.item == b.item
            and [o.label for o in a.options] == [o.label for o in b.options])  # fmt: skip


def add_questions(deck: Deck, qs: list[Question]) -> None:
    n = max((int(q.id[1:]) for q in deck.questions), default=0)
    for q in qs:
        n += 1
        q.id = f"Q{n}"
        q.answer = q.default  # 기본값은 바로 적용
        # 다른 섹션에서 똑같이 갈린 질문은 한 번만 묻는다
        src = next((o for o in deck.questions if not o.same_as and _same_split(o, q)), None)
        if src is not None:
            q.same_as = src.id
            src.affects += [k for k in q.affects if k not in src.affects]
        deck.questions.append(q)


def _drop_redundant_notices(deck: Deck, new: list[Question]) -> list[Question]:
    """지난 사건 섹션의 '출처별로 모두 넣음' 안내(P-29)는, 같은 항목을 다른 섹션에서 카드로
    묻고 있으면 뺀다 — 같은 항목 이름이 질문과 안내로 두 번 보이던 것(새솔도 '고립 마을 수')."""
    asked = {_flat(q.item) for q in [*deck.questions, *new]
             if q.kind == "값갈림" and not q.notice and q.item}  # fmt: skip
    return [q for q in new
            if not (q.notice and q.default == ALL and _flat(q.item) in asked)]  # fmt: skip


def run_checkpoint(t: Template, deck: Deck, plan: Plan | None, model: JsonModel | None) -> int:
    """아직 점검하지 않은 섹션을 점검해 질문을 더하고 기본값을 적용한다. 더한 질문 수."""
    new = _slot_questions(t, deck, plan)
    for sec in deck.sections:
        if sec.kind != "internal" or sec.checked:
            continue
        if model is not None:
            new += _section_splits(t, deck, sec, model)
        sec.checked = True
    new = _drop_redundant_notices(deck, new)
    add_questions(deck, new)
    for sec in deck.sections:
        sec.excluded = _excluded_by(deck, sec.key)
    assign_status(t, deck)
    log.info("checkpoint 질문 %d (전체 %d, 띄움 %d)", len(new), len(deck.questions),
             sum(1 for q in deck.questions if q.status == "open"))  # fmt: skip
    return len(new)


def trust_questions(t: Template, deck: Deck, held: dict[str, int]) -> int:
    """검증 단계에서 등급 정책 ask로 보류된 문장 → 등급마다 질문 하나 (기본: 넣지 않음)."""
    have = {q.item for q in deck.questions if q.kind == "신뢰"}
    new = [
        Question(
            "",
            "신뢰",
            "",
            f"{n}문장이 {TIER_TEXT.get(tier, tier)} 자료에만 기대고 있습니다. 덱에 넣을까요?",
            [Option("include", "표시해서 넣기"), Option("exclude", "넣지 않기")],
            "exclude",
            4,
            item=tier,
        )  # fmt: skip
        for tier, n in sorted(held.items())
        if n and tier not in have and tier not in deck.tier_answers
    ]
    add_questions(deck, new)
    assign_status(t, deck)
    return len(new)


# ───────── 답 반영 ─────────


class AnswerError(ValueError):
    pass


def apply_answers(
    t: Template, deck: Deck, plan: Plan | None, answers: dict[str, str], model: JsonModel | None
) -> tuple[str | None, Plan | None]:
    """사용자 답을 덱에 반영한다. (다시 시작할 단계 또는 None, 새 계획). 잘못된 답은 건너뜀."""
    restart: list[str] = []
    for qid, raw in answers.items():
        q = deck.question(qid)
        if q is None or q.same_as or not isinstance(raw, str):
            continue
        status = "answered"
        if raw == DEFAULT:  # "모두 기본값으로" — 기본값 그대로, 확인 필요에 남김
            raw, status = q.default, "defaulted"
        moved = (q.status == "defaulted") != (status == "defaulted")  # 확인 필요 목록이 바뀜
        if q.kind == "부족":
            slot = t.slot(q.slot)
            value = " ".join(raw.split())[:MAX_ANSWER_CHARS]
            answer = value
            if slot.choices and value:  # 선택형: 답은 선택지 key, 칸에는 그 선택지 값('' 가능)
                pick = next((c for c in slot.choices if c.key == value), None)
                if pick is None:
                    continue
                value = pick.value
            elif slot.public:
                value = answer = scrub_public(value, region=q.slot == "region")
            q.answer, q.status = answer, status if answer or status == "defaulted" else "answered"
            if value and value != deck.slots.get(q.slot):
                deck.slots[q.slot] = value
                deck.missing_required = [k for k in deck.missing_required if k != q.slot]
                plan = _replan(t, deck, plan, q.affects, model)
                restart.append("research")
            elif moved:
                restart.append("compose")
            continue
        if raw not in {o.key for o in q.options}:
            continue
        changed = raw != q.answer
        q.answer, q.status = raw, status
        if q.kind == "외부":  # 외부 검색어 보내기 허락 — 허락이 곧 그 등급 포함
            tier = CATALOG[q.item].tier
            deck.tier_answers[tier] = "include" if raw == "send" else "exclude"
            for eq in deck.external_queries:
                if eq.source == q.item and eq.status != "sent":
                    eq.status = "declined" if status == "answered" and raw != "send" else "pending"
            if changed and raw == "send":
                restart.append("external")
            continue
        if q.kind == "신뢰" and changed:
            deck.tier_answers[q.item] = raw
        if q.affects == ["live"]:
            continue  # 실시간 구획은 화면이 정책대로 고른다 → 다시 만들 것 없음
        if changed or moved:
            restart.append("compose")
    _sync_linked(deck)
    for sec in deck.sections:
        sec.excluded = _excluded_by(deck, sec.key)
    order = ["research", "external", "compose"]
    stage = min(restart, key=order.index) if restart else None
    log.info("답 %d개 반영 → %s", len(answers), stage or "다시 만들 것 없음")
    return stage, plan


def _replan(
    t: Template, deck: Deck, plan: Plan | None, affects: list[str], model: JsonModel | None
) -> Plan:
    """칸이 채워진 섹션만 새 계획으로 바꾸고, 그 섹션의 조사 결과·질문을 지운다."""
    fresh = make_plan(t, deck.overview, deck.slots, model)
    if plan is None:
        plan = fresh
    else:
        new_by_key = {s.key: s for s in fresh.sections}
        plan.sections = [new_by_key[s.key] if s.key in affects else s for s in plan.sections]
    deck.sections = [s for s in deck.sections if s.key not in affects]
    # 지운 섹션의 후보 번호를 가리키던 값·대상 질문은 의미가 없어짐
    deck.questions = [q for q in deck.questions
                      if not (q.section in affects and q.kind in SPLIT_KINDS)]  # fmt: skip
    ids = {q.id for q in deck.questions}
    for q in deck.questions:
        if q.same_as and q.same_as not in ids:  # 원래 질문이 지워지면 혼자 선다
            q.same_as = ""
    return plan
