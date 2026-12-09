# ARCHITECTURE: PREP 시스템 구조

> 무엇을 만드는지는 `PRD.md`, 보안 요구는 `SECURITY.md`를 따른다. 기술 선택의 이유는 `DECISIONS.md`에 남긴다.
> 표기: **[확정]** 합의된 원칙 · **[권장]** 기본 구현안(검증 후 확정) · **[검증]** 실험으로 결정

---

## 1. 설계 원칙

1. **샅샅은 API로만** — 검색·근거·원문 검증은 샅샅의 일. PREP은 샅샅 DB·색인을 직접 열지 않는다. 서버가 옮겨 가도 주소만 바뀐다. [확정]
2. **질문 설계자 + 편집자** — PREP의 핵심은 "무엇을 물을지"와 "어떻게 엮을지". 근거 찾기를 다시 구현하지 않는다. [확정]
3. **정해진 흐름 위의 에이전트** — 자유롭게 도구를 고르는 자율 에이전트가 아니라, 정해진 단계(계획 → 조사 → 점검 → 작성 → 검증) 안에서 LLM이 판단한다. 동작을 예측·시험할 수 있게. [확정]
4. **묻는 것은 사람, 정하는 것도 사람** — 갈림은 추측으로 메우지 않고 사용자에게 묻거나 "확인 필요"로 남긴다. [확정]
5. **내부 우선, 외부는 구획** — 외부 자료는 등급과 함께 별도 구획. 내부와 섞어 문장을 만들지 않는다. 내부 내용은 외부로 나가지 않는다. [확정]
6. **틀은 설정** — 회의 종류별 덱 구성은 `templates/*.yaml`. 코드 수정 없이 회의 종류 추가. (샅샅의 도메인 팩과 같은 생각) [확정]

## 2. 전체 구성

```
 [브라우저]  개요 입력 · 진행 보기 · 질문 카드 · 덱 보기 · 내보내기
     │ HTTPS (Tailscale Funnel)
     ▼
 web ─ FastAPI (127.0.0.1:8002) · 로그인 · 감사 로그 · 진행 스트림(SSE)
     │
     ▼
 agent ─ 덱 작업(job) 상태 기계
     │   intake → plan → research → checkpoint ⇄ (사용자 답) → compose → verify → done
     │
     ├─▶ client (샅샅) ──HTTP(루프백, 서비스 토큰)──▶ 샅샅 화재 :8000 · 샅샅 행정 :8001
     ├─▶ sources ─ 외부 공개 자료 (주기 수집형 → 로컬 저장 / 질의형 → 동의 후)
     ├─▶ models ─ 로컬 LLM (Ollama gemma4:31b — 샅샅과 같은 모델을 공유)
     ├─▶ store ─ 암호화 저장 (덱·질문·외부 수집 본문)
     └─▶ export ─ PDF · HWPX(한글 자동화)
```

## 3. 기술 스택

| 영역 | 선택 | 상태 |
|---|---|---|
| 언어 | Python 3.11+ | [확정] |
| 웹 | FastAPI + uvicorn, 정적 HTML/JS (CDN 없음), 진행은 SSE | [권장] 샅샅과 같게 |
| LLM | Ollama gemma4:31b (샅샅 답변 모델과 같은 모델 → GPU에 하나만 올림) | [권장] |
| 구조 출력 | Ollama JSON 스키마 출력 (계획·점검·작성 모두 JSON) | [권장] |
| 저장 | SQLCipher + AES-GCM 파일 — 샅샅 `store`·`security` 모듈을 라이브러리로 공유 | [확정] P-06 |
| 인증 | 샅샅 `security.auth`(argon2id 계정·세션·잠금·속도 제한) 공유 | [확정] P-06 |
| 샅샅 연동 | HTTP + 서비스 토큰 (`Authorization: Bearer`) + 요청자 머리글 | [확정] |
| 외부 수집 | 표준 라이브러리 HTTP, 출처 허용 목록 | [권장] |
| 내보내기 | 한글 자동화로 HWPX를 만들고 같은 문서를 PDF로 저장(문서 끝 미주) · 핵심 문구 굵게 + 원문 발췌·관련 그림(`export/material.py`) · 그림은 덱을 만들 때 골라 두고 화면·내보내기가 함께 씀 · 파일 이름은 틀 `file_name`, 제목은 `heading`(공개 칸) · 한글이 없으면 화면 인쇄 | [확정] P-19·P-32·P-33·P-37 |

## 4. 에이전트 흐름

덱 하나 = 작업(job) 하나. 단계마다 상태를 암호화 DB에 저장 → 서버를 재시작해도, 사용자가 질문에 나중에 답해도 이어서 한다.

