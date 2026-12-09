"""주기 수집형 외부 자료(기상특보·정책뉴스): 정해진 목록만 받고, 덱은 받아 둔 것에서만 고른다.

모든 응답은 합성(가짜 transport). 실제 외부 연결 없음.
"""

from __future__ import annotations

import json
import urllib.parse
from datetime import UTC, datetime, timedelta
from pathlib import Path

from satsat.security.keys import InMemoryKeyProvider
from satsat.store.storage import Storage

from prep.agent.external import visible_external
from prep.agent.pipeline import new_job, run_job
from prep.config import ExternalKeys
from prep.sources.collect import match_words, region_terms
from prep.sources.live import ExternalSources
from prep.sources.local import LocalExternal
from test_deck_flow import FIRE, OV, FakeSatsat, RuleModel, pool
from test_external import DIS, DisModel

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)  # KST 21:00
KEYS = ExternalKeys(data_go_kr="dgk-x")
MARK = "수집표식QX"

KMA = {"response": {"header": {"resultCode": "00", "resultMsg": "NORMAL_SERVICE"}, "body": {
    "items": {"item": [
        {"stnId": "108", "t1": "태풍경보 발표", "t2": f"(1) 태풍경보 : 누리도(바다솔, 한빛) {MARK}",
         "t3": "(1) 태풍경보 : 2026년 12월 04일 20시 00분", "t6": "o 없 음", "t7": "",
         "tmFc": 202612042000, "tmSeq": 30},
        {"stnId": "108", "t1": "대설주의보 발표", "t2": "(1) 대설주의보 : 누리도(바다솔)",
         "t3": "", "t6": "", "tmFc": 202612041900, "tmSeq": 29},  # 종류가 다름
        {"stnId": "108", "t1": "강풍주의보 발표", "t2": "(1) 강풍주의보 : 다른도(먼곳)",
         "t3": "", "t6": "", "tmFc": 202612041800, "tmSeq": 28},  # 지역이 다름
        {"stnId": "108", "t1": "호우주의보 발표", "t2": "(1) 호우주의보 : 누리도(바다솔)",
         "t3": "", "t6": "", "tmFc": 202611281800, "tmSeq": 1},  # 사흘보다 오래됨
        {"stnId": "108", "t1": "풍랑주의보 해제", "t2": "(1) 풍랑주의보 해제 : 먼바다",
         "t3": "", "t6": "o 대설주의보 : 누리도(바다솔)",
         "t7": "(1) 강풍 예비특보\r\no 12월 05일 : 다른도(먼곳)\r\n"
               "(2) 대설 예비특보\r\no 누리도(바다솔)",
         "tmFc": 202612041700, "tmSeq": 27},  # 태풍 계열 종류와 지역이 같은 단위에 없음 → 안 고름
    ]}}}}  # fmt: skip

POLICY = f"""<?xml version="1.0" encoding="UTF-8"?><response><header><resultCode>0</resultCode>
<resultMsg>NORMAL_SERVICE</resultMsg></header><body>
<NewsItem><NewsItemId>1</NewsItemId><ApproveDate>12/04/2026 19:00:00</ApproveDate>
<Title><![CDATA[태풍 대비 행동요령 안내]]></Title>
<SubTitle1><![CDATA[외출 자제<br>{MARK}]]></SubTitle1>
<MinisterCode>행정안전부</MinisterCode>
<OriginalUrl><![CDATA[https://www.korea.kr/news/policyNewsView.do?newsId=1]]></OriginalUrl>
<KoglType><![CDATA[1]]></KoglType></NewsItem>
<NewsItem><NewsItemId>2</NewsItemId><ApproveDate>12/04/2026 18:00:00</ApproveDate>
<Title><![CDATA[태풍 피해 복구 지원]]></Title><SubTitle1><![CDATA[4유형 부제]]></SubTitle1>
<MinisterCode>행정안전부</MinisterCode>
<OriginalUrl><![CDATA[https://www.korea.kr/news/policyNewsView.do?newsId=2]]></OriginalUrl>
<KoglType><![CDATA[4]]></KoglType></NewsItem>
<NewsItem><NewsItemId>3</NewsItemId><ApproveDate>12/04/2026 17:00:00</ApproveDate>
<Title><![CDATA[경제 성장률 전망]]></Title><OriginalUrl><![CDATA[https://www.korea.kr/x]]></OriginalUrl>
<KoglType><![CDATA[1]]></KoglType></NewsItem>
<NewsItem><NewsItemId>4</NewsItemId><ApproveDate>12/04/2026 17:00:00</ApproveDate>
<Title><![CDATA[태풍 링크 이상]]></Title><OriginalUrl><![CDATA[javascript:x]]></OriginalUrl>
</NewsItem></body></response>"""


