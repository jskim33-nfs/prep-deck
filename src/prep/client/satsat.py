"""샅샅 HTTP API 클라이언트 (P-03: 샅샅은 API로만, DB·데이터 폴더는 열지 않는다).

- 인증: `Authorization: Bearer sst_…`(서비스 토큰, 샅샅 D-45) + `X-On-Behalf-Of: <PREP 사용자>`
  → 샅샅 감사 로그에 `svc:prep/<사용자>`로 남는다.
- 쓰는 API: 검색 `GET /api/search` · 답변 `POST /api/answer` · 근거 쪽 글 `GET /api/page/{doc}/{p}`.
- 재시도: 연결 실패·시간 초과·502/503/504·429만. 인증(401)·요청 오류(4xx)는 바로 실패.
- 서버가 여럿이면 `SatsatPool.*_all`이 서버마다 따로 받아, 한 서버가 실패해도 나머지 결과는 쓴다.
  모든 서버가 실패하면 부르는 쪽(덱 작업)이 그 섹션만 실패로 둔다.
- 로그에는 서버 이름·API 종류·상태 코드·걸린 시간만 (질의·답변 본문 금지).
"""

from __future__ import annotations

import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, Literal

from prep.config import SatsatServer, Settings

log = logging.getLogger(__name__)

USERNAME_RE = re.compile(r"^[a-z][a-z0-9_.-]{2,31}$")  # 샅샅 계정 이름 규칙과 같게
DOC_ID_RE = re.compile(r"^[0-9a-f]{64}$")
MAX_QUERY_CHARS = 300  # 샅샅 API 한도
SEARCH_TIMEOUT = 30.0
ANSWER_TIMEOUT = 240.0  # 답변은 로컬 LLM 생성이라 길다 (GPU 대기 포함)
PAGE_TIMEOUT = 30.0
RETRY_STATUS = {429, 502, 503, 504}
USER_AGENT = "prep-deck/0.1"

# (method, url, headers, body, timeout) → (status, body bytes). 시험에서 바꿔 끼운다
Transport = Callable[[str, str, dict[str, str], bytes | None, float], tuple[int, bytes]]


# ───────── 오류 ─────────


class SatsatError(Exception):
    """샅샅 호출 실패. 메시지는 화면에 보여도 되는 말만 (본문·토큰 없음)."""

    kind: str = "error"

    def __init__(self, server: str, message: str, status: int | None = None) -> None:
        super().__init__(f"[{server}] {message}")
        self.server = server
        self.status = status


class SatsatNotConfigured(SatsatError):
    kind = "not_configured"


class SatsatUnavailable(SatsatError):
    """연결 안 됨·시간 초과·서버 오류·답변 모델 꺼짐 (재시도 뒤에도)."""

    kind = "unavailable"


class SatsatAuthError(SatsatError):
    kind = "auth"


class SatsatRateLimited(SatsatError):
    kind = "rate_limited"


class SatsatBadRequest(SatsatError):
    kind = "bad_request"


# ───────── 결과 ─────────


@dataclass(frozen=True)
class SearchHit:
    server: str
    rank: int
    doc_id: str
    title: str
    page_no: int
    snippet: str
    snippet_source: str  # text(원문) · ocr(AI 판독) · figure(AI 그림 설명) → 등급 R1/R2 구분
    low: bool = False  # 샅샅 재정렬이 '관련 낮을 수 있음'으로 접은 결과
    group: str = ""  # 유사 중복 묶음 (같은 문서의 다른 판)
    doc_date: str = ""  # 샅샅 문서 날짜 '2025-11-05'·'2025-11'·'2025' (D-46), 모르면 ""

    @property
    def is_ai_read(self) -> bool:
        return self.snippet_source in ("ocr", "figure")


@dataclass(frozen=True)
class SearchResult:
    server: str
    query: str
    hits: tuple[SearchHit, ...]
    expanded_terms: tuple[str, ...] = ()


@dataclass(frozen=True)
class AnswerEvidence:
    n: int
    doc_id: str
    page_no: int
    title: str
    doc_date: str = ""  # 샅샅 문서 날짜 (D-46), 모르면 ""


