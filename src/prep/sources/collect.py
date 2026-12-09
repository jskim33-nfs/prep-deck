"""주기 수집형 커넥터와 덱 맞추기 (SOURCES 2절).

수집 요청에는 **날짜·인증키만** — 사건 낱말이 들어가지 않는다. 받은 것은 로컬 암호화 저장소에.
덱의 external 단계는 저장소에서 공개 칸(지역·재난 종류·재난 이름)으로 골라 온다(밖으로 안 나감).

- kma_warning: 기상청 기상특보 통보문(getWthrWrnMsg, 전국 stnId=108), 최근 3일. 공공누리 1유형.
- policy_news: 정책브리핑 정책뉴스(policyNewsList2), 최근 2일. 기사마다 공공누리 유형이 달라
  1유형이 아니면 본문(부제)을 비우고 제목·링크만.
- safety_sms: 행정안전부 긴급재난문자(안전데이터포털), 오늘·어제. 4유형 → 본문 그대로만.
  실종자 문자는 개인정보라 받지 않는다. 덱에는 수신 지역과 재난 종류가 맞는 것만.
- safety_recall: 제품안전정보센터 국내 리콜 전체 목록, 하루 한 번. 덱에는 제품(·모델·제조사)이
  맞는 것만 (P-40).
- car_recall: 한국교통안전공단 차종별 리콜(공공데이터포털 연 1회 공개 CSV, 2012년부터), 주 한 번.
  키 없음·이용허락 제한 없음. 덱에는 차량이고 모델 칸 낱말이 차명에 든 것만 (P-42).
"""

from __future__ import annotations

import csv
import hashlib
import html
import io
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
RECALL_URL = "https://www.safetykorea.kr/openapi/api/recall/recallList.json"
RECALL_PAGE = "https://www.safetykorea.kr/recall/ajax/recallBoard"  # 리콜마다 공개 쪽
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


def norm(text: str) -> str:
    """맞추기용: 소문자, 띄어쓰기·하이픈·괄호 없이 ('RF-60 A' → 'rf60a')."""
    return re.sub(r"[\s\-_()/\[\]·.,]+", "", text).lower()


_A_TAG = re.compile(r"<a\b[^>]*?href\s*=\s*[\"']?([^\"'\s>]+)[^>]*>(.*?)</a\s*>", re.I | re.S)


def _link_text(m: re.Match[str]) -> str:
    href, inner = m.group(1), re.sub(r"<[^>]*>", "", m.group(2)).strip()
    if not href.lower().startswith(("http://", "https://")):
        return inner
    bare = re.sub(r"^https?://", "", href).rstrip("/")
    # 보이는 글이 주소 그 자체·앞부분이면 주소만 ('www.a.com' + http://www.a.com/svc → 주소)
    same = inner.rstrip("/") and bare.startswith(re.sub(r"^https?://", "", inner).rstrip("/"))
    return href if not inner or same else f"{inner}({href})"


def plain_html(text: str) -> str:
    """리콜 원문 칸에 섞여 오는 HTML을 평문으로 — 링크는 주소를 남기고(화면에서 링크로),
    <br>은 줄바꿈, 그 밖의 태그는 지운다."""
    t = _A_TAG.sub(_link_text, text)
    t = re.sub(r"<br\s*/?>", "\n", t, flags=re.I)
    t = html.unescape(re.sub(r"<[^>]*>", "", t))
    return "\n".join(" ".join(line.split()) for line in t.splitlines()).strip()


def _short_model(model: str, limit: int = 60) -> str:
    """제목용 모델 칸: 괄호 설명을 빼고, 길면 '…' (예전엔 60자에서 그냥 잘려 "('05."로 끝남)."""
    m = re.sub(r"\s*[(（][^)）]*[)）]?\s*$", "", model).strip() or model
    return m if len(m) <= limit else m[:limit].rstrip(" ,·") + "…"


_RECALL_TEXT = (("제품 결함", "harmDscr"), ("위해 정보", "accidentCaseDscr"),
                ("소비자 행동요령", "publishActionDscr"))  # fmt: skip