class FakeGov:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def __call__(self, url: str, headers: dict, timeout: float) -> tuple[int, bytes]:
        self.calls.append(url)
        if "WthrWrnInfoService" in url:
            return 200, json.dumps(KMA, ensure_ascii=False).encode()
        return 200, POLICY.encode()


def _setup(tmp_path: Path) -> tuple[ExternalSources, LocalExternal, FakeGov]:
    st = Storage(tmp_path / "d", InMemoryKeyProvider(), require_encrypted_workdir=False)
    clock = {"now": NOW}
    local = LocalExternal(st, retention_days=30, now=lambda: clock["now"])
    local.clock = clock  # type: ignore[attr-defined]
    web = FakeGov()
    src = ExternalSources(("kma_warning", "policy_news"), KEYS, local=local, transport=web,
                          now=lambda: clock["now"])  # fmt: skip
    return src, local, web


SLOTS = {"disaster_name": "", "disaster_kind": "태풍", "region": "누리도 바다솔시", "stage": ""}
OV_D = "태풍이 누리도 바다솔시 쪽으로 북상, 내일 회의"


def test_collect_requests_carry_only_dates_and_key(tmp_path: Path) -> None:
    src, local, web = _setup(tmp_path)
    assert src.collect_all() == {"kma_warning": 5, "policy_news": 3}
    for url in web.calls:
        params = set(urllib.parse.parse_qs(urllib.parse.urlsplit(url).query))
        assert params <= {"serviceKey", "pageNo", "numOfRows", "dataType", "stnId", "fromTmFc",
                          "toTmFc", "startDate", "endDate"}  # fmt: skip
    assert src.collect_all() == {"kma_warning": 0, "policy_news": 0}  # 같은 자료는 한 번만
    assert local.last_run("kma_warning")[1] == "ok"
    local.close()


def test_deck_picks_from_local_without_any_request(tmp_path: Path) -> None:
    src, local, web = _setup(tmp_path)
    src.collect_all()
    before = len(web.calls)
    model = DisModel(SLOTS)
    job = new_job(DIS, OV_D)
    run_job(job, DIS, model=model, pool=pool(FakeSatsat()), user="kim", sources=src)
    assert len(web.calls) == before  # 덱을 만들 때 외부 요청 0건
    deck = job.deck
    kma = [x for x in deck.external if x.source == "kma_warning"]
    assert [x.title for x in kma] == ["[기상특보] 태풍경보 발표"]  # 종류·지역·기간으로 거름
    assert "o 없 음" not in kma[0].description and MARK in kma[0].description
    pol = [x for x in deck.external if x.source == "policy_news"]
    assert [x.title for x in pol] == ["태풍 대비 행동요령 안내", "태풍 피해 복구 지원"]
    assert pol[0].description == f"외출 자제 / {MARK}" and pol[1].description == ""  # 4유형
    assert pol[0].meta == "행정안전부" and all(x.tier == "R3" for x in deck.external)
    # R3 정책 include → 질문 없이 보임, 고른 낱말 기록(밖으로 보낸 것 아님)
    assert len(visible_external(DIS, deck)) == 3
    qs = {q.source: q for q in deck.external_queries}
    assert qs["kma_warning"].status == "local" and qs[
        "kma_warning"
    ].text == "바다솔시 · " + "·".join(("태풍", "강풍", "호우", "풍랑", "폭풍해일"))
    assert not any(MARK in s for s in model.inputs)  # LLM에 들어가지 않음
    # 화재 틀은 주기 수집 출처를 쓰지 않음
    job2 = new_job(FIRE, OV)
    run_job(job2, FIRE, model=RuleModel(), pool=pool(FakeSatsat()), user="kim", sources=src)
    assert job2.deck.external == []
    local.close()


