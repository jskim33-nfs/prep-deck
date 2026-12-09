# SOURCES: 외부 1차 출처 조사 (Q4)

> 조사일: 2026-12-04 · 목적: 3단계 외부 커넥터를 만들기 전에 출처별 제공 방식·키·한도·약관을 확인한다.
> 표기: **[확인]** 공식 페이지에서 직접 읽음 · **[2차]** 기사·블로그·공개 저장소에서 읽음(공식 원문 미확인) · **[미확인]** 찾지 못함 → 키 발급 뒤 명세로 확인
> 약관·한도는 바뀐다. 커넥터 작업을 시작할 때 이 표의 "확인할 것"을 다시 본다.

---

## 1. 요약

| 출처 | 방식 | 등급 | 키 | 1차 판단 |
|---|---|---|---|---|
| 기상특보 (기상청) | 주기 수집형, 공공데이터포털 REST | R3 | 공공데이터포털 인증키 | **쓴다** — 명세·라이선스(1유형) 모두 확인 |
| 긴급재난문자 (행안부) | 주기 수집형, 안전데이터포털 REST | R3 | 안전데이터포털 인증키(공공데이터포털과 별개) | **쓴다** — 단 라이선스 4유형(변경금지), 상세 명세는 신청 후 |
| 정책브리핑 보도자료 | ~~RSS~~ **2026-07-01 중단** | R3 | - | **대체 필요** → 부처별 보도자료 API·정책뉴스 API |
| 네이버 뉴스 검색 | 질의형, NAVER API HUB | R4 | 네이버 클라우드 계정 + API HUB 앱 | **조건부** — 약관상 AI 입력 금지·저장 21일 상한 → 설계 반영 필요(4절) |
| 빅카인즈 (언론재단) | 질의형 | R4 | 기관 협약 | 후보로만. 공공기관·연구단체 API 제공 사례는 있으나 신청 조건 미확인 |

## 2. 주기 수집형 (질의어가 밖으로 나가지 않음)

### 2.1 기상특보 — 기상청_기상특보 조회서비스 [확인]
- 출처: https://www.data.go.kr/data/15000415/openapi.do (수정 2026-11-25)
- 호출: `https://apis.data.go.kr/1360000/WthrWrnInfoService/<기능>` · REST · JSON/XML · 실시간 갱신 · 무료
- 라이선스: **공공누리 제1유형(출처표시)** — 덱에 그대로 인용 가능
- 요청 변수: `ServiceKey`(필수), `pageNo`, `numOfRows`, `dataType`(XML 기본/JSON), `stnId`(지점), `fromTmFc`·`toTmFc`(yyyymmdd)
- 기능: 기상특보목록·통보문, 기상정보목록·문, 기상속보, 예비특보, 특보코드, **특보현황(최근 7일)**
  - 통보문 응답: `tmFc`·`tmSeq`·`t1`(제목)·`t2`(해당구역)·`t3`(발효시각)·`t4`(내용)·`t6`(발효현황)·`t7`(예비특보)
  - 특보코드 응답: `areaName`·`warnVar`(1 강풍·2 호우·3 한파·4 건조·5 폭풍해일·6 풍랑·7 태풍·8 대설·9 황사·12 폭염)·`warnStress`(0 주의보·1 경보)·`command`(발표·해제·연장…)·`startTime`·`endTime`
- 호출 확인(2026-12-04): `getPwnStatus`(특보현황)·`getWthrWrnList`(특보목록, `stnId=108`) → `resultCode 00`, JSON 응답
- 확인할 것 [미확인]: 개발/운영 일일 트래픽 한도
- 대안: 기상청 API허브 `https://apihub.kma.go.kr/api/typ01/url/wrn_now_data.php` 등(키 `authKey`, 별도 가입·연락처 인증 필수). 1차는 공공데이터포털 쪽 하나로.

