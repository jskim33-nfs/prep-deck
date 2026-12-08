"""주기 수집형 커넥터와 덱 맞추기 (SOURCES 2절).

수집 요청에는 **날짜·인증키만** — 사건 낱말이 들어가지 않는다. 받은 것은 로컬 암호화 저장소에.
덱의 external 단계는 저장소에서 공개 칸(지역·재난 종류·재난 이름)으로 골라 온다(밖으로 안 나감).

- kma_warning: 기상청 기상특보 통보문(getWthrWrnMsg, 전국 stnId=108), 최근 3일. 공공누리 1유형.
- policy_news: 정책브리핑 정책뉴스(policyNewsList2), 최근 2일. 기사마다 공공누리 유형이 달라
  1유형이 아니면 본문(부제)을 비우고 제목·링크만.
- safety_sms: 행정안전부 긴급재난문자(안전데이터포털), 오늘·어제. 4유형 → 본문 그대로만.
  실종자 문자는 개인정보라 받지 않는다. 덱에는 수신 지역과 재난 종류가 맞는 것만.
"""

from __future__ import annotations

import json
import logging
import re
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode, urlsplit

from prep.agent.intake import scrub_public
from prep.sources.http import ExternalError, ExternalHttp
from prep.sources.local import Collected

log = logging.getLogger(__name__)

KST = timezone(timedelta(hours=9))
KMA_URL = "https://apis.data.go.kr/1360000/WthrWrnInfoService/getWthrWrnMsg"
KMA_PAGE = "https://www.weather.go.kr/w/special-report/overall.do"
POLICY_URL = "https://apis.data.go.kr/1371000/policyNewsService2/policyNewsList2"
COLLECT_DAYS = {"kma_warning": 3, "policy_news": 2}
SMS_URL = "https://www.safetydata.go.kr/V2/api/DSSP-IF-00247"
SMS_PAGE = "https://www.safetydata.go.kr/disaster-data/view?dataSn=228"  # 문자마다 주소는 없음
SMS_ROWS = 100
SMS_MAX_PAGES = 5  # 하루 500건까지 (재난이 몰린 날 대비)
MATCH_HOURS = 72  # 덱에 넣는 것은 최근 사흘 것만
MATCH_LIMIT = 5

# 재난 종류 → 기상특보 종류 (특보코드 warnVar 이름)
KMA_KINDS: dict[str, tuple[str, ...]] = {
    "태풍": ("태풍", "강풍", "호우", "풍랑", "폭풍해일"),
    "호우": ("호우",),
    "홍수": ("호우",),
    "대설": ("대설",),
    "한파": ("한파",),
    "폭염": ("폭염",),
    "산불": ("건조", "강풍"),
    "건조": ("건조",),
    "강풍": ("강풍",),
    "풍랑": ("풍랑",),
    "황사": ("황사",),
    "폭풍해일": ("폭풍해일",),
}
UNIT_SEP = "\n\n"
_REGION_SUFFIX = re.compile(r"(특별자치시|특별자치도|특별시|광역시|자치도|도|시|군|구)$")


# ───────── 수집 ─────────