def test_match_words() -> None:
    assert region_terms("충청남도 태안군") == ["태안군", "태안"]
    assert region_terms("누리도 바다솔시 한울동 12-3") == ["바다솔시", "바다솔"]
    assert match_words("kma_warning", {"disaster_kind": "화학사고", "region": "x시"}) is None
    # 지역이 없으면 전국 특보가 다 걸리므로 고르지 않음
    assert match_words("kma_warning", {"disaster_kind": "태풍", "region": ""}) is None
    assert match_words(
        "policy_news", {"disaster_kind": "태풍", "disaster_name": "태풍 '도래솔'"}
    ) == (
        [],
        ["태풍", "도래솔"],
    )


def test_local_items_encrypted_and_purged(tmp_path: Path) -> None:
    src, local, _ = _setup(tmp_path)
    src.collect_all()
    local.clock["now"] = NOW + timedelta(days=30, seconds=1)  # type: ignore[attr-defined]
    assert local.purge_expired() == 8
    local.close()
    raw = b"".join(p.read_bytes() for p in (tmp_path / "d").rglob("*") if p.is_file())
    assert MARK.encode() not in raw


def test_not_allowlisted_or_no_key_collects_nothing(tmp_path: Path) -> None:
    st = Storage(tmp_path / "d", InMemoryKeyProvider(), require_encrypted_workdir=False)
    local = LocalExternal(st)
    web = FakeGov()
    assert ExternalSources((), KEYS, local=local, transport=web).collect_all() == {}
    no_key = ExternalSources(("kma_warning",), ExternalKeys(), local=local, transport=web)
    assert no_key.collect_all() == {} and web.calls == []
    local.close()


SMS_KEYS = ExternalKeys(data_go_kr="dgk-x", safetydata="sdk-y")
SMS_ROWS = {
    "20261204": [
        {
            "SN": 11,
            "CRT_DT": "2026/12/04 18:00:00",
            "DST_SE_NM": "태풍",
            "EMRG_STEP_NM": "안전안내",
            "RCPTN_RGN_NM": "누리도 바다솔시 ",
            "MSG_CN": f"태풍 북상, 해안가 접근 금지 {MARK}[바다솔시]",
        },
        {
            "SN": 12,
            "CRT_DT": "2026/12/04 17:00:00",
            "DST_SE_NM": "태풍",
            "EMRG_STEP_NM": "안전안내",
            "RCPTN_RGN_NM": "다른도 먼곳시 ",
            "MSG_CN": "태풍 대비 [먼곳시]",
        },  # 지역이 다름
        {
            "SN": 13,
            "CRT_DT": "2026/12/04 16:00:00",
            "DST_SE_NM": "교통",
            "EMRG_STEP_NM": "안전안내",
            "RCPTN_RGN_NM": "누리도 바다솔시 ",
            "MSG_CN": "도로 공사 안내 [바다솔시]",
        },  # 종류가 다름
        {
            "SN": 14,
            "CRT_DT": "2026/12/04 15:00:00",
            "DST_SE_NM": "실종",
            "EMRG_STEP_NM": "안전안내",
            "RCPTN_RGN_NM": "누리도 바다솔시 ",
            "MSG_CN": "실종자 홍길동(80세)을 찾습니다",
        },  # 개인정보
    ],
    "20261203": [
        {
            "SN": 10,
            "CRT_DT": "2026/12/03 09:00:00",
            "DST_SE_NM": "강풍",
            "EMRG_STEP_NM": "긴급재난",
            "RCPTN_RGN_NM": "누리도 바다솔시 ",
            "MSG_CN": "강풍 경보, 외출 자제 [바다솔시]",
        },
    ],
}