| 단계 | 하는 일 | LLM | 샅샅 |
|---|---|---|---|
| **intake** | 개요에서 틀의 필수 정보 칸 채우기(장소·제품·재난 이름·지역·단계·일시), 빈 칸 표시 | JSON 추출 | - |
| **plan** | 섹션별 하위 질문: 틀의 기본 질문을 개요에 맞게 채우고 보강(섹션당 1~3개) | JSON 생성 | - |
| **research** | 하위 질문마다 샅샅 답변·검색 호출 (틀이 정한 서버) → 근거 묶음. 근거 0건이면 질문을 바꿔 한 번 더(P-21). 틀 섹션 `recent_days`보다 오래된 문서만 근거인 문장은 본문에서 빼 '기간 밖 자료'로 그 섹션에 접어 둔다(날짜 모르는 문서 포함 P-32, 개요가 과거 사례를 찾으면 제한을 풂, P-31). 틀 섹션 `pick_docs`면 검색 상위 문서(보고 묶음은 최종보)를 제목으로 다시 묻기(P-28) | 바꿔 묻기 | 답변·검색 |
| **external** | 실시간(외부) 구획: 공개 칸으로 만든 검색어를 허용 목록 출처로(auto 바로 / confirm 허락 후). 결과는 문장이 되지 않고 LLM에 들어가지 않음. 뉴스는 규칙으로 거름(관련 낮음·중복·오래됨·5건까지, P-32) | - | - |
| **checkpoint** | 갈림·부족·신뢰 점검 → 질문 카드 (아래 4.1) | 판정 보조 | 필요 시 추가 검색 |
| **compose** | 섹션별로 샅샅이 검증한 문장을 고르고 다듬기. 외부 자료는 실시간 구획에만. 지난 사건 섹션은 문서별로 묶어 한 문서 최대 2문장·최종보 하나 이상(P-30) | JSON 생성 | - |
| **verify** | 문장마다 근거 확인, 숫자·고유명사가 근거 안에 그대로 있는지, 실패 → "확인 필요". 끝에 참고 그림 고르기(P-37) | 그림 주제 판정 | 근거 글 조회 |

### 4.1 점검(체크포인트) — 언제 묻는가

| 종류 | 감지 방법 | 질문 예 | 기본값 |
|---|---|---|---|
| 값 갈림 | 같은 항목 값을 근거별로 뽑아(LLM 추출 + 숫자 정규화) 서로 다르면. 보고 차수(모델이 비우면 근거 제목에서)로 가장 최근이 정해지면 묻지 않고 그 기준 + '확인 필요'에 안내(P-26), 다른 사건(보고 묶음) 값은 갈림 아님, 지난 사건 섹션은 모두 표시 + 안내(P-29), 아니면 질문 | "피해 면적은 최종보 기준으로 정리했습니다. 이전 보고 시점의 값이 필요하시면 '답하기'로" / 차수로 안 갈리면 "어느 기준으로?" | 가장 최근·공식 |
| 대상 갈림 | 상위 근거가 서로 다른 대상(사건명·제품 모델·지역)으로 묶이고, 각 묶음이 비슷한 비중 | "같은 제품군 모델 3개가 나옵니다. 모델명을 아시나요?" | 모두 포함 + 표시 |
| 정보 부족 | 틀의 필수 칸이 비었고, 그 칸에 따라 조사 결과가 달라질 때만 | "재난 대응 단계를 알려 주세요" | 칸 없이 진행 |
| 신뢰 낮음 | 근거가 R2(AI 판독·낮은 등급)뿐이거나, 외부 R4·R5가 공식 자료와 다를 때 | "이 내용은 AI가 스캔 이미지에서 읽은 글자뿐입니다. 넣을까요?" | 틀 정책 |
| 외부 조회 | 틀이 `confirm`일 때(화재 감식 브리핑) | "뉴스 검색에 '○○동 김치냉장고 화재'를 보냅니다. 괜찮을까요?" | 보내지 않음 |

- 질문은 **답에 따라 덱이 달라질 때만**. 양쪽 다 덱에 넣어도 되는 갈림은 묻지 않고 둘 다 표시.
- 한 번에 최대 3개, 중요도 순. 나머지는 기본값 적용 + "확인 필요".
- 질문 카드에는 갈리는 근거 양쪽(문서·쪽 미리보기)을 함께 보여 준다 — 사용자가 판단할 재료.
- 사용자가 답하면 영향받는 섹션만 research → compose → verify 다시.

### 4.2 자료 등급 (신뢰 등급)