def fetch_recall(http: ExternalHttp, key: str, now: datetime) -> list[Collected]:
    """제품안전정보센터(SafetyKorea) 국내 리콜 전체 목록 — 키(머리글 AuthKey)만 보내고 검색어 없음.
    덱은 받아 둔 목록에서 제품·모델·제조사 칸으로 고른다(제품명이 밖으로 나가지 않음)."""
    q = urlencode({"conditionKey": "all", "conditionValue": "all"})
    body = http.get("safety_recall", f"{RECALL_URL}?{q}", headers={"AuthKey": key})
    try:
        data = json.loads(body.decode("utf-8"))
        code = str(data["resultCode"])
    except (ValueError, KeyError, TypeError, UnicodeDecodeError) as e:
        raise ExternalError("http") from e
    if code == "2004":  # 자료 없음
        return []
    rows = data.get("resultData")
    if code != "2000" or not isinstance(rows, list):
        raise ExternalError("http")
    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        uid = str(r.get("recallUid") or "").strip()
        product = " ".join(str(r.get("recallProductName") or "").split())
        day = str(r.get("publishDate") or "")
        if not uid.isdigit() or not product or not re.fullmatch(r"\d{8}", day):
            continue
        f = {k: " ".join(plain_html(str(r.get(k) or "")).split()) for k in (
            "recallBrandName", "recallModelName", "recallTypeName", "makerName",
            "recallCmpnyName", "productItemName", "categoryName")}  # fmt: skip
        model = _short_model(f["recallModelName"])
        title = "[리콜] " + " · ".join(filter(None, [product, f["recallBrandName"], model]))
        parts = [f"리콜 종류: {f['recallTypeName']}" if f["recallTypeName"] else "",
                 f"모델: {f['recallModelName']}" if f["recallModelName"] else ""]  # fmt: skip
        for label, k in _RECALL_TEXT:
            v = plain_html(str(r.get(k) or ""))
            if v and v != "없음":
                parts.append(f"{label}: {v}")
        maker = f["makerName"] or f["recallCmpnyName"]
        match = "\n".join([
            norm(" ".join([product, f["productItemName"], f["categoryName"]])),
            norm(f["recallModelName"]),
            norm(" ".join([f["recallBrandName"], f["makerName"], f["recallCmpnyName"]])),
        ])  # fmt: skip
        pub = datetime.strptime(day, "%Y%m%d").replace(tzinfo=KST)
        out.append(Collected(
            "safety_recall", uid, title, f"{RECALL_PAGE}?recallUid={uid}",
            "\n".join(p for p in parts if p), pub.isoformat(), match_text=match, meta=maker,
        ))  # fmt: skip
    return out


CAR_PORTAL = "https://www.data.go.kr"
CAR_DATASET = "15125831"  # 한국교통안전공단_차종별 리콜대수 (연 1회 공개 CSV, 2012년부터 누적)
CAR_PAGE = f"{CAR_PORTAL}/data/{CAR_DATASET}/fileData.do"
CAR_CHECK = "https://www.car.go.kr"  # 차량별 대상 여부 (자동차리콜센터) — 링크만, 요청하지 않음
_CAR_COLUMNS = ("제작자", "차명", "생산기간(부터)", "생산기간(까지)", "리콜개시일", "리콜사유")
_DETAIL_PK = re.compile(r'id="publicDataDetailPk"[^>]*value="([^"]+)"')
CAR_WORDS = ("차량", "자동차", "승용", "SUV", "세단", "승합", "버스", "트럭", "화물차",
             "택시", "오토바이", "이륜", "2륜", "스쿠터", "캠핑카", "전기차", "하이브리드",
             "상용차")  # fmt: skip