class FakeSms(FakeGov):
    def __call__(self, url: str, headers: dict, timeout: float) -> tuple[int, bytes]:
        if "safetydata.go.kr" not in url:
            return super().__call__(url, headers, timeout)
        self.calls.append(url)
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        body = {"header": {"resultCode": "00", "resultMsg": "NORMAL SERVICE"},
                "body": SMS_ROWS.get(q["crtDt"][0], []), "totalCount": 0}  # fmt: skip
        return 200, json.dumps(body, ensure_ascii=False).encode()


def test_safety_sms_collect_and_match(tmp_path: Path) -> None:
    """재난문자: 요청은 날짜·키만, 실종자 문자는 받지 않음, 덱에는 지역·종류가 맞는 것만 그대로."""
    st = Storage(tmp_path / "d", InMemoryKeyProvider(), require_encrypted_workdir=False)
    local = LocalExternal(st, retention_days=30, now=lambda: NOW)
    web = FakeSms()
    src = ExternalSources(("safety_sms",), SMS_KEYS, local=local, transport=web, now=lambda: NOW)
    assert src.collect_all() == {"safety_sms": 4}  # 실종 1건 뺌
    for url in web.calls:
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        assert set(q) <= {"serviceKey", "returnType", "pageNo", "numOfRows", "crtDt"}
        assert q["serviceKey"] == ["sdk-y"]  # 안전데이터포털 키 (공공데이터포털 키 아님)
    assert sorted(urllib.parse.parse_qs(urllib.parse.urlsplit(u).query)["crtDt"][0]
                  for u in web.calls) == ["20261203", "20261204"]  # fmt: skip
    before = len(web.calls)
    job = new_job(DIS, OV_D)
    run_job(job, DIS, model=DisModel(SLOTS), pool=pool(FakeSatsat()), user="kim", sources=src)
    assert len(web.calls) == before  # 덱을 만들 때 외부 요청 0건
    sms = [x for x in job.deck.external if x.source == "safety_sms"]
    assert [x.title for x in sms] == [
        "[재난문자] 안전안내 · 태풍 · 누리도 바다솔시",
        "[재난문자] 긴급재난 · 강풍 · 누리도 바다솔시",
    ]
    assert sms[0].description == f"태풍 북상, 해안가 접근 금지 {MARK}[바다솔시]"  # 고치지 않음
    assert all(x.tier == "R3" for x in sms)
    local.close()
    raw = b"".join(p.read_bytes() for p in (tmp_path / "d").rglob("*") if p.is_file())
    assert MARK.encode() not in raw and "홍길동".encode() not in raw


def test_safety_sms_match_words() -> None:
    assert match_words("safety_sms", {"disaster_kind": "태풍", "region": "누리도 바다솔시"}) == (
        ["바다솔시", "바다솔"], ["태풍", "강풍", "호우", "풍랑", "폭풍해일"])  # fmt: skip
    # 종류나 지역이 없으면 고르지 않음 (그 지역 안내 전부·전국 문자가 걸리므로)
    assert match_words("safety_sms", {"disaster_kind": "", "region": "누리도 바다솔시"}) is None
    assert match_words("safety_sms", {"disaster_kind": "지진", "region": ""}) is None


