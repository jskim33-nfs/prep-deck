"""intake: 사건 개요에서 틀의 정보 칸 채우기 (ARCHITECTURE 4절).

LLM이 칸을 뽑고, 코드가 검사한다.
- **개요에 없는 값은 버린다**: 값의 낱말이 개요 글자 안에 그대로 있어야 한다(지어내기 방지).
- 공개 칸(public)에서는 개인정보 패턴(전화·주민·차량번호, 번지·동호수)을 지우고,
  지역 칸은 시군구까지만 남긴다(읍·면·동·리·도로명 지움). 외부 질의어는 나중에 sources/query.py가
  이 공개 칸만 재료로 다시 검사한다 — 여기는 1차 거름.
- 빈 필수 칸은 표시만 한다(질문 여부는 점검 단계가 정함). 모델이 실패해도 빈 칸으로 진행한다.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from prep.models import JsonModel, ModelError
from prep.templates import Template

log = logging.getLogger(__name__)

MAX_OVERVIEW_CHARS = 1000
MAX_SLOT_CHARS = 60

# 개인정보·주소 패턴 (공개 칸에서 지움)
_PHONE = re.compile(r"(?:\+?82[-\s]?0?|0)\d{1,2}[-\s.]?\d{3,4}[-\s.]?\d{4}")
_RRN = re.compile(r"\d{6}\s?-\s?[1-4]\d{6}")
_CAR = re.compile(r"\d{2,3}\s?[가-힣]\s?\d{4}")
_ADDR_NUM = re.compile(r"\S*\d+\s*(?:-\s*\d+)?\s*(?:번지|호|층|동(?=\s|$)|번길|길|로)\S*")
_DIGIT_DASH = re.compile(r"\d+\s*-\s*\d+")
# 지역 칸: 시군구 아래 단위(읍·면·동·리, 도로명) 낱말 지움
_SUB_DISTRICT = re.compile(r"^[가-힣0-9]+(?:읍|면|동|리|가|로|길)$")
_DISTRICT_OK = re.compile(r"^[가-힣]+(?:특별시|광역시|특별자치시|특별자치도|도|시|군|구)$")
_PLACE_SUFFIX = "도시군구"


@dataclass
class IntakeResult:
    slots: dict[str, str]  # 칸 key → 값 (없으면 "")
    missing_required: list[str]  # 비어 있는 필수 칸
    dropped: dict[str, str] = field(default_factory=dict)  # key → 버린 이유 (값은 남기지 않음)
    model_ok: bool = True


def _norm(s: str) -> str:
    return re.sub(r"[\s'\"‘’“”·,.()\[\]]", "", s)


def grounded(value: str, overview: str) -> bool:
    """값의 낱말(2글자 이상)이 모두 개요에 그대로 있는가 (띄어쓰기·따옴표 무시)."""
    ov = _norm(overview)
    words = [w for w in re.split(r"\s+", value.strip()) if w]
    if not words:
        return False
    for w in words:
        n = _norm(w)
        if len(n) < 2:
            continue
        if n not in ov:
            return False
    return True


def inside_place_name(value: str, overview: str) -> bool:
    """값의 낱말이 개요에서 지명 앞부분으로만 나오는가 ('누리도'의 '누리' → 재난 이름 아님)."""
    for w in value.split():
        n = _norm(w)
        if len(n) < 2:
            continue
        hits = [m.end() for m in re.finditer(re.escape(n), overview)]
        if hits and all(e < len(overview) and overview[e] in _PLACE_SUFFIX for e in hits):
            return True
    return False


def scrub_public(value: str, *, region: bool = False) -> str:
    """공개 칸 값에서 개인정보·세부 주소를 지운다."""
    v = _RRN.sub(" ", value)
    v = _PHONE.sub(" ", v)
    v = _ADDR_NUM.sub(" ", v)  # 차량번호보다 먼저 ("102동 1503호"가 차량번호로 잘못 잡히지 않게)
    v = _CAR.sub(" ", v)
    v = _DIGIT_DASH.sub(" ", v)
    words = v.split()
    if region:
        words = [w for w in words if _DISTRICT_OK.match(w) or not _SUB_DISTRICT.match(w)]
        words = [w for w in words if not any(ch.isdigit() for ch in w)]
    return " ".join(words).strip()


def _schema(t: Template) -> dict:
    return {
        "type": "object",
        "properties": {s.key: {"type": "string"} for s in t.slots if not s.choices},
        "required": [s.key for s in t.slots if not s.choices],
    }


def _prompt(t: Template) -> str:
    lines = [
        f"회의 종류: {t.title}",
        "사건 개요에서 아래 정보 칸을 채운다. 규칙:",
        "- 개요에 **적힌 낱말 그대로** 옮긴다. 개요에 없으면 빈 문자열.",
        "- 추측·일반 지식으로 채우지 않는다.",
        "- 사람 이름·전화번호·번지·동호수는 어느 칸에도 넣지 않는다.",
        "- 지역은 광역·시군구까지만 (읍·면·동·도로명 빼기). 예: '한빛도 솔뫼군'.",
        "  시군구가 없으면 개요에 적힌 지역 이름(산단·항만 등) 그대로.",
        "- 종류 칸은 개요의 말 그대로 (분류 이름으로 바꾸지 않는다).",
        "- 지명(○○도·○○시·○○군)의 일부를 이름 칸에 쓰지 않는다.",
        "칸:",
    ]
    for s in t.slots:
        if not s.choices:  # 선택형 칸은 코드가 개요 낱말로 채운다
            lines.append(f"- {s.key}: {s.label}" + (f" — {s.hint}" if s.hint else ""))
    return "\n".join(lines)


def extract_slots(t: Template, overview: str, model: JsonModel | None) -> IntakeResult:
    overview = overview.strip()[:MAX_OVERVIEW_CHARS]
    raw: dict = {}
    model_ok = True
    if model is not None and overview:
        try:
            raw = model.generate_json(_prompt(t), f"사건 개요:\n{overview}", _schema(t))
        except ModelError:
            model_ok = False
            log.info("intake 모델 실패 → 빈 칸으로 진행")
    else:
        model_ok = model is not None
    slots: dict[str, str] = {}
    dropped: dict[str, str] = {}
    for s in t.slots:
        if s.choices:  # 선택형: 개요에 선택지 낱말이 하나로 정해질 때만 (모델 추측 없음)
            c = s.choice_for(overview)
            slots[s.key] = c.value if c else ""
            continue
        v = raw.get(s.key, "")
        v = " ".join(v.split())[:MAX_SLOT_CHARS] if isinstance(v, str) else ""
        if v and not grounded(v, overview):
            dropped[s.key] = "개요에 없는 값"
            v = ""
        if v and s.key != "region" and inside_place_name(v, overview):
            dropped[s.key] = "지명의 일부"
            v = ""
        if v and s.public:
            cleaned = scrub_public(v, region=s.key == "region")
            if cleaned != v:
                dropped[s.key] = "개인정보·세부 주소 지움" if cleaned else "개인정보·세부 주소"
            v = cleaned
        slots[s.key] = v
    missing = [s.key for s in t.slots if s.required and not slots[s.key]]
    filled = sum(1 for v in slots.values() if v)
    log.info(
        "intake 칸 %d/%d 채움, 필수 빈 칸 %d, 버림 %d",
        filled,
        len(slots),
        len(missing),
        len(dropped),
    )
    return IntakeResult(slots, missing, dropped, model_ok)