| 등급 | 내용 | 샅샅에서의 근거 |
|---|---|---|
| R1 | 내부 원문 (원문 인용, 등급 높은 문서) | 답변 문장 kind=원문 인용, 문서 등급 |
| R2 | 내부 AI 판독(OCR·그림 설명) 또는 AI 요약만, 낮은 등급 문서(개인 메모 등) | 쪽의 OCR·그림 설명 표시, 문서 등급 |
| R3 | 외부 공공 공식 (정부 보도자료, 재난문자, 기상특보, 리콜) | 외부 출처 설정 |
| R4 | 외부 언론 보도 | 외부 출처 설정 |
| R5 | SNS·커뮤니티 | 외부 출처 설정 (P2) |

덱 틀이 등급별 기본 정책(포함 / 묻기 / 제외)을 정한다. 덱 화면에서 문장·근거마다 등급 표시.

## 5. 샅샅 API 계약 (샅샅 저장소에 추가할 것)

| 항목 | 내용 | 샅샅 상태 |
|---|---|---|
| 서비스 토큰 인증 | `Authorization: Bearer sst_…` → 서비스 세션. 샅샅은 해시만, PREP은 `.env`에. CSRF 머리글 불필요 | **있음** (샅샅 D-45) |
| 요청자 | `X-On-Behalf-Of: <PREP 사용자>`(계정 이름 규칙) → 샅샅 감사 로그에 `svc:prep/<사용자>` | **있음** |
| 속도 제한 | `svc_*` 한도(사람의 5배) | **있음** |
| 답변 | `POST /api/answer` (문장·근거 번호·원문 인용/AI 요약) | 있음 |
| 검색 | `GET /api/search` — 쪽마다 `snippet_source`(text·ocr·figure), 문서 날짜 `doc_date`·`date_source`(샅샅 D-46, 답변 근거·쪽 API에도). 문서 등급은 샅샅이 아직 매기지 않음 | 일부 있음 |
| 근거 글 | `GET /api/page/{doc}/{p}` — 쪽 글(`text`)·AI 판독(`ocr`)·그림 설명(`figure`). 검증과 R2 판단에 씀(답변 근거에는 `snippet_source`가 없음) | **있음** |
| 원본 링크 | `/view?doc=…&p=…` (사용자가 샅샅에도 로그인돼 있어야, Q2) | 있음 |
| 리콜 | 샅샅이 아니라 PREP이 제품안전정보센터 리콜 목록을 직접 받아 둠(P-40, 외부 구획 R3) | 해당 없음 |

## 6. 외부 실시간 자료

| 방식 | 설명 | 외부로 나가는 것 | 1차 |
|---|---|---|---|
| 질의형 | 뉴스 검색 API 등에 사건 낱말로 검색 → 결과(제목·요약·링크·시각) | 개요의 공개 낱말 | P0 (P-07) |
| 주기 수집형 | 공개 목록(RSS·공공 API)을 정해진 주기로 받아 로컬 암호화 저장 → PREP 안에서 검색 | 없음(정해진 목록 요청뿐) | P0 |

- 출처(조사 결과 `SOURCES.md`, Q4): 질의형 — 네이버 뉴스 검색(NAVER API HUB, R4) / 주기 수집형 — 기상청 기상특보, 행정안전부 긴급재난문자, 정책브리핑 정책뉴스·부처 보도자료 API(정책브리핑 RSS는 2026-07 중단). (화재) 리콜은 제품안전정보센터(SafetyKorea) 국내 리콜 전체 목록을 하루 한 번 받아 두고 제품·제조사·모델 칸으로 로컬에서 고른다(P-40).
- 네이버 검색 약관: 결과를 **LLM에 넣지 않는다**(점검·작성 단계 포함), 고치지 않고 출처·원문 링크와 함께 독립 표시, 수집 21일 뒤 삭제, 내보내기에는 제목·원문 링크만(P-09). 재난문자는 공공누리 4유형(변경금지) → 원문 그대로 인용만.
- 외부 본문은 R3~R5 등급과 함께 저장, 덱 보관 기간과 같이 지움.
- **외부 질의어 만들기** (`sources/query.py` 한 곳에서만):
  - 재료는 intake가 개요에서 뽑은 칸 중 공개 칸(사건·재난 이름, 지역(시군구까지), 제품·브랜드·모델명)뿐
  - 개인정보 패턴(사람 이름 칸, 번지·동호수, 전화·주민·차량번호) 자동 제거
  - 샅샅 결과(문장·문서 이름)는 재료로 쓸 수 없게 함수 입력 자체를 막고, 자동 테스트로 표식 검사
  - 틀 설정 `external_query: auto | confirm | off` — 재난 회의 auto, 화재 감식 브리핑 confirm(감식 전 사건은 비공개일 수 있음)
  - 보낸 낱말은 덱 화면("외부 검색에 쓴 낱말")과 감사 로그에

## 7. 데이터 모델