RECALL_KEYS = ExternalKeys(safetykorea="skr-z")
RECALLS = {"resultCode": "2000", "resultMsg": "Success", "resultData": [
    {"recallUid": "101", "recallProductName": "김치냉장고", "recallBrandName": "누리딤채",
     "recallModelName": "ND-100, ND-200", "recallTypeName": "자발적리콜", "makerName": "누리가전",
     "publishDate": "20241115", "harmDscr": f"릴레이 과열로 화재 위험 {MARK}",
     "accidentCaseDscr": "없음", "publishActionDscr": "무상 점검·부품 교체"},
    {"recallUid": "102", "recallProductName": "김치 냉장고", "recallBrandName": "다른상표",
     "recallModelName": "OT-1", "recallTypeName": "명령에따른리콜", "makerName": "다른가전",
     "publishDate": "20221001", "harmDscr": "전원 코드 결함"},
    {"recallUid": "103", "recallProductName": "전기히터", "recallModelName": "EH-1",
     "publishDate": "20261101", "harmDscr": "과열"},  # 제품이 다름
    {"recallUid": "x", "recallProductName": "김치냉장고", "publishDate": "20240101"},  # 아이디 이상
]}  # fmt: skip


class FakeRecall:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, url: str, headers: dict, timeout: float) -> tuple[int, bytes]:
        self.calls.append((url, dict(headers)))
        return 200, json.dumps(RECALLS, ensure_ascii=False).encode()


def _recall_setup(tmp_path: Path) -> tuple[ExternalSources, LocalExternal, FakeRecall, dict]:
    st = Storage(tmp_path / "d", InMemoryKeyProvider(), require_encrypted_workdir=False)
    clock = {"now": NOW}
    local = LocalExternal(st, retention_days=30, now=lambda: clock["now"])
    web = FakeRecall()
    src = ExternalSources(("safety_recall",), RECALL_KEYS, local=local, transport=web,
                          now=lambda: clock["now"])  # fmt: skip
    return src, local, web, clock


def test_recall_collect_once_a_day_key_in_header_no_query(tmp_path: Path) -> None:
    """리콜: 키는 머리글(AuthKey)로만, 주소에는 '전체' 조건뿐(제품명 없음), 하루 한 번."""
    src, local, web, clock = _recall_setup(tmp_path)
    assert src.collect_all() == {"safety_recall": 3}
    url, headers = web.calls[0]
    assert urllib.parse.urlsplit(url).netloc == "www.safetykorea.kr" and url.startswith("https://")
    assert urllib.parse.parse_qs(urllib.parse.urlsplit(url).query) == {
        "conditionKey": ["all"], "conditionValue": ["all"]}  # fmt: skip
    assert headers == {"AuthKey": "skr-z"} and "skr-z" not in url
    clock["now"] = NOW + timedelta(hours=1)
    assert src.collect_all() == {} and len(web.calls) == 1  # 20시간 안에는 다시 받지 않음
    clock["now"] = NOW + timedelta(hours=21)
    assert src.collect_all() == {"safety_recall": 0} and len(web.calls) == 2
    # 다시 받은 자료는 보관 기한이 늘어 30일 뒤에도 남는다 (출처에 아직 있으므로)
    clock["now"] = NOW + timedelta(days=30, hours=1)
    assert local.purge_expired() == 0
    local.close()
    raw = b"".join(p.read_bytes() for p in (tmp_path / "d").rglob("*") if p.is_file())
    assert MARK.encode() not in raw


def test_recall_text_html_to_plain_and_title_trim() -> None:
    """리콜 원문 칸의 HTML: 링크는 주소로(화면이 링크로 바꿈), <br>은 줄바꿈, 그 밖 태그는 지움."""
    from prep.sources.collect import _short_model, plain_html

    raw = ('홈페이지(<a target="_blank" href="http://www.nuri.example/svc">'
           '<font color="blue">www.nuri.example/svc</font> </a>)'
           "<br/> 또는 상담실 &amp; 방문")  # fmt: skip
    assert plain_html(raw) == "홈페이지(http://www.nuri.example/svc)\n또는 상담실 & 방문"
    assert plain_html('<a href="https://a.example/x">신청</a>') == "신청(https://a.example/x)"
    assert plain_html('<a href="javascript:alert(1)">눌러</a>') == "눌러"  # http(s)만 주소로
    model = (
        "ND-182***, ND-156***, NC-R156***, NC-R185*** 외 408개 모델 "
        "('05.09. 이전 제조모델, 총 412개 모델)"
    )
    assert _short_model(model) == "ND-182***, ND-156***, NC-R156***, NC-R185*** 외 408개 모델"
    assert _short_model("A" * 80) == "A" * 60 + "…"


