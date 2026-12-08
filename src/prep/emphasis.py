"""덱 화면에서 문장 속 핵심을 굵게 — 글자는 바꾸지 않고 굵게 보일 위치(시작·끝)만 낸다.

규칙만 쓴다(LLM 없음 → 덱마다 같은 결과, 시간 들지 않음). 문장당 최대 3군데, 우선순위 순:
1. 숫자+단위 — 피해 규모·금액처럼 회의에서 그대로 인용될 값 (155.8ha, 446백만 원, 366농가)
2. 단계·특보 — 비상 1단계, 호우경보, 경계 단계 + 틀의 `emphasis` 낱말
3. 날짜·시각 — (2026년) 8월 17일 06시
4. 개요의 공개 칸 값(재난 이름·지역·제품) — 섹션마다 처음 한 번만 (모든 문장에 나와 넘치지 않게)

내보내기(한글·PDF)는 문장 전체를 굵게 쓰고 그 아래 원문 발췌를 보통 글씨로 두므로(P-33)
여기를 쓰지 않는다.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

MAX_SPANS = 3
MAX_SHARE = 0.6  # 문장의 이 비율보다 긴 굵게는 하지 않음 (문장 전체가 굵어지면 뜻이 없음)

_NUM = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
# 긴 단위를 앞에('개소'가 '개'로 잘리지 않게), 기간('3개월')은 뺌. 뒤 조사는 됨('366농가에')
_UNIT = (r"(?:\s?(?:조|억|천만|백만|만|천))?\s?(?:원|ha|㏊|%|명|건|농가|가구|세대|개소|곳|"
         r"km|㎞|mm|㎜|cm|m2|m|톤|t|척|채|동|대|개|마리|그루|㎡|평)")  # fmt: skip
QUANTITY = re.compile(rf"(?<![\w.])(?:{_NUM}){_UNIT}(?![A-Za-z0-9월])")
STAGE = re.compile(
    r"(?:비상\s?)?[1-3]\s?단계|(?:관심|주의|경계|심각)\s?단계|"
    r"(?:호우|태풍|대설|한파|폭염|강풍|풍랑|건조|황사|지진해일|폭풍해일)\s?(?:주의보|경보)"
)
WHEN = re.compile(
    r"(?:\d{4}년\s?)?\d{1,2}월\s?\d{1,2}일(?:\s?\d{1,2}시(?:\s?\d{1,2}분)?)?|\d{1,2}시\s?\d{1,2}분"
)


def _hits(pattern: re.Pattern[str], text: str) -> list[tuple[int, int]]:
    return [m.span() for m in pattern.finditer(text)]


def _word_hits(words: Iterable[str], text: str) -> list[tuple[int, int]]:
    out = []
    for w in sorted({w for w in words if len(w) >= 2}, key=len, reverse=True):
        i = text.find(w)
        if i >= 0:
            out.append((i, i + len(w)))
    return out


def strong_spans(
    text: str, terms: Iterable[str] = (), names: Iterable[str] = ()
) -> list[tuple[int, int]]:
    """굵게 보일 위치들 (앞에서부터, 겹치지 않음, 최대 MAX_SPANS).
    terms: 틀 낱말, names: 아직 굵게 하지 않은 칸 값."""
    groups = [
        _hits(QUANTITY, text),
        _hits(STAGE, text) + _word_hits(terms, text),
        _hits(WHEN, text),
        _word_hits(names, text),
    ]
    picked: list[tuple[int, int]] = []
    for g in groups:
        for a, b in sorted(g, key=lambda x: (x[0], -x[1])):  # 같은 자리면 긴 것('단락흔' > '단락')
            if len(picked) >= MAX_SPANS:
                break
            if b - a > len(text) * MAX_SHARE or any(a < y and x < b for x, y in picked):
                continue
            picked.append((a, b))
    return sorted(picked)


class SectionEmphasis:
    """문장들을 차례로 — 칸 값은 처음 나온 문장에서만 굵게 (섹션마다 하나, 핵심 요약 하나)."""

    def __init__(self, terms: Iterable[str], names: Iterable[str]) -> None:
        self.terms = tuple(terms)
        self.left = {n.strip() for n in names if n and len(n.strip()) >= 2}

    def __call__(self, text: str) -> list[list[int]]:
        spans = strong_spans(text, self.terms, self.left)
        for a, b in spans:
            self.left.discard(text[a:b])
        return [[a, b] for a, b in spans]
