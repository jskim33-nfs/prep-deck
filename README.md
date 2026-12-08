# PREP — 회의 사전 준비 자료 생성

**PREP**(Pre-meeting Research & Evidence Pack)은 사건 개요 한 줄을 넣으면, 회의에 들고 들어갈 **근거가 달린 준비 자료 한 벌**을 몇 분 안에 만들어 주는 도구입니다.

- 화재 감식 전 유관기관 브리핑, 재난 상황 회의처럼 판단이 오가는 회의 직전에 씁니다.
- 자료 검색은 직접 하지 않고 [샅샅](https://github.com/jskim33-nfs/satsat)(사진·표까지 읽고 근거로 답하는 멀티모달 AI 자료 비서)을 API로 부릅니다.
- PREP이 맡는 일은 무엇을 물을지 정하고, 갈리는 곳은 사람에게 묻고, 근거 있는 문장만 엮는 것입니다.
- 모든 AI는 PC 안(로컬 Ollama)에서만 돕니다.

```
개요 한 줄 ─▶ 정보 뽑기 ─▶ 물어볼 것 정하기 ─▶ 샅샅에서 자료 찾기 ─▶ 실시간 외부 자료
          ─▶ 갈리는 곳 점검(질문 카드) ─▶ 문장 고르기 ─▶ 근거 확인 ─▶ 회의 자료 · 한글(HWPX)·PDF
```

## 특징

- **문장마다 근거**
  - 샅샅이 근거(문서·쪽)와 함께 돌려준 문장만 고르고 다듬습니다. 새 사실을 더하지 않습니다.
  - 숫자·고유명사가 근거 원문에 그대로 있는지 코드가 확인합니다.
  - 확인하지 못한 문장은 "확인 필요"로 옮깁니다. 자료가 없으면 "자료에서 확인되지 않음"이라고 쓰고, 일반 지식으로 채우지 않습니다.
- **갈리면 묻는다**
  - 이럴 때만 질문 카드를 띄웁니다: 덱을 바꿀 정보가 개요에 없을 때(제품 제조사, 누출 물질 등), 같은 제품군의 모델처럼 대상이 갈릴 때, 외부 검색에 낱말을 보내야 할 때.
  - 카드는 한 번에 최대 3개이고, 모든 질문에 기본값이 있습니다. 답을 기다리는 동안에도 끝까지 만들어 두고, 답하면 영향받은 부분만 다시 만듭니다.
  - 피해 숫자처럼 보고 차수마다 다른 값은 묻지 않고 최종보 기준으로 정리합니다.
- **지난 일과 지금 일을 나눔**: '현재 상황' 섹션은 최근 보고만 쓰고, 오래된 보고는 접어서 따로 보여 줍니다.
- **외부 자료는 따로**
  - 기상특보·재난문자·정부 보도자료·제품 리콜·뉴스는 등급(공공 공식·언론)과 함께 외부 구획("실시간 상황(외부)", 화재는 "외부 공개 자료(리콜·뉴스)")에만 넣습니다. 내부 자료와 섞어 문장을 만들지 않습니다.
  - 뉴스 검색 결과는 AI에 넣지 않습니다.
- **참고 그림**: 근거 쪽의 사진·그림을 고른 뒤 로컬 모델이 회의 주제와 맞는지 한 번 더 걸러, 화면과 한글 문서에 두 장씩 넣습니다.
- **기관 보고서 서식으로 내보내기**: 한글 자동화로 HWPX와 PDF를 만듭니다. 핵심 문구는 굵게, 그 아래 근거 원문을 붙이고, 출처는 문서 끝 미주로 모읍니다.
- **새 회의 종류는 설정 파일로**: 섹션·기본 질문·필수 정보·외부 자료 허용 범위를 `templates/*.yaml`로 정합니다. 코드를 고치지 않습니다.

## 보안 설계

자세한 내용은 [docs/SECURITY.md](docs/SECURITY.md)에 있습니다.

- **내부 자료는 밖으로 나가지 않습니다**
  - 샅샅에서 받은 문장·문서 이름은 어떤 외부 요청에도 들어가지 않습니다.
  - 외부 요청을 가로채 표식을 검사하는 자동 테스트로 확인합니다.
- **외부 검색어 통제**
  - 개요에서 뽑은 공개 낱말(재난 이름·시군구·제품명)만 보내고, 사람 이름·번지·전화번호 모양은 지웁니다.
  - 화재 감식 브리핑은 보낼 낱말을 보여 주고 허락받은 뒤에만 보냅니다.
- **저장은 모두 암호화**: 덱·질문 답·외부 수집 본문은 SQLCipher·AES-GCM으로 저장하고, 키는 Windows DPAPI에 둡니다(샅샅 `store`·`security`를 라이브러리로 씀).
- **접근과 로그**
  - 로그인해야 쓸 수 있고, 덱은 만든 사람만 엽니다. 웹 서버는 루프백(127.0.0.1)에만 묶습니다.
  - 로그에는 덱 ID·단계·숫자만 남깁니다.

## 구성

```
src/prep/
  agent/     덱 작업 단계 (intake · plan · research · external · checkpoint · compose · verify)
  client/    샅샅 API 클라이언트 (서비스 토큰 + 요청자)
  sources/   외부 공개 자료 커넥터 (허용 목록, 질의어는 sources/query.py 한 곳에서만)
  models/    LLM 어댑터 (기본 로컬 Ollama)
  export/    한글(HWPX)·PDF 내보내기
  web/       FastAPI + 정적 화면 (CDN 없음, 진행은 SSE)
templates/   회의 종류별 덱 틀 (fire-briefing · disaster-meeting · _example)
eval/        시나리오 평가 스크립트 (시나리오 원문은 저장소에 없음)
tests/       자동 테스트
docs/        PRD · ARCHITECTURE · SECURITY · DECISIONS · EVALUATION · SOURCES · TASKS
```

## 설치와 실행 (Windows)

필요한 것은 다음과 같습니다.
- Python 3.11 이상
- 실행 중인 [샅샅](https://github.com/jskim33-nfs/satsat) 서버와 PREP용 서비스 토큰
- 로컬 Ollama(기본 `gemma4:31b`)
- 한글 내보내기를 쓰려면 한컴오피스 한글

```powershell
py -3.11 -m venv .venv
.venv\Scripts\python -m pip install -e <샅샅 저장소 경로>   # 샅샅 패키지를 먼저 (암호화·인증 공유)
.venv\Scripts\python -m pip install -e ".[dev]"

copy .env.example .env                                     # 샅샅 주소·토큰, 데이터 폴더 등을 채운다
.venv\Scripts\python -m prep.cli key init                  # PREP 마스터 키 (샅샅 키와 별개)
.venv\Scripts\python -m prep.cli key backup --out <PC 밖 경로>
.venv\Scripts\python -m prep.cli user add <이름>           # 계정은 미리 발급
.venv\Scripts\python -m prep.cli serve                     # http://127.0.0.1:8002
```

- 샅샅 서비스 토큰은 샅샅 쪽에서 발급합니다: `python -m satsat.cli --data-dir <샅샅 데이터> token issue prep`
- `PREP_DATA_DIR`는 저장소 밖에 두고, 샅샅 데이터 폴더와 겹치지 않게 합니다(겹치면 거부합니다).
- 외부 실시간 자료는 `PREP_EXTERNAL_SOURCES`에 출처 이름과 키를 넣어야 연결됩니다. 발급 방법은 [docs/SOURCES.md](docs/SOURCES.md)에 있습니다. 비워 두면 외부 연결이 없습니다.

## 테스트

```powershell
.venv\Scripts\python -m pytest                 # 실제 한글 내보내기까지: $env:PREP_TEST_HWP=1
.venv\Scripts\ruff check . ; .venv\Scripts\ruff format .
```

자동 테스트는 다음을 확인합니다.
- 흐름·질문 카드
- 로그인 없이 막힘
- 데이터 폴더에 평문 없음
- 외부 요청에 내부 자료·개인정보가 없음
- 확인이 필요한 틀에서 확인 없이 외부 질의 없음
- 로그에 개요·문장 없음

## 품질 (합성 시나리오 평가)

샅샅 서버와 로컬 모델을 실제로 써서 합성 시나리오 14개로 잰 결과입니다. 실험마다 기록한 표는 [docs/EVALUATION.md](docs/EVALUATION.md)에 있습니다.

| 항목 | 결과 |
|---|---|
| 문장마다 근거 | 100% |
| 심어 둔 갈림을 질문으로 잡음 | 100% (8/8) |
| 근거 없이 지어낸 문장 · 외부로 나간 내부 자료 | 0건 |
| 꼭 들어가야 할 문서 | 85% (23/27) |
| 덱 하나 만드는 시간 | 중앙값 약 87초 |

## 문서

| 문서 | 내용 |
|---|---|
| [PRD](docs/PRD.md) | 무엇을, 왜 — 기능 목록과 완료 기준 |
| [ARCHITECTURE](docs/ARCHITECTURE.md) | 구조·흐름·데이터 모델·샅샅 API 계약 |
| [SECURITY](docs/SECURITY.md) | 보안 필수 조건 |
| [DECISIONS](docs/DECISIONS.md) | 기술·설계 결정 기록 (P-번호) |
| [EVALUATION](docs/EVALUATION.md) | 평가 기준과 실험 기록 |
| [SOURCES](docs/SOURCES.md) | 외부 공개 출처 조사·약관 |