def fetch_kma(http: ExternalHttp, key: str, now: datetime) -> list[Collected]:
    day = now.astimezone(KST)
    q = {"serviceKey": key, "pageNo": 1, "numOfRows": 100, "dataType": "JSON", "stnId": "108",
         "fromTmFc": (day - timedelta(days=COLLECT_DAYS["kma_warning"])).strftime("%Y%m%d"),
         "toTmFc": day.strftime("%Y%m%d")}  # fmt: skip
    body = http.get("kma_warning", f"{KMA_URL}?{urlencode(q)}")
    try:
        resp = json.loads(body.decode("utf-8"))["response"]
        code = resp["header"]["resultCode"]
        items = (resp.get("body") or {}).get("items") or {}
    except (ValueError, KeyError, TypeError, UnicodeDecodeError) as e:
        raise ExternalError("http") from e
    if code == "03":  # 자료 없음
        return []
    if code != "00":
        raise ExternalError("http")
    rows = items.get("item") if isinstance(items, dict) else None
    out = []
    for it in rows if isinstance(rows, list) else []:
        if not isinstance(it, dict):
            continue
        title = str(it.get("t1") or "").strip()
        tm = str(it.get("tmFc") or "")
        if not title or not re.fullmatch(r"\d{12}", tm):
            continue
        pub = datetime.strptime(tm, "%Y%m%d%H%M").replace(tzinfo=KST)
        t2, t6, t7 = (str(it.get(k) or "").strip() for k in ("t2", "t6", "t7"))
        parts = [t2, str(it.get("t3") or "").strip(), t6]
        text = "\n".join(p for p in parts if p and p not in ("o 없 음", "o 없음"))
        # 맞추기 단위: 이번 특보 · 발효현황 한 줄씩 · 예비특보 한 덩어리씩 (같은 단위에 종류·지역)
        units = [f"{title} {t2}", *t6.splitlines(), *re.split(r"(?=\(\d+\))", t7)]
        out.append(Collected(
            "kma_warning", f"{it.get('stnId')}-{tm}-{it.get('tmSeq')}", f"[기상특보] {title}",
            KMA_PAGE, text, pub.isoformat(),
            match_text=UNIT_SEP.join(u.strip() for u in units if u.strip()), meta="기상청",
        ))  # fmt: skip
    return out


def _txt(el: ET.Element, tag: str) -> str:
    v = el.findtext(tag)
    return (v or "").strip()


def fetch_policy_news(http: ExternalHttp, key: str, now: datetime) -> list[Collected]:
    day = now.astimezone(KST)
    q = {"serviceKey": key,
         "startDate": (day - timedelta(days=COLLECT_DAYS["policy_news"])).strftime("%Y%m%d"),
         "endDate": day.strftime("%Y%m%d")}  # fmt: skip
    body = http.get("policy_news", f"{POLICY_URL}?{urlencode(q)}")
    try:
        root = ET.fromstring(body)  # 표준 라이브러리: 외부 개체(DTD) 해석 안 함
    except ET.ParseError as e:
        raise ExternalError("http") from e
    if _txt(root, "header/resultCode") not in ("0", "00"):
        raise ExternalError("http")
    out = []
    for it in root.iter("NewsItem"):
        title, url = _txt(it, "Title"), _txt(it, "OriginalUrl")
        if not title or urlsplit(url).scheme != "https":
            continue
        try:
            pub = datetime.strptime(_txt(it, "ApproveDate"), "%m/%d/%Y %H:%M:%S").replace(
                tzinfo=KST
            )
        except ValueError:
            continue
        sub = re.sub(r"<br\s*/?>", " / ", _txt(it, "SubTitle1"))
        kogl1 = _txt(it, "KoglType") == "1"
        out.append(Collected(
            "policy_news", _txt(it, "NewsItemId") or url, title, url,
            sub if kogl1 else "", pub.isoformat(),
            match_text=f"{title}\n{sub}", meta=_txt(it, "MinisterCode"),
        ))  # fmt: skip
    return out


def _sms_rows(http: ExternalHttp, key: str, day: str) -> list[dict]:
    rows: list[dict] = []
    for page in range(1, SMS_MAX_PAGES + 1):
        q = {"serviceKey": key, "returnType": "json", "pageNo": page, "numOfRows": SMS_ROWS,
             "crtDt": day}  # fmt: skip
        body = http.get("safety_sms", f"{SMS_URL}?{urlencode(q)}")
        try:
            data = json.loads(body.decode("utf-8"))
            code = str(data["header"]["resultCode"])
        except (ValueError, KeyError, TypeError, UnicodeDecodeError) as e:
            raise ExternalError("http") from e
        if code == "03":  # 자료 없음
            break
        if code != "00":
            raise ExternalError("http")
        got = data.get("body") or []
        if not isinstance(got, list):
            raise ExternalError("http")
        rows += [r for r in got if isinstance(r, dict)]
        if len(got) < SMS_ROWS:
            break
    return rows