@dataclass(frozen=True)
class AnswerSentence:
    text: str
    evidence: tuple[int, ...]  # AnswerEvidence.n
    kind: Literal["quote", "summary"]  # 원문 인용 · AI 요약 (샅샅이 검증해서 붙임)


@dataclass(frozen=True)
class Answer:
    server: str
    query: str
    found: bool
    sentences: tuple[AnswerSentence, ...]
    evidence: tuple[AnswerEvidence, ...]
    model: str = ""
    seconds: float = 0.0

    def evidence_of(self, s: AnswerSentence) -> list[AnswerEvidence]:
        by_n = {e.n: e for e in self.evidence}
        return [by_n[n] for n in s.evidence if n in by_n]


@dataclass(frozen=True)
class PageText:
    server: str
    doc_id: str
    page_no: int
    title: str
    text: str  # 원문 글자 (검증 단계에서 숫자·고유명사 대조)
    ocr_text: str = ""  # AI 판독 (원문 아님)
    figure: str = ""  # AI 그림 설명 (원문 아님)
    doc_name: str = ""
    doc_date: str = ""  # 샅샅 문서 날짜 (D-46), 모르면 ""
    image: str = ""  # 쪽 이미지 경로 '/img/<id>' (내보내기 그림, P-32)

    @property
    def has_figure(self) -> bool:
        """샅샅이 이 쪽에서 그림·사진을 보고 설명을 붙였다."""
        return bool(self.figure.strip())


@dataclass
class Multi:
    """여러 서버에 같은 요청: 서버별 결과와 오류를 따로."""

    results: dict[str, Any] = field(default_factory=dict)
    errors: dict[str, SatsatError] = field(default_factory=dict)

    @property
    def all_failed(self) -> bool:
        return not self.results and bool(self.errors)


# ───────── 클라이언트 ─────────


def _urllib_transport(
    method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float
) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    # 루프백 샅샅에 시스템 프록시가 끼지 않게
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


