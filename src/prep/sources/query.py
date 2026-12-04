"""외부 질의어 만들기 — 외부로 나가는 낱말은 여기서만 만든다 (ARCHITECTURE 6절, SECURITY 4절).

- 재료는 틀의 `news_query`와 개요에서 뽑은 **공개 칸**(public) 값뿐. 함수가 받는 것은 틀과 칸 값
  사전뿐이라 샅샅 결과(문장·문서 이름)·개요 원문은 들어올 길이 없다.
- 칸 값은 다시 한 번 개인정보 패턴(전화·주민·차량번호, 번지·동호수)을 지우고, 지역은 시군구까지만.
- 칸이 하나도 채워지지 않으면 보내지 않는다(틀의 고정 낱말만으로는 이 사건 검색이 아님).
"""

from __future__ import annotations

import string
from collections.abc import Mapping

from prep.agent.intake import scrub_public
from prep.templates import Template

MAX_QUERY_CHARS = 60


def build_query(t: Template, slots: Mapping[str, str]) -> str | None:
    if not t.news_query or t.external_query == "off":
        return None
    public = set(t.public_slot_keys)
    filled = 0
    words: list[str] = []
    for literal, field, _, _ in string.Formatter().parse(t.news_query):
        words += literal.split()
        if field is None:
            continue
        if field not in public:  # 틀 검사에서 막지만 한 번 더
            return None
        raw = slots.get(field, "")
        value = scrub_public(raw, region=field == "region") if isinstance(raw, str) else ""
        if value:
            filled += 1
            words += value.split()
    if not filled:
        return None
    out: list[str] = []
    for w in words:  # 같은 낱말 반복 제거 ("태풍 … 태풍")
        if w not in out:
            out.append(w)
    q = " ".join(out)
    while len(q) > MAX_QUERY_CHARS and " " in q:
        q = q.rsplit(" ", 1)[0]
    return q[:MAX_QUERY_CHARS] or None