### 2.2 긴급재난문자 — 행정안전부_긴급재난문자 [확인 — 2026-12-08 실제 호출]
- 출처: https://www.data.go.kr/data/15134001/openapi.do (제공형태 LINK → 안전데이터포털), https://www.safetydata.go.kr/disaster-data/view?dataSn=228
- 제공: 안전데이터포털(safetydata.go.kr) 오픈API, JSON, 실시간, 무료. **회원가입·활용신청 필요, 키는 공공데이터포털 키와 별개** [2차]
- 라이선스: 공공데이터포털 표기 **제4유형(출처표시·상업이용금지·변경금지)**, 안전데이터포털 상세는 "공공기관 제공 시 3유형" — 표기가 엇갈림. **보수적으로 4유형으로 다룬다: 문자 본문은 고치지 않고 원문 그대로 인용**
- 호출 [2차]: `https://www.safetydata.go.kr/V2/api/DSSP-IF-00247` · 변수 `serviceKey`·`pageNo`·`numOfRows`·`crtDt`·`rgnNm`
  - 응답 필드 [2차]: `SN`·`CRT_DT`(발송 시각)·`MSG_CN`(본문)·`RCPTN_RGN_NM`(수신 지역)·`EMRG_STEP_NM`(위급재난·긴급재난·안전안내)·`DST_SE_NM`(재난 구분)
  - 주의 [2차]: 날짜 조건 없이 부르면 오래된 자료가 나옴 → `crtDt` 항상 지정. 발송 후 약 10분 뒤 반영, 응답 순서 일정하지 않음
- 옛 서비스 '행정안전부_재난문자방송 발령현황'은 폐기 예정 → 쓰지 않는다
- 실제 호출로 확인 [2026-12-08]: `returnType=json`, `crtDt`는 월(`YYYYMM`)·일(`YYYYMMDD`) 둘 다 됨. 응답은 `{header:{resultCode:'00'}, body:[…], totalCount, pageNo, numOfRows}`, 필드에 `EMRG_STEP_ID`·`DST_SE_ID`·`RCPTN_RGN_ID`·`REG_YMD`·`MDFCN_YMD`도 있음. 발송 시각 형식 `YYYY/MM/DD HH:MM:SS`. 하루 30~170건 안팎
- PREP 구현(P-39): 30분마다 오늘·어제(`crtDt` 일 단위, 100건씩 5쪽까지) — 날짜·키만 보냄. 실종자 문자(개인정보)는 받지 않음. 덱에는 수신 지역(시군구)과 재난 종류가 맞는 것만 본문 그대로. 문자마다 원문 주소가 없어 링크는 안전데이터포털 자료 안내 쪽
- 확인할 것 [미확인]: 일일 호출 한도 (30분마다 하루 약 100~500회)

### 2.4 제품 리콜 — 국가기술표준원 제품안전정보센터(SafetyKorea) [확인 — 2026-12-08 실제 호출]
- 출처: 설명서 「Open API 인터페이스 설계서 v2.1」(사용자 제공, 2026-10-16). 공공데이터포털 15116894는 이 서비스로 연결(LINK)될 뿐 키가 별개
- 인증: 발급받은 서비스 ID를 **HTTP 머리글 `AuthKey`**로 (주소에 넣지 않음). 등록한 공인 IP에서만(아니면 결과코드 4001)
- 호출: `GET https://www.safetykorea.kr/openapi/api/recall/recallList.json?conditionKey=…&conditionValue=…` — 설명서는 http로 적혀 있으나 **https도 됨 → https만 쓴다**(키가 평문으로 오가지 않게)
  - `conditionKey`: all · barcodeNum · recallProductName · recallBrandName · recallModelName · certNum · publishDate(`YYYYMMDD`·`YYYYMM` 둘 다 됨). `all`은 `conditionValue=all`이어야 함(빈 값이면 4005)
  - 설명서는 "최대 1,000줄"이라 하나 실제 `all`은 전체 4,330건(2012-03~2026-12, 약 5.8MB, 2초)
  - 응답: `resultCode`(2000 성공·2004 자료 없음·4000 키·4001 IP·4005 변수·5000 서버), `resultMsg`, `resultData`[] — `recallUid`·`recallProductName`·`recallBrandName`·`recallModelName`(콤마 구분)·`recallTypeName`·`makerName`·`recallCmpnyName`·`productItemName`·`publishDate`(YYYYMMDD)·`harmDscr`(제품 결함)·`accidentCaseDscr`(위해 정보)·`publishActionDscr`(소비자 행동요령)·`recallFiles` 등
- 리콜마다 공개 쪽: `https://www.safetykorea.kr/recall/ajax/recallBoard?recallUid=…`
- 이용 조건: 공공데이터포털 표기 '이용허락범위 제한 없음'. 설명서 — 위해제품 식별·관리 목적, 운영에 지장을 주면 제한. 그래도 본문은 고치지 않고 그대로 보인다
- PREP 구현(P-40): 하루 한 번 `all`로 전체 목록(검색어 없음) → 로컬 암호화 저장. 덱은 공개 칸(제품·제조사·모델)으로 로컬에서 고름 — 제품명이 밖으로 나가지 않는다

