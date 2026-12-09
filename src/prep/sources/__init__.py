"""외부 실시간 자료 커넥터(허용 목록만): 질의형(뉴스 검색)·주기 수집형.

외부 질의어는 query.py 한 곳에서만 만든다.
출처마다 방식·등급·약관 조건은 docs/SOURCES.md (조사 2026-12-04).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Mode = Literal["query", "collect"]  # 질의형(사건 낱말이 나감) / 주기 수집형(정해진 목록만)


@dataclass(frozen=True)
class SourceInfo:
    name: str
    label: str  # 화면·덱에 보일 출처 이름
    mode: Mode
    tier: str  # R3 외부 공공 공식 · R4 언론 · R5 SNS
    verbatim: bool = False  # 본문을 고치지 않고 그대로만 (공공누리 4유형·네이버 특약)
    retention_days: int | None = None  # 덱 보관 기간보다 짧게 지워야 할 때 (P-09)


CATALOG: dict[str, SourceInfo] = {
    s.name: s
    for s in (
        SourceInfo("kma_warning", "기상청 기상특보", "collect", "R3"),
        SourceInfo("safety_sms", "행정안전부 긴급재난문자", "collect", "R3", verbatim=True),
        SourceInfo("policy_news", "정책브리핑 정책뉴스", "collect", "R3"),
        SourceInfo("safety_recall", "제품안전정보센터 리콜", "collect", "R3", verbatim=True),
        SourceInfo("car_recall", "자동차 리콜(한국교통안전공단)", "collect", "R3"),
        SourceInfo(
            "naver_news", "네이버 뉴스 검색 결과", "query", "R4", verbatim=True, retention_days=21
        ),
    )
}