def fetch_sms(http: ExternalHttp, key: str, now: datetime) -> list[Collected]:
    """행정안전부 긴급재난문자(안전데이터포털 DSSP-IF-00247): 오늘·어제 발송분(날짜·키만 보냄).
    공공누리 4유형(변경금지) → 본문 그대로. 실종자 문자(이름·나이·인상착의)는 받지 않는다."""
    day = now.astimezone(KST)
    out = []
    for d in (day - timedelta(days=1), day):
        for r in _sms_rows(http, key, d.strftime("%Y%m%d")):
            msg = str(r.get("MSG_CN") or "").strip()
            kind = str(r.get("DST_SE_NM") or "").strip()
            sn = str(r.get("SN") or "").strip()
            if not msg or not sn or "실종" in kind or "실종" in msg:
                continue
            try:
                pub = datetime.strptime(str(r.get("CRT_DT") or ""), "%Y/%m/%d %H:%M:%S")
            except ValueError:
                continue
            area = " ".join(str(r.get("RCPTN_RGN_NM") or "").split())
            step = str(r.get("EMRG_STEP_NM") or "").strip()
            title = "[재난문자] " + " · ".join(filter(None, [step, kind, area]))
            out.append(Collected(
                "safety_sms", sn, title, SMS_PAGE, msg, pub.replace(tzinfo=KST).isoformat(),
                match_text=f"{area} {kind}\n{msg}", meta=area,
            ))  # fmt: skip
    return out


FETCHERS = {"kma_warning": fetch_kma, "policy_news": fetch_policy_news, "safety_sms": fetch_sms}


# ───────── 덱 맞추기 (밖으로 나가지 않음) ─────────


def region_terms(region: str) -> list[str]:
    """'충청남도 태안군' → ['태안군', '태안'] (가장 좁은 단위). 한 낱말이면 그 낱말과 줄기."""
    words = scrub_public(region, region=True).split()
    if not words:
        return []
    w = words[-1]
    stem = _REGION_SUFFIX.sub("", w)
    return [w, stem] if len(stem) >= 2 and stem != w else [w]


def match_words(source: str, slots: Mapping[str, str]) -> tuple[list[str], list[str]] | None:
    """(지역 낱말, 주제 낱말). 맞출 거리가 없으면 None."""
    kind = scrub_public(slots.get("disaster_kind", "") or "")
    name = scrub_public(slots.get("disaster_name", "") or "")
    if source == "kma_warning":
        kinds = next((v for k, v in KMA_KINDS.items() if k in kind), ())
        if not kinds:
            return None  # 기상과 무관한 재난(지진·화학사고 등)
        region = region_terms(slots.get("region", "") or "")
        if not region:
            return None  # 지역 없이 고르면 전국 특보가 다 걸린다
        return region, list(kinds)
    if source == "safety_sms":
        # 수신 지역 + 재난 종류가 맞는 문자만 (종류가 없으면 그 지역의 모든 안내가 걸린다)
        topic = [kind, *next((v for k, v in KMA_KINDS.items() if k in kind), ())] if kind else []
        topic = list(dict.fromkeys(w for w in topic if len(w) >= 2))
        region = region_terms(slots.get("region", "") or "")
        return (region, topic) if region and topic else None
    if source == "policy_news":
        topic = [w for w in [kind, *name.replace("'", " ").split()] if len(w) >= 2]
        topic = list(dict.fromkeys(topic))
        return ([], topic) if topic else None
    return None


def matched_units(item: Collected, region: list[str], topic: list[str]) -> list[str]:
    """같은 단위(특보 한 건·발효현황 한 줄·예비특보 한 덩어리) 안에 종류와 지역이 함께 있는 단위들.
    덱에는 이 단위들을 원문 그대로 발췌해 보인다(왜 골랐는지 보이게)."""
    out = []
    for unit in (item.match_text or item.title).split(UNIT_SEP):
        if topic and not any(t in unit for t in topic):
            continue
        if not region or any(r in unit for r in region):
            out.append(unit)
    return out


def matches(item: Collected, region: list[str], topic: list[str]) -> bool:
    return bool(matched_units(item, region, topic))