class SatsatClient:
    def __init__(
        self,
        server: SatsatServer,
        *,
        transport: Transport | None = None,
        retries: int = 2,
        backoff: float = 1.0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not server.token:
            raise SatsatNotConfigured(server.name, "서비스 토큰이 설정되지 않았습니다.")
        self.server = server
        self._transport = transport or _urllib_transport
        self._retries = retries
        self._backoff = backoff
        self._sleep = sleep

    @property
    def name(self) -> str:
        return self.server.name

    def view_url(self, doc_id: str, page_no: int) -> str:
        """덱의 근거 번호를 누르면 열 샅샅 원본 화면 (사용자가 샅샅에도 로그인돼 있어야, Q2)."""
        _check_doc(self.name, doc_id, page_no)
        base = self.server.view_base or self.server.url
        return f"{base}/view?doc={doc_id}&p={page_no}"

    # ── API ──

    def search(
        self, query: str, *, user: str, k: int = 20, keyword_only: bool = False
    ) -> SearchResult:
        q = _check_query(self.name, query)
        params = {
            "q": q,
            "k": str(max(1, min(k, 50))),
            "mode": "keyword" if keyword_only else "hybrid",
        }
        data = self._call("GET", "/api/search?" + urllib.parse.urlencode(params), user,
                          timeout=SEARCH_TIMEOUT, what="search")  # fmt: skip
        try:
            hits = tuple(
                SearchHit(
                    server=self.name,
                    rank=int(h["rank"]),
                    doc_id=str(h["doc_id"]),
                    title=str(h.get("title", "")),
                    page_no=int(h["page_no"]),
                    snippet=str(h.get("snippet", "")),
                    snippet_source=str(h.get("snippet_source", "text")),
                    low=bool(h.get("low", False)),
                    group=str(h.get("group", "")),
                    doc_date=_date(h.get("doc_date")),
                )
                for h in data["hits"]
            )
            return SearchResult(self.name, q, hits, tuple(data.get("expanded_terms", ())))
        except (KeyError, TypeError, ValueError) as e:
            raise SatsatUnavailable(self.name, "검색 응답 형식이 예상과 다릅니다.") from e

    def answer(self, query: str, *, user: str, keyword_only: bool = False) -> Answer:
        q = _check_query(self.name, query)
        body = json.dumps({"q": q, "mode": "keyword" if keyword_only else "hybrid"}).encode()
        data = self._call("POST", "/api/answer", user, body=body, timeout=ANSWER_TIMEOUT,
                          what="answer")  # fmt: skip
        if data.get("error"):
            # 샅샅 답변 모델 오류(보관하지 않는 일시 오류) → 재시도 대상과 같은 종류로
            raise SatsatUnavailable(self.name, "샅샅 답변 모델 오류")
        try:
            return Answer(
                server=self.name,
                query=q,
                found=bool(data["found"]),
                sentences=tuple(
                    AnswerSentence(
                        text=str(s["text"]),
                        evidence=tuple(int(n) for n in s.get("evidence", ())),
                        kind="quote" if s.get("kind") == "quote" else "summary",
                    )
                    for s in data.get("sentences", ())
                ),
                evidence=tuple(
                    AnswerEvidence(
                        int(e["n"]),
                        str(e["doc_id"]),
                        int(e["page_no"]),
                        str(e.get("title", "")),
                        _date(e.get("doc_date")),
                    )
                    for e in data.get("evidence", ())
                ),
                model=str(data.get("model", "")),
                seconds=float(data.get("seconds", 0) or 0),
            )
        except (KeyError, TypeError, ValueError) as e:
            raise SatsatUnavailable(self.name, "답변 응답 형식이 예상과 다릅니다.") from e

    def page(self, doc_id: str, page_no: int, *, user: str) -> PageText:
        """근거로 받은 쪽의 글 (검증용). 근거로 받지 않은 쪽을 훑는 용도로 쓰지 않는다."""
        _check_doc(self.name, doc_id, page_no)
        data = self._call("GET", f"/api/page/{doc_id}/{page_no}", user, timeout=PAGE_TIMEOUT,
                          what="page")  # fmt: skip
        ocr = data.get("ocr") or {}
        return PageText(
            server=self.name,
            doc_id=doc_id,
            page_no=page_no,
            title=str(data.get("title", "")),
            text=str(data.get("text", "")),
            ocr_text=str(ocr.get("text", "") if isinstance(ocr, dict) else ""),
            figure=str(data.get("figure") or ""),
            doc_name=str((data.get("doc") or {}).get("name", "")),
            doc_date=_date(data.get("doc_date")),
            image=img if isinstance(img := data.get("image"), str) and _IMG_RE.match(img) else "",
        )

    def image(self, path: str, *, user: str) -> bytes:
        """쪽 이미지 바이트(webp, 샅샅 워터마크 포함). path는 page()가 준 '/img/<id>'만."""
        if not _IMG_RE.match(path):
            raise SatsatBadRequest(self.name, "이미지 경로 형식이 올바르지 않습니다.")
        raw = self._fetch("GET", path, user, timeout=PAGE_TIMEOUT, what="image", accept="image/*")
        if len(raw) > MAX_IMAGE_BYTES:
            raise SatsatUnavailable(self.name, "이미지가 너무 큽니다.")
        return raw

    # ── 공통 ──

    def _call(
        self, method: str, path: str, user: str, *, timeout: float, what: str,
        body: bytes | None = None,
    ) -> dict:  # fmt: skip
        raw = self._fetch(method, path, user, timeout=timeout, what=what, body=body)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            raise SatsatUnavailable(self.name, "응답을 읽지 못했습니다.", 200) from e
        if not isinstance(data, dict):
            raise SatsatUnavailable(self.name, "응답 형식이 예상과 다릅니다.", 200)
        return data

    def _fetch(
        self, method: str, path: str, user: str, *, timeout: float, what: str,
        body: bytes | None = None, accept: str = "application/json",
    ) -> bytes:  # fmt: skip
        if not USERNAME_RE.match(user):
            raise SatsatBadRequest(self.name, "요청자 이름이 샅샅 계정 규칙에 맞지 않습니다.")
        headers = {
            "Authorization": f"Bearer {self.server.token}",
            "X-On-Behalf-Of": user,
            "Accept": accept,
            "User-Agent": USER_AGENT,
        }
        if body is not None:
            headers["Content-Type"] = "application/json"
        url = self.server.url + path
        last: SatsatError | None = None
        for attempt in range(self._retries + 1):
            if attempt:
                self._sleep(self._backoff * (2 ** (attempt - 1)))
            t0 = time.monotonic()
            try:
                status, raw = self._transport(method, url, headers, body, timeout)
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError):
                log.info("satsat %s %s 연결 실패 (시도 %d)", self.name, what, attempt + 1)
                last = SatsatUnavailable(self.name, "샅샅 서버에 연결하지 못했습니다.")
                continue
            ms = int((time.monotonic() - t0) * 1000)
            log.info("satsat %s %s %d %dms", self.name, what, status, ms)
            if status == 200:
                return raw
            if status == 401:
                raise SatsatAuthError(
                    self.name, "서비스 토큰이 거부되었습니다(폐기·오타 확인).", 401
                )
            if status in RETRY_STATUS:
                last = (
                    SatsatRateLimited(self.name, "샅샅 요청 한도를 넘었습니다.", status)
                    if status == 429
                    else SatsatUnavailable(self.name, "샅샅 서버가 응답하지 못했습니다.", status)
                )
                continue
            if status == 404:
                raise SatsatBadRequest(self.name, "없는 자료입니다.", 404)
            raise SatsatBadRequest(self.name, f"샅샅이 요청을 거부했습니다({status}).", status)
        assert last is not None
        raise last