```
Deck         id, owner, template, title, overview, slots{}, policy{등급별}, status,
             created_at, updated_at, expires_at
Step         deck_id, stage, status, started_at, finished_at, note(숫자만)
SubQuery     id, deck_id, section, text, target(satsat:fire|satsat:admin|external:<src>), status
Evidence     id, deck_id, origin, doc_id, page_no, title, tier(R1~R5), kind(원문|AI요약|외부),
             url, published_at, fetched_at
Question     id, deck_id, kind(값갈림|대상갈림|부족|신뢰|외부), prompt, options[], default,
             evidence_ids[], answer, answered_at
Sentence     id, deck_id, section, order, text, evidence_ids[], tier, verified, moved_to_check
ExternalItem id, source, url, title, published_at, fetched_at, body(암호화), tier
AuditLog     ts, user, action(login|deck|answer_question|external_query|export), target, ip
```

## 8. 덱 틀 (`templates/*.yaml`)

실제 틀: `templates/fire-briefing.yaml` · `disaster-meeting.yaml`, 새 회의 종류는 `_example.yaml`을 복사. 규칙은 `src/prep/templates.py` 머리말과 P-10.

```yaml
name: fire-briefing              # 파일 이름과 같게
title: 현장 감식 전 브리핑
satsat: [fire, admin]            # 부를 샅샅 서버 (PREP_SATSAT의 이름)
slots:                           # 개요에서 뽑을 칸. public만 외부 질의어 재료
  - {key: place, label: 장소 유형, required: true, public: true}
  - {key: product, label: 관련 제품, public: true, ask_if_split: true}
  - key: fuel                    # 차량일 때만 묻는 선택형 칸 (차종·제조사·모델명도 같은 방식, P-27)
    label: 연료 방식
    ask_if_missing: true
    ask_when: product
    ask_when_terms: [승용차, 버스, 트럭, 오토바이, 전기차]
    choices: [{label: 전기차, value: 전기차, terms: [전기차]}, {label: "내연기관(디젤)", value: 디젤, terms: [디젤, 경유]}]
  - {key: ignition, label: 발화 추정 부위}
sections:                        # internal: 샅샅 하위 질문 1~3개 / live: 외부(틀당 하나)
  - key: hypotheses
    title: 확인할 발화 가설과 볼 것
    satsat: [fire]
    queries: ["{product} 화재 감정 SOP 확인할 점", "{place} {ignition} 발화 시 전기적 특이점"]
  - key: recall                  # 공식 리콜 목록(외부 R3)은 이 섹션 안 위에 따로, 실시간 구획에서는 빠짐 (P-43)
    title: 제품 리콜
    external: [safety_recall, car_recall]
    queries: ["{product} {model} 리콜"]
  - {key: live, title: 실시간 상황(외부), kind: live}
policy: {R1: include, R2: include_marked, R3: exclude, R4: ask, R5: exclude}
external_query: confirm          # auto | confirm | off
external_sources: [naver_news]   # prep.sources.CATALOG 이름
news_query: "{region} {place} {product} 화재"   # 질의형 검색어 틀, public 칸만
max_questions: 3
qa:                              # 예상 질문과 답(공통 섹션, 실시간 구획 뒤). 틀 2개 + 계획 보강 1개 (P-20)
  - "{product} 화재는 최근 몇 년간 얼마나 발생했나?"
```

## 9. 디렉터리 구조 (권장)

```
PREP-Deck/
├─ CLAUDE.md
├─ docs/                 PRD, ARCHITECTURE, SECURITY, TASKS, EVALUATION, DECISIONS
├─ src/prep/
│  ├─ web/  agent/  client/(샅샅 API)  sources/  models/  export/
│  ├─ store.py           암호화 저장 (샅샅 Storage + PREP 키)
│  ├─ templates.py       덱 틀 로더
│  ├─ config.py  cli.py
├─ templates/            fire-briefing.yaml · disaster-meeting.yaml · _example.yaml
├─ eval/                 시나리오 평가 스크립트 (시나리오 원문은 git 제외)
├─ tests/
└─ .env.example
```

## 10. 운영

| 일 | 방법 |
|---|---|
| 웹 서버 | 샅샅과 같이 작업 스케줄러로 자동 실행(8002), Tailscale Funnel에 경로 하나 추가 |
| 외부 수집 | 웹 서버 안 스레드가 30분마다(`prep.cli collect`로 한 번 수동). GPU를 쓰지 않는 일만. 받은 자료는 덱 보관 기간과 같이 지움 |
| 덱 정리 | 보관 기간 지난 덱·외부 본문 삭제 (매일) |
| GPU | 샅샅 답변과 같은 gemma4 모델을 공유 — 덱 작업은 질문 사이사이 하나씩 (샅샅의 동시 처리 한계 따름) |
