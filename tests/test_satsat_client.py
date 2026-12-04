"""샅샅 클라이언트: 인증 머리글, 응답 해석, 재시도·오류 종류, 여러 서버, 로그에 본문 없음."""

from __future__ import annotations

import json
import logging
import threading
import urllib.error
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

from prep.client.satsat import (
    SatsatAuthError,
    SatsatBadRequest,
    SatsatClient,
    SatsatNotConfigured,
    SatsatPool,
    SatsatRateLimited,
    SatsatUnavailable,
)
from prep.config import SatsatServer

TOKEN = "sst_qqqqzzzzwwww"
DOC = "a" * 64
SECRET_Q = "합성표식질의zqxj 김치냉장고"  # 로그에 나오면 안 되는 질의 표식


def _search_payload() -> dict:
    return {
        "query": "q",
        "mode": "hybrid",
        "expanded_terms": ["컴프레서"],
        "hits": [
            {"rank": 1, "doc_id": DOC, "title": "SOP", "page_no": 3, "snippet": "본문",
             "snippet_source": "text", "low": False, "group": DOC},
            {"rank": 2, "doc_id": "b" * 64, "title": "스캔", "page_no": 1, "snippet": "판독",
             "snippet_source": "ocr", "low": True, "group": "b" * 64},
        ],
    }  # fmt: skip


def _answer_payload(**kw: object) -> dict:
    return {
        "query": "q",
        "found": True,
        "model": "gemma4:31b",
        "error": None,
        "seconds": 3.2,
        "sentences": [
            {"text": "릴레이 접점을 본다.", "evidence": [1], "kind": "quote"},
            {"text": "요약 문장", "evidence": [1, 2], "kind": "summary"},
        ],
        "evidence": [
            {"n": 1, "doc_id": DOC, "page_no": 3, "title": "SOP", "thumb": None},
            {"n": 2, "doc_id": "b" * 64, "page_no": 1, "title": "사례", "thumb": None},
        ],
        **kw,
    }


class Fake:
    """응답 차례대로 돌려주는 가짜 전송. 요청을 기록한다."""

    def __init__(self, *responses: object) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, str, dict, bytes | None, float]] = []

    def __call__(self, method, url, headers, body, timeout):  # noqa: ANN001
        self.calls.append((method, url, dict(headers), body, timeout))
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        status, payload = r
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        return status, raw


def _client(fake: Fake, **kw: object) -> tuple[SatsatClient, list[float]]:
    slept: list[float] = []
    c = SatsatClient(
        SatsatServer("fire", "http://127.0.0.1:8000", TOKEN),
        transport=fake,
        sleep=slept.append,
        **kw,
    )
    return c, slept


def test_search_sends_auth_headers_and_parses() -> None:
    fake = Fake((200, _search_payload()))
    c, _ = _client(fake)
    r = c.search("  김치냉장고   화재 ", user="kim01", k=10)
    method, url, headers, body, _ = fake.calls[0]
    assert method == "GET" and body is None
    parts = urlsplit(url)
    assert parts.path == "/api/search"
    assert parse_qs(parts.query) == {"q": ["김치냉장고 화재"], "k": ["10"], "mode": ["hybrid"]}
    assert headers["Authorization"] == f"Bearer {TOKEN}"
    assert headers["X-On-Behalf-Of"] == "kim01"
    assert "x-satsat" not in {k.lower() for k in headers}  # 서비스 토큰은 CSRF 머리글 불필요
    assert [h.rank for h in r.hits] == [1, 2] and r.expanded_terms == ("컴프레서",)
    assert not r.hits[0].is_ai_read and r.hits[1].is_ai_read and r.hits[1].low


def test_answer_posts_json_and_parses_kinds() -> None:
    fake = Fake((200, _answer_payload()))
    c, _ = _client(fake)
    a = c.answer("김치냉장고 릴레이 확인할 점", user="kim01")
    method, url, headers, body, timeout = fake.calls[0]
    assert method == "POST" and url.endswith("/api/answer")
    assert json.loads(body) == {"q": "김치냉장고 릴레이 확인할 점", "mode": "hybrid"}
    assert headers["Content-Type"] == "application/json" and timeout >= 120
    assert a.found and [s.kind for s in a.sentences] == ["quote", "summary"]
    assert [e.n for e in a.evidence_of(a.sentences[1])] == [1, 2]


def test_answer_model_error_is_unavailable() -> None:
    c, _ = _client(Fake((200, _answer_payload(error="ModelError"))))
    with pytest.raises(SatsatUnavailable):
        c.answer("q", user="kim01")


def test_page_text() -> None:
    fake = Fake((200, {"title": "SOP", "text": "원문 1,200ha", "ocr": {"text": "판독"},
                       "figure": None, "doc": {"name": "x.hwp"}}))  # fmt: skip
    c, _ = _client(fake)
    p = c.page(DOC, 3, user="kim01")
    assert fake.calls[0][1].endswith(f"/api/page/{DOC}/3")
    assert (p.text, p.ocr_text, p.figure, p.doc_name) == ("원문 1,200ha", "판독", "", "x.hwp")
    assert c.view_url(DOC, 3) == f"http://127.0.0.1:8000/view?doc={DOC}&p=3"


@pytest.mark.parametrize("doc", ["../etc", "A" * 64, "a" * 63])
def test_page_rejects_bad_doc_id(doc: str) -> None:
    fake = Fake()
    c, _ = _client(fake)
    with pytest.raises(SatsatBadRequest):
        c.page(doc, 1, user="kim01")
    assert fake.calls == []