def test_recall_matches_product_and_maker_locally(tmp_path: Path) -> None:
    src, local, web, _ = _recall_setup(tmp_path)
    src.collect_all()
    before = len(web.calls)
    got = src.match("safety_recall", {"product": "김치냉장고"})
    assert got is not None and len(web.calls) == before  # 고를 때 외부 요청 없음
    label, items, _ = got
    assert [x.title for x in items] == [
        "[리콜] 김치냉장고 · 누리딤채 · ND-100, ND-200",
        "[리콜] 김치 냉장고 · 다른상표 · OT-1",
    ]
    assert items[0].url == "https://www.safetykorea.kr/recall/ajax/recallBoard?recallUid=101"
    assert items[0].description == (
        f"리콜 종류: 자발적리콜\n모델: ND-100, ND-200\n"
        f"제품 결함: 릴레이 과열로 화재 위험 {MARK}\n"
        "소비자 행동요령: 무상 점검·부품 교체"
    )  # '없음'은 뺌
    assert items[0].tier == "R3" and items[0].published_at.startswith("2024-11-15")
    # 제조사를 알면 그 제조사만, 모델 낱말은 띄어쓰기·하이픈 무시, 연식은 무시
    _, by_maker, _ = src.match("safety_recall", {"product": "김치냉장고", "maker": "딤채"})
    assert len(by_maker) == 1 and "누리딤채" in by_maker[0].title
    _, by_model, _ = src.match("safety_recall", {"product": "김치냉장고",
                                                 "model": "nd 200 2023년식"})  # fmt: skip
    assert len(by_model) == 1 and "ND-200" in by_model[0].title
    assert src.match("safety_recall", {"product": ""}) is None  # 제품이 없으면 고르지 않음
    local.close()


def test_recall_maker_aliases_from_template(tmp_path: Path) -> None:
    """제조사 선택지의 다른 이름(틀 terms)으로도 고른다: '딤채' → 'Dimchae'·'위니아' 상표."""
    from prep.agent.external import _with_aliases
    from prep.sources.collect import fetch_recall

    rows = {"resultCode": "2000", "resultData": [
        {"recallUid": "201", "recallProductName": "김치냉장고", "recallBrandName": "Dimchae",
         "recallModelName": "DC-1", "publishDate": "20231010"},
        {"recallUid": "202", "recallProductName": "김치냉장고", "recallBrandName": "다른상표",
         "makerName": "위니아", "recallModelName": "W-1", "publishDate": "20221010"},
        {"recallUid": "203", "recallProductName": "김치냉장고", "recallBrandName": "남의상표",
         "recallModelName": "Z-1", "publishDate": "20211010"},
    ]}  # fmt: skip
    src, local, _, _ = _recall_setup(tmp_path)

    class One:
        def get(self, source: str, url: str, headers: dict | None = None) -> bytes:
            return json.dumps(rows, ensure_ascii=False).encode()

    local.add(fetch_recall(One(), "k", NOW))  # type: ignore[arg-type]
    plain = src.match("safety_recall", {"product": "김치냉장고", "maker": "딤채"})
    assert plain is not None and plain[1] == []  # 이름 그대로는 못 고름
    slots = _with_aliases(FIRE, {"product": "김치냉장고", "maker": "딤채"})
    assert slots["maker"] == "딤채 위니아 Dimchae Winia"
    _, items, _ = src.match("safety_recall", slots)
    assert [x.url[-3:] for x in items] == ["201", "202"]
    local.close()


# ───────── 자동차 리콜 (한국교통안전공단 차종별 리콜, 공공데이터포털 공개 파일, P-42) ─────────