_IMG_RE = re.compile(r"^/img/[A-Za-z0-9_-]{8,128}$")
MAX_IMAGE_BYTES = 8 * 1024 * 1024

_DATE_RE = re.compile(r"\d{4}(-\d{2}(-\d{2})?)?")


def _date(v: object) -> str:
    """샅샅 문서 날짜(D-46) — 'YYYY'·'YYYY-MM'·'YYYY-MM-DD'만 받고 나머지는 모름("")."""
    return v if isinstance(v, str) and _DATE_RE.fullmatch(v) else ""


def _check_query(server: str, q: str) -> str:
    q = " ".join(q.split())
    if not q:
        raise SatsatBadRequest(server, "빈 질의입니다.")
    return q[:MAX_QUERY_CHARS]


def _check_doc(server: str, doc_id: str, page_no: int) -> None:
    if not DOC_ID_RE.match(doc_id) or page_no < 1:
        raise SatsatBadRequest(server, "문서 번호 형식이 올바르지 않습니다.")


# ───────── 여러 서버 ─────────


class SatsatPool:
    """설정의 샅샅 서버들. 토큰이 없는 서버는 '설정 안 됨'으로 남겨 해당 섹션만 실패하게."""

    def __init__(
        self, servers: Iterable[SatsatServer], *, transport: Transport | None = None, **kw: Any
    ) -> None:
        self.clients: dict[str, SatsatClient] = {}
        self.unconfigured: dict[str, SatsatNotConfigured] = {}
        for s in servers:
            try:
                self.clients[s.name] = SatsatClient(s, transport=transport, **kw)
            except SatsatNotConfigured as e:
                self.unconfigured[s.name] = e

    @classmethod
    def from_settings(cls, settings: Settings, **kw: Any) -> SatsatPool:
        return cls(settings.satsat, **kw)

    def get(self, name: str) -> SatsatClient:
        if name in self.clients:
            return self.clients[name]
        if name in self.unconfigured:
            raise self.unconfigured[name]
        raise SatsatNotConfigured(name, "설정(PREP_SATSAT)에 없는 샅샅 서버입니다.")

    def _each(self, names: Iterable[str], fn: Callable[[SatsatClient], Any]) -> Multi:
        out = Multi()
        for n in dict.fromkeys(names):  # 순서 유지·중복 제거
            try:
                out.results[n] = fn(self.get(n))
            except SatsatError as e:
                out.errors[n] = e
        return out

    def search_all(self, names: Iterable[str], query: str, *, user: str, k: int = 20) -> Multi:
        return self._each(names, lambda c: c.search(query, user=user, k=k))

    def answer_all(self, names: Iterable[str], query: str, *, user: str) -> Multi:
        return self._each(names, lambda c: c.answer(query, user=user))