### 2.5 자동차 리콜 — 한국교통안전공단_차종별 리콜대수 (공공데이터포털 파일데이터 15125831) [확인 — 2026-12-09 실제 받기]
- 제품안전정보센터 목록에는 자동차 리콜이 없다(국토부 소관) → 차량 화재 덱에 리콜이 비던 문제. 샅샅(D-48 `recall_car`)과 같은 출처
- 연 1회 갱신 CSV(제작자·차명·생산기간·리콜개시일·리콜대수·리콜사유), 2012년부터 누적, 약 4MB·13,561줄. 이용허락 제한 없음, **인증키 없음**
- 받기: 포털 '다운로드' 단추와 같은 GET 세 번 — 상세 화면(`/data/15125831/fileData.do`, 파일 번호) → `/tcs/dss/selectFileDataDownload.do`(파일 정보 JSON) → `/cmm/cmm/fileDownload.do`(CSV, CP949). 보내는 것은 데이터셋 번호뿐. 샅샅이 하는 `check-limit.json`(POST, 캡차 확인)은 건너뜀 — PREP 외부 HTTP는 GET만
- 한계: 올해 리콜은 다음 해 공개 때 들어온다. 차량별 대상 여부는 자동차리콜센터(car.go.kr) — 덱에 링크만
- PREP 구현(P-42): 주 한 번 받아 로컬 암호화 저장, 같은 리콜(제작자·개시일·사유)의 차명은 한 건으로. 덱은 차량일 때 모델 칸 낱말이 차명에 든 것만, 사유에 '화재'가 든 리콜을 앞에

### 2.3 정책브리핑 보도자료 → 대체
- **정책브리핑 RSS는 2026-07-01 중단** [확인] — https://m.korea.kr/etc/noticeView.do?newsId=132038885 "중단사유: 콘텐츠 저작권 등 권리 보호에 따른 제공방식 변경". 공지에 대체 API 안내 없음. 보도자료는 부처에서 연계로 자동 유입되는 자료라고 적혀 있음
- 대체 후보 [확인]:
  | 데이터 | 호출 | 변수 | 라이선스 |
  |---|---|---|---|
  | 문화체육관광부_정책브리핑_정책뉴스 (15095335) | `https://apis.data.go.kr/1371000/policyNewsService2` (XML) | `serviceKey`·`startDate`·`endDate` | 1유형 |
  - 정책뉴스 호출: `…/policyNewsService2/policyNewsList2?serviceKey&startDate&endDate`(yyyymmdd) → `resultCode 0`, XML(2026-12-04, 3일 33건). 기사 필드: `NewsItemId`·`Title`·`DataContents`(HTML 본문)·`MinisterCode`(부처)·`ApproveDate`·`ModifyDate`·`OriginalUrl`·`KoglType`·`ContentsType`·`ContentsStatus`·`GroupingCode`
  - **기사마다 공공누리 유형(`KoglType`)이 다름** → 커넥터는 유형을 함께 저장하고, 1유형이 아니면 본문을 고치지 않고 제목·링크 위주로 표시(정책브리핑 공지: "공공누리가 부착되지 않은 자료는 담당자와 협의")
  | 과학기술정보통신부_보도자료 (15074632) | `https://apis.data.go.kr/1721000/msitpressreleaseinfo` | `serviceKey`·`pageNo`·`numOfRows` (날짜 조건 없음) | 제한 없음 |
  | 재정경제부_보도자료 (15162042) | `https://apis.data.go.kr/1053000/brief` | `serviceKey`·`start_date`·`end_date` | 1유형 |
- 재난 회의에 필요한 것은 **행정안전부·소방청·산림청·기상청 등 재난 부처 보도자료**인데, 이들 부처의 보도자료 API 제공 여부는 [미확인]. 정책뉴스 API는 "정책뉴스"(기사)이지 보도자료 원문이 아님
- 1차 제안: 정책뉴스 API로 시작하고, 재난 부처 보도자료 API는 커넥터 작업 때 공공데이터포털에서 부처별로 확인(없으면 그 부처 누리집 RSS가 공공누리 표시와 함께 제공되는지 확인)

## 3. 질의형 (사건 낱말이 밖으로 나감)

### 3.1 네이버 뉴스 검색 — NAVER API HUB
- 이관 [확인]: 검색 API는 developers.naver.com → **네이버 클라우드 NAVER API HUB**로 옮겨짐. 개발자센터 키는 HUB에서 못 씀. [2차] 개발자센터 신규 신청은 2026-07-30(31)에 중단, 기존 이용자 유예 2027-06-30 → **새로 쓰려면 HUB뿐**
- 키 [확인]: 네이버 클라우드 플랫폼 계정 → 콘솔 NAVER API HUB → 이용 신청·약관 동의 → Application 등록 → Client ID/Secret
- 호출 [확인]: `GET https://naverapihub.apigw.ntruss.com/search/v1/news` · 머리글 `X-NCP-APIGW-API-KEY-ID`·`X-NCP-APIGW-API-KEY` · 변수 `query`·`display`(1~100)·`start`(1~1000)·`sort`(sim|date)
  - 호출 확인(2026-12-04): HTTP 200, `total`·`items` 정상
  - 응답: `items[]`의 `title`·`originallink`·`link`·`description`·`pubDate` (`title`·`description`에 `<b>` 강조 태그)