CAR_CSV = (
    "제작자,차명,생산기간(부터),생산기간(까지),리콜개시일,리콜대수,리콜사유\n"
    "누리모터스,누리카(디젤),2015-07-01,2016-01-31,2016-09-12,14831,"
    f"연료호스 누유로 화재 가능성 {MARK}\n"
    '누리모터스,"누리카, 누리카에어",2019-02-18,2019-04-30,2019-05-27,721,연료 파이프 체결 불량\n'
    '누리모터스,"누리카, 누리카에어",2019-02-18,2019-04-30,2019-05-27,2994,연료 파이프 체결 불량\n'
    "누리모터스,새솔밴,2020-01-01,2020-06-30,2021-03-02,100,에어백 결함\n"
    "다른자동차,가람세단,2018-01-01,2018-12-31,2022-05-10,50,브레이크 결함\n"
)


class FakePortal:
    """공공데이터포털: 상세 화면 → 파일 정보(JSON) → CSV(CP949)."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def __call__(self, url: str, headers: dict, timeout: float) -> tuple[int, bytes]:
        self.calls.append(url)
        if "/fileData.do" in url:
            return 200, b'<input type="hidden" id="publicDataDetailPk" value="uddi:pk-1">'
        if "selectFileDataDownload" in url:
            return 200, b'{"status": true, "atchFileId": "FILE_1", "fileDetailSn": "1"}'
        if "fileDownload.do" in url:
            return 200, CAR_CSV.encode("cp949")
        return 404, b""


def _car_setup(tmp_path: Path) -> tuple[ExternalSources, LocalExternal, FakePortal]:
    st = Storage(tmp_path / "d", InMemoryKeyProvider(), require_encrypted_workdir=False)
    local = LocalExternal(st, retention_days=30, now=lambda: NOW)
    web = FakePortal()
    src = ExternalSources(("car_recall",), ExternalKeys(), local=local, transport=web,
                          now=lambda: NOW)  # fmt: skip
    return src, local, web


def test_car_recall_collect_no_key_no_words_weekly(tmp_path: Path) -> None:
    """키 없이, 데이터셋 번호만 보내고(차명·개요 낱말 없음), 같은 리콜의 차명 여럿은 한 건."""
    src, local, web = _car_setup(tmp_path)
    assert src.collect_all() == {"car_recall": 4}
    assert all(urllib.parse.urlsplit(u).netloc == "www.data.go.kr" for u in web.calls)
    assert not any("누리카" in urllib.parse.unquote(u) for u in web.calls)
    assert src.collect_all() == {} and len(web.calls) == 3  # 일주일 안에는 다시 받지 않음
    local.close()
    raw = b"".join(p.read_bytes() for p in (tmp_path / "d").rglob("*") if p.is_file())
    assert MARK.encode() not in raw


def test_car_recall_matches_model_only_fire_first(tmp_path: Path) -> None:
    src, local, web = _car_setup(tmp_path)
    src.collect_all()
    n = len(web.calls)
    slots = {"product": "차량", "vehicle_type": "승용차", "model": "누리카 2018년식", "maker": ""}
    label, items, _ = src.match("car_recall", slots)
    assert len(web.calls) == n  # 고를 때 외부 요청 없음
    assert label == "자동차 · 누리카"
    # '화재'가 사유에 든 리콜이 먼저, 같은 리콜의 두 줄(721+2994)은 한 건으로 합침
    assert [x.title for x in items] == [
        "[자동차 리콜] 누리카(디젤) · 누리모터스",
        "[자동차 리콜] 누리카, 누리카에어 · 누리모터스",
    ]
    assert "리콜 대수: 3,715대" in items[1].description
    assert "https://www.car.go.kr" in items[0].description and items[0].tier == "R3"
    # 제조사 낱말만으로는 고르지 않음(그 회사 리콜 전부가 걸림), 차량이 아니면 고르지 않음
    assert src.match("car_recall", {"product": "차량", "model": "누리모터스"})[1] == []
    assert src.match("car_recall", {"product": "김치냉장고", "model": "누리카"}) is None
    assert src.match("car_recall", {"product": "차량", "model": ""}) is None
    local.close()