def _car_csv(http: ExternalHttp) -> str:
    """공공데이터포털 '다운로드' 단추와 같은 요청(GET 세 번) — 보내는 것은 데이터셋 번호뿐."""
    page = http.get("car_recall", CAR_PAGE).decode("utf-8", "replace")
    m = _DETAIL_PK.search(page)
    if not m:
        raise ExternalError("http")  # 포털 화면 형식이 바뀜
    q = urlencode({"publicDataDetailPk": m.group(1), "publicDataPk": CAR_DATASET, "atchFileId": "",
                   "fileDetailSn": "1", "publicDataTyCode": "PR0051"})  # fmt: skip
    try:
        info = json.loads(
            http.get("car_recall", f"{CAR_PORTAL}/tcs/dss/selectFileDataDownload.do?{q}")
        )
        file_id, sn = info["atchFileId"], info.get("fileDetailSn") or "1"
    except (ValueError, KeyError, TypeError) as e:
        raise ExternalError("http") from e
    if not info.get("status") or not file_id:
        raise ExternalError("http")
    q = urlencode({"atchFileId": file_id, "fileDetailSn": sn})
    raw = http.get("car_recall", f"{CAR_PORTAL}/cmm/cmm/fileDownload.do?{q}")
    for enc in ("utf-8-sig", "cp949"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    raise ExternalError("http")


def car_records(text: str) -> list[Collected]:
    """CSV → 리콜 한 건씩. 제작자·개시일·사유가 같으면 차명 여럿을 한 건으로
    (샅샅 recall_car와 같게)."""
    rows = list(csv.DictReader(io.StringIO(text)))
    if rows and any(c not in rows[0] for c in _CAR_COLUMNS):
        raise ExternalError("http")  # 열 구성이 바뀜
    groups: dict[tuple[str, str, str], list[dict[str, str]]] = {}
    for r in rows:
        r = {k: " ".join((v or "").split()) for k, v in r.items() if k}
        if (
            r.get("차명")
            and r.get("제작자")
            and re.fullmatch(r"\d{4}-\d{2}-\d{2}", r["리콜개시일"])
        ):
            groups.setdefault((r["제작자"], r["리콜개시일"], r["리콜사유"]), []).append(r)
    out = []
    for (maker, start, reason), rs in groups.items():
        names = list(dict.fromkeys(r["차명"] for r in rs))
        periods = list(dict.fromkeys(
            f"{r['생산기간(부터)']} ~ {r['생산기간(까지)']}".strip(" ~") for r in rs))  # fmt: skip
        counts = [int(c) for r in rs if (c := r.get("리콜대수", "").replace(",", "")).isdigit()]
        shown = ", ".join(names[:3]) + (f" 외 {len(names) - 3}종" if len(names) > 3 else "")
        period = " / ".join(p for p in periods if p) if len(periods) <= 3 else "차명별 상이"
        parts = [f"제작자: {maker}", f"차명: {', '.join(names)}", f"생산기간: {period}",
                 f"리콜 대수: {sum(counts):,}대" if counts else "",
                 f"리콜 사유: {reason}" if reason else "",
                 f"내 차가 대상인지: 자동차리콜센터 {CAR_CHECK}"]  # fmt: skip
        key = hashlib.sha256(f"{maker}\n{start}\n{reason}".encode()).hexdigest()[:24]
        pub = datetime.strptime(start, "%Y-%m-%d").replace(tzinfo=KST)
        out.append(Collected(
            "car_recall", key, f"[자동차 리콜] {shown} · {maker}", CAR_PAGE,
            "\n".join(p for p in parts if p), pub.isoformat(),
            match_text="\n".join(["자동차", norm(" ".join(names)), norm(maker)]), meta=maker,
        ))  # fmt: skip
    return out


def fetch_car_recall(http: ExternalHttp, key: str, now: datetime) -> list[Collected]:
    """한국교통안전공단 차종별 리콜 전체(연 1회 공개 파일) — 인증키·검색어 없음."""
    return car_records(_car_csv(http))


def recall_matches(item: Collected, names: list[str], product: list[str]) -> bool:
    """제품군이 맞고, 제조사·모델 낱말이 있으면 그중 하나가 모델·상표·제조사에 든 리콜."""
    lines = (item.match_text.split("\n") + ["", "", ""])[:3]
    if not any(p in lines[0] for p in product):
        return False
    return not names or any(n in lines[1] or n in lines[2] for n in names)


def car_matches(item: Collected, names: list[str]) -> bool:
    """차명 줄에 모델 낱말이 든 리콜 ('티볼리' → '티볼리(디젤)'·'티볼리에어')."""
    lines = (item.match_text.split("\n") + ["", ""])[:2]
    return any(n in lines[1] for n in names)


FETCHERS = {"kma_warning": fetch_kma, "policy_news": fetch_policy_news, "safety_sms": fetch_sms,
            "safety_recall": fetch_recall, "car_recall": fetch_car_recall}  # fmt: skip
# 하루 한 번이면 되는 출처 (30분 주기 수집에서 이 시간보다 최근에 받았으면 건너뜀)
# 자동차 리콜은 해마다 한 번 바뀌는 파일이라 일주일에 한 번
MIN_HOURS = {"safety_recall": 20, "car_recall": 24 * 7}
RECALL_SOURCES = frozenset({"safety_recall", "car_recall"})  # 기간 없이 고르는 리콜 목록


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
    if source == "safety_recall":
        # (모델·제조사 낱말, 제품 낱말) — 모두 맞추기용으로 줄인 꼴. 제품이 없으면 고르지 않음
        product = norm(scrub_public(slots.get("product", "") or ""))
        if len(product) < 2:
            return None
        # 제조사·모델 칸은 낱말마다 (연식 같은 숫자뿐인 낱말·'년식'은 뺌)
        words = " ".join(scrub_public(slots.get(k, "") or "") for k in ("model", "maker")).split()
        names = [norm(w) for w in words if not re.fullmatch(r"\d+(년식|년형|년)?", w)]
        return list(dict.fromkeys(w for w in names if len(w) >= 2)), [product]
    if source == "car_recall":
        # 차량일 때만, 모델(차명) 낱말이 있어야 고른다 — 제조사만으로는 그 회사 리콜이 다 걸림.
        # (차명 낱말, ['자동차']) — 차명 줄에서만 맞춘다
        kind = " ".join(scrub_public(slots.get(k, "") or "") for k in ("product", "vehicle_type"))
        if not any(w.lower() in kind.lower() for w in CAR_WORDS):
            return None
        words = scrub_public(slots.get("model", "") or "").split()
        names = [norm(w) for w in words if not re.fullmatch(r"\d+(년식|년형|년)?", w)]
        names = list(dict.fromkeys(w for w in names if len(w) >= 2))
        return (names, ["자동차"]) if names else None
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