- 한도·요금 [확인, 문서끼리 엇갈림]: 뉴스 문서는 "하루 25,000회", 개요 FAQ는 "검색 카테고리 통합 월 최대 775,000건"; 키당 50 RPS. **현재 한시적 무료, 유료 전환 시 사전 공지(종량제)**
- 약관 — 일반조건 (2026-06-25판 원문 [확인], https://xv-ncloud.pstatic.net/images/provision/ 의 API HUB 약관 PDF)
  - 7.3③ 허용 범위를 넘는 "복제, 저장(캐시 행위 포함), 가공, 배포" 금지 · ④ 결과 화면과 함께 광고 금지 · ⑥ API 서비스를 제3자에게 다시 제공 금지
  - 검색 특약 2.1 "검색결과를 독립적으로 노출하여야 하며, 검색결과의 앞, 뒤, 중간 등에 다른 내용을 삽입하거나 왜곡할 수 없고 … URL 등 … 임의로 수정 및 변조해서는 안 됩니다"
- 약관 — 검색 특약 개정 (개발자센터 2026-09-07, HUB 2026-09-20 시행) [2차: 기사 4곳·개발자 정리, 공식 원문은 자동 접근이 막혀 못 읽음]
  - **AI에 입력하거나 학습·개선·평가·노출에 활용 금지** — 질문마다 검색 결과를 불러와 LLM 답을 만드는 방식(RAG)도 포함
  - **복사·저장·캐싱 금지**, 예외: 서버는 서비스 연속성에 필요한 이력 조회 목적에 한해 **최대 21일**, 기기는 24시간 또는 새 질의 중 짧은 쪽
  - 독립·무가공 노출, **네이버 검색결과 출처 표시와 원문 링크**, 광고·수익화 금지, 제3자 제공·판매 금지

### 3.2 빅카인즈 (한국언론진흥재단) [2차]
- 공공기관·연구단체 48곳이 API로 업무 활용(2023년 말 보도), 언론사 무상 지원 사례. 신청 자격·약관·AI 이용 조건은 [미확인] → 네이버 조건이 맞지 않을 때 문의할 후보

## 4. PREP 설계에 미치는 영향 (결정 필요)

1. **뉴스 결과는 LLM에 넣지 않는다** — 현재 설계(외부는 별도 구획, 내부와 섞어 문장을 만들지 않음)와 맞다. 다만 아래 둘은 LLM 없이 해야 한다
   - checkpoint의 "R4가 공식 자료와 다른 수치" 감지(ARCHITECTURE 4.1 신뢰 낮음): 뉴스 결과를 LLM으로 비교할 수 없다 → "언론 보도를 넣을까요?" 정책 질문만 하거나, 코드(숫자 추출)로 비교 — 코드 비교가 약관상 "가공"인지는 불명확
   - 덱 화면: 제목·설명·링크를 **고치지 않고** 목록으로, "네이버 뉴스 검색 결과" 표시와 원문 링크. `<b>` 태그 처리(제거 vs 굵게 표시)는 화면 렌더링으로만
2. **보관 기간 충돌** — 덱 보관 30일(Q3) > 네이버 허용 21일 → **결정(P-09): 네이버 결과는 수집 시각부터 21일 뒤 자동 삭제**, 덱에는 "보관 기간 지나 삭제됨, 다시 검색" 표시. 보낸 낱말·시각은 덱과 함께 남김
3. **내보내기(HWP·PDF)를 유관기관에 배포** — 뉴스 결과가 들어가면 "제3자 제공"에 걸릴 수 있음(불명확). → **결정(P-09): 내보내기의 뉴스 구획은 제목·원문 링크만**(요약·설명문 넣지 않음)
4. **재난문자 4유형(변경금지)** — 문자 본문은 원문 그대로 인용만, LLM 요약 금지. 기상특보·정책뉴스(1유형)는 출처 표시 조건으로 사용
5. 키 세 벌 필요: 공공데이터포털(기상특보·보도자료), 안전데이터포털(재난문자), 네이버 클라우드(뉴스). 모두 `.env`에, 사용자가 직접 발급 (6절)

## 6. 키 발급 (사용자가 직접, 값은 `.env`에만)

| 키 | 가입·발급 | 활용 신청할 데이터 | `.env` 이름 |
|---|---|---|---|
| 공공데이터포털 인증키 | https://www.data.go.kr 회원가입 → 아래 데이터 페이지에서 **[활용신청]**(신청해야 키가 생김) → 마이페이지 → 데이터 활용 → Open API → 활용신청 현황 → 상세보기 → 서비스정보의 일반 인증키(Decoding을 `.env`에) | 기상특보 https://www.data.go.kr/data/15000415/openapi.do · 정책뉴스 https://www.data.go.kr/data/15095335/openapi.do | `PREP_DATA_GO_KR_KEY` |
| 안전데이터포털 인증키 | https://www.safetydata.go.kr (회원가입 → 오픈API 활용 신청) | 긴급재난문자 https://www.safetydata.go.kr/disaster-data/view?dataSn=228 | `PREP_SAFETYDATA_KEY` |
| 제품안전정보센터(SafetyKorea) OpenAPI 인증키 | https://www.safetykorea.kr 에서 OpenAPI 신청 → 서비스 ID(인증키) 발급. **사용할 PC의 공인 IP를 함께 등록**(다른 IP면 4001) | 국내 리콜 목록 — 설명서 「Open API 인터페이스 설계서 v2.1」(2026-10-16) | `PREP_SAFETYKOREA_KEY` |
| 네이버 클라우드 NAVER API HUB | 가입 https://www.ncloud.com → 콘솔 https://console.ncloud.com → NAVER API HUB 이용 신청 → Application 등록(검색 API) → 인증 정보 | 상품 안내 https://www.ncloud.com/product/applicationService/NAVERAPIHUB · 사용 가이드 https://guide.ncloud-docs.com/docs/apihub-overview | `PREP_NAVER_CLIENT_ID` · `PREP_NAVER_CLIENT_SECRET` |

- 공공데이터포털은 활용 신청이 승인돼야 키가 보이고 동작한다(자동승인 / 심의승인 보통 2~3일). 키는 1인 1개라 여러 데이터에 같은 키를 쓴다.
- 키를 넣는 것만으로는 외부 연결이 생기지 않는다 — `PREP_EXTERNAL_SOURCES` 허용 목록에 출처 이름을 넣어야 커넥터가 동작한다.

## 5. 출처 이름 (설정 `PREP_EXTERNAL_SOURCES`에 쓸 커넥터 이름 제안)

| 이름 | 출처 | 방식 | 등급 |
|---|---|---|---|
| `kma_warning` | 기상청 기상특보 | 주기 수집 | R3 |
| `safety_sms` | 행안부 긴급재난문자 | 주기 수집 | R3 |
| `policy_news` | 정책브리핑 정책뉴스 | 주기 수집 | R3 |
| `naver_news` | 네이버 뉴스 검색 | 질의형 | R4 |
| `safety_recall` | 제품안전정보센터 국내 리콜 | 주기 수집(하루 한 번 전체 목록) | R3 |
| `car_recall` | 한국교통안전공단 차종별 자동차 리콜 | 주기 수집(주 한 번 공개 파일, 키 없음) | R3 |

## 출처
- 기상특보: https://www.data.go.kr/data/15000415/openapi.do · https://apihub.kma.go.kr/llms.txt
- 재난문자: https://www.data.go.kr/data/15134001/openapi.do · https://www.safetydata.go.kr/disaster-data/view?dataSn=228 · https://github.com/Baw-Appie/DisasterAlert/issues/13 (2차)
- 정책브리핑: https://m.korea.kr/etc/noticeView.do?newsId=132038885 · https://www.data.go.kr/data/15095335/openapi.do · https://www.data.go.kr/data/15074632/openapi.do · https://www.data.go.kr/data/15162042/openapi.do
- 네이버: https://api.ncloud-docs.com/docs/naver-api-hub-search-news.md · https://api.ncloud-docs.com/docs/naver-api-hub-overview.md · https://guide.ncloud-docs.com/docs/apihub-migration.md · API HUB 약관 PDF(2026-06-25판) · (2차) https://waffleboard.io/blog/naver-search-api-terms-ai-ads-storage · https://newsway.co.kr/news/view?ud=2026090215314059117 · https://www.dataeconomy.co.kr/news/articleView.html?idxno=42307 · https://github.com/HITENEKEN/blog-auto-poster/issues/27
- 빅카인즈: https://www.journalist.or.kr/m/m_article.html?no=59280 (2차)