def test_retries_on_503_then_succeeds() -> None:
    fake = Fake((503, b"{}"), (502, b"{}"), (200, _search_payload()))
    c, slept = _client(fake, retries=2, backoff=0.5)
    assert len(c.search("q", user="kim01").hits) == 2
    assert len(fake.calls) == 3 and slept == [0.5, 1.0]


def test_retries_exhausted() -> None:
    c, _ = _client(Fake((503, b"{}"), (503, b"{}"), (503, b"{}")), retries=2)
    with pytest.raises(SatsatUnavailable) as e:
        c.search("q", user="kim01")
    assert e.value.status == 503


def test_rate_limited_after_retries() -> None:
    c, _ = _client(Fake((429, b"{}"), (429, b"{}")), retries=1)
    with pytest.raises(SatsatRateLimited):
        c.search("q", user="kim01")


def test_connection_error_retried() -> None:
    fake = Fake(urllib.error.URLError("refused"), TimeoutError(), (200, _search_payload()))
    c, _ = _client(fake, retries=2)
    assert c.search("q", user="kim01").hits


def test_auth_error_not_retried_and_hides_token() -> None:
    fake = Fake((401, b'{"detail": "x"}'), (200, _search_payload()))
    c, _ = _client(fake, retries=2)
    with pytest.raises(SatsatAuthError) as e:
        c.search("q", user="kim01")
    assert len(fake.calls) == 1
    assert TOKEN not in str(e.value)


@pytest.mark.parametrize("status", [400, 403, 404, 422])
def test_client_errors_not_retried(status: int) -> None:
    fake = Fake((status, b"{}"), (200, _search_payload()))
    c, _ = _client(fake)
    with pytest.raises(SatsatBadRequest):
        c.search("q", user="kim01")
    assert len(fake.calls) == 1


def test_bad_json_is_unavailable() -> None:
    c, _ = _client(Fake((200, b"<html>")))
    with pytest.raises(SatsatUnavailable):
        c.search("q", user="kim01")


@pytest.mark.parametrize("user", ["", "Kim", "ab", "kim 01", "kim\r\nX-Evil: 1", "svc:prep"])
def test_bad_user_rejected_before_request(user: str) -> None:
    fake = Fake()
    c, _ = _client(fake)
    with pytest.raises(SatsatBadRequest):
        c.search("q", user=user)
    assert fake.calls == []


def test_query_normalized_and_capped() -> None:
    fake = Fake((200, _search_payload()))
    c, _ = _client(fake)
    c.search("가" * 400, user="kim01")
    assert len(parse_qs(urlsplit(fake.calls[0][1]).query)["q"][0]) == 300
    with pytest.raises(SatsatBadRequest):
        c.search("   ", user="kim01")


def test_logs_have_no_query_or_answer_text(caplog: pytest.LogCaptureFixture) -> None:
    fake = Fake((503, b"{}"), (200, _answer_payload()))
    c, _ = _client(fake, retries=1)
    with caplog.at_level(logging.DEBUG, logger="prep.client.satsat"):
        c.answer(SECRET_Q, user="kim01")
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "answer" in text and "503" in text  # 서버·종류·상태만
    for bad in ("합성표식질의zqxj", "릴레이 접점", TOKEN, "kim01"):
        assert bad not in text


# ───────── 여러 서버 ─────────


def test_pool_one_server_fails_other_still_used() -> None:
    fake = Fake((200, _search_payload()), (401, b"{}"))
    pool = SatsatPool(
        [
            SatsatServer("fire", "http://127.0.0.1:8000", TOKEN),
            SatsatServer("admin", "http://127.0.0.1:8001", "sst_other"),
            SatsatServer("extra", "http://127.0.0.1:8003", ""),  # 토큰 없음
        ],
        transport=fake,
        sleep=lambda s: None,
    )
    m = pool.search_all(["fire", "admin", "extra", "nowhere", "fire"], "q", user="kim01")
    assert list(m.results) == ["fire"]
    assert {k: type(v) for k, v in m.errors.items()} == {
        "admin": SatsatAuthError,
        "extra": SatsatNotConfigured,
        "nowhere": SatsatNotConfigured,
    }
    assert not m.all_failed
    assert len(fake.calls) == 2  # 토큰 없는 서버·없는 서버는 부르지 않음, 중복 이름은 한 번


def test_pool_all_failed() -> None:
    pool = SatsatPool([SatsatServer("fire", "http://127.0.0.1:8000", "")])
    m = pool.answer_all(["fire"], "q", user="kim01")
    assert m.all_failed and m.errors["fire"].kind == "not_configured"


# ───────── 실제 HTTP (루프백) ─────────


def test_real_http_roundtrip_on_loopback() -> None:
    seen: dict = {}

    class H(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            seen["path"] = self.path
            seen["auth"] = self.headers.get("Authorization")
            seen["who"] = self.headers.get("X-On-Behalf-Of")
            raw = json.dumps(_search_payload()).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *a: object) -> None:
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        c = SatsatClient(SatsatServer("fire", f"http://127.0.0.1:{srv.server_port}", TOKEN))
        r = c.search("김치냉장고", user="kim01")
    finally:
        srv.shutdown()
    assert r.hits[0].doc_id == DOC
    assert seen["auth"] == f"Bearer {TOKEN}" and seen["who"] == "kim01"
    assert seen["path"].startswith("/api/search?")
