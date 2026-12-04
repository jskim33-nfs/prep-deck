"""웹: 로그인 없이 0건 · CSRF · 만든 사람만 · 덱 만들기 → 진행(SSE) → 덱 보기."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from satsat.security import auth
from satsat.security.keys import InMemoryKeyProvider
from satsat.store.storage import Storage

from prep.config import REPO_ROOT, Settings
from prep.deckstore import DeckStore
from prep.templates import load_templates
from prep.web.app import PrepContext, create_app
from prep.web.runner import DeckRunner
from test_deck_flow import OV, FakeSatsat, RuleModel, pool

PW = "correct-horse-battery-9"
H = {"X-Prep": "1"}


@pytest.fixture
def ctx(tmp_path: Path):
    storage = Storage(tmp_path / "data", InMemoryKeyProvider(), require_encrypted_workdir=False)
    settings = Settings(data_dir=tmp_path / "data")
    templates = load_templates(REPO_ROOT / "templates")
    store = DeckStore(storage)
    runner = DeckRunner(store, templates, model_factory=RuleModel, pool=pool(FakeSatsat()))
    c = PrepContext(settings, storage.connect(), store, templates, runner, start_worker=False)
    auth.ensure_schema(c.conn)
    for name in ("kim", "lee"):
        auth.add_user(c.conn, name, PW)
    yield c
    store.close()


def client(ctx: PrepContext, user: str | None = None) -> TestClient:
    c = TestClient(create_app(ctx), base_url="https://testserver")
    if user:
        r = c.post("/api/login", json={"username": user, "password": PW}, headers=H)
        assert r.status_code == 200
    return c


def make_deck(ctx: PrepContext, c: TestClient, user: str = "kim") -> str:
    r = c.post("/api/decks", json={"template": "fire-briefing", "overview": OV}, headers=H)
    assert r.status_code == 200, r.text
    did = r.json()["id"]
    ctx.runner.run_one(did, user)  # 일꾼 대신 바로 실행
    return did


def test_every_route_needs_login(ctx: PrepContext) -> None:
    anon = client(ctx)
    did = make_deck(ctx, client(ctx, "kim"))
    for path in ("/api/me", "/api/decks", f"/api/decks/{did}", f"/api/decks/{did}/events"):
        assert anon.get(path).status_code == 401, path
    assert anon.delete(f"/api/decks/{did}", headers=H).status_code == 401
    assert anon.post("/api/decks", json={"template": "fire-briefing", "overview": OV},
                     headers=H).status_code == 401  # fmt: skip
    for path in ("/", f"/deck?id={did}"):
        r = anon.get(path, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/login"
    # 등록되지 않은 경로도 막힌다 (기본 거부)
    assert anon.get("/api/whatever").status_code == 401
    assert anon.get("/login").status_code == 200
    assert anon.get("/static/app.css").status_code == 200


def test_csrf_header_required(ctx: PrepContext) -> None:
    c = client(ctx, "kim")
    r = c.post("/api/decks", json={"template": "fire-briefing", "overview": OV})
    assert r.status_code == 403
    r = c.post("/api/login", json={"username": "kim", "password": PW})
    assert r.status_code == 403


def test_cookie_flags_and_security_headers(ctx: PrepContext) -> None:
    c = TestClient(create_app(ctx), base_url="https://testserver")
    r = c.post("/api/login", json={"username": "kim", "password": PW}, headers=H)
    cookie = r.headers["set-cookie"].lower()
    for flag in ("httponly", "secure", "samesite=strict"):
        assert flag in cookie
    r = c.get("/api/me")
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["cache-control"] == "no-store"
    assert c.get("/docs").status_code in (401, 404) and c.get("/openapi.json").status_code in (
        401,
        404,
    )


def test_create_and_view_deck(ctx: PrepContext) -> None:
    c = client(ctx, "kim")
    me = c.get("/api/me").json()
    assert {t["name"] for t in me["templates"]} == {"fire-briefing", "disaster-meeting"}
    did = make_deck(ctx, c)
    d = c.get(f"/api/decks/{did}").json()
    assert d["status"] == "done" and d["overview"] == OV and d["created_at"]
    sents = [x for s in d["sections"] for x in s["sentences"]]
    assert sents and all(x["evidence"] for x in sents)
    nums = {e["id"]: e["n"] for e in d["evidence"]}
    assert sorted(nums.values()) == list(range(1, len(nums) + 1))
    assert all(e["url"].startswith("http://127.0.0.1:") for e in d["evidence"])
    assert "claims" not in json.dumps(d)  # 샅샅 후보 원문은 화면에 보내지 않음
    assert d["summary"] and any(c["kind"] == "자료 없음" for c in d["check"])
    lst = c.get("/api/decks").json()["decks"]
    assert [x["id"] for x in lst] == [did] and lst[0]["status"] == "done"
    # 끝난 덱의 진행 스트림은 done 하나로 닫힌다
    ev = c.get(f"/api/decks/{did}/events")
    assert ev.headers["content-type"].startswith("text/event-stream")
    assert '"stage": "done"' in ev.text


def test_progress_events_stream_until_done(ctx: PrepContext) -> None:
    c = client(ctx, "kim")
    did = make_deck(ctx, c)
    events, finished = ctx.runner.events_since(did, 0, 0.1)
    stages = [e["stage"] for e in events]
    assert stages[0] == "queued" and stages[-1] == "done" and finished
    assert "research" in stages and "compose" in stages
    research = [e for e in events if e["stage"] == "research" and e["section"]]
    assert research and research[0]["section"] == "확인할 발화 가설과 볼 것"  # 틀 제목만
    assert all(set(e) <= {"stage", "section", "i", "n", "waiting"} for e in events)


def test_other_user_gets_404(ctx: PrepContext) -> None:
    did = make_deck(ctx, client(ctx, "kim"))
    lee = client(ctx, "lee")
    assert lee.get(f"/api/decks/{did}").status_code == 404
    assert lee.get(f"/api/decks/{did}/events").status_code == 404
    assert lee.delete(f"/api/decks/{did}", headers=H).status_code == 404
    assert lee.get("/api/decks").json()["decks"] == []
    kim = client(ctx, "kim")
    assert kim.get(f"/api/decks/{did}").status_code == 200
    assert kim.delete(f"/api/decks/{did}", headers=H).status_code == 200
    assert kim.get(f"/api/decks/{did}").status_code == 404


@pytest.mark.parametrize("bad", ["x", "../../etc", "A" * 32, "0" * 33])
def test_bad_deck_id(ctx: PrepContext, bad: str) -> None:
    assert client(ctx, "kim").get(f"/api/decks/{bad}").status_code == 404


def test_input_validation_and_rate_limit(ctx: PrepContext) -> None:
    c = client(ctx, "kim")
    assert (
        c.post("/api/decks", json={"template": "nope", "overview": OV}, headers=H).status_code
        == 400
    )
    assert c.post("/api/decks", json={"template": "fire-briefing", "overview": "ab"},
                  headers=H).status_code == 422  # fmt: skip
    assert c.post("/api/decks", json={"template": "fire-briefing", "overview": "가" * 1001},
                  headers=H).status_code == 422  # fmt: skip
    codes = [c.post("/api/decks", json={"template": "fire-briefing", "overview": OV},
                    headers=H).status_code for _ in range(6)]  # fmt: skip
    assert codes[-1] == 429


def test_failed_deck_is_marked(ctx: PrepContext) -> None:
    c = client(ctx, "kim")
    r = c.post("/api/decks", json={"template": "fire-briefing", "overview": OV}, headers=H)
    did = r.json()["id"]
    ctx.runner.templates = {}  # 틀이 사라진 경우
    ctx.runner.run_one(did, "kim")
    assert c.get(f"/api/decks/{did}").json()["status"] == "failed"


def test_audit_and_logs_have_ids_not_content(
    ctx: PrepContext, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        did = make_deck(ctx, client(ctx, "kim"))
    rows = ctx.conn.execute(
        "SELECT action, target FROM audit_log WHERE action LIKE 'deck%'"
    ).fetchall()
    assert rows == [("deck_create", did)]
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "김치냉장고" not in text and "용융흔" not in text


def test_static_pages_have_no_external_resources() -> None:
    static = REPO_ROOT / "src" / "prep" / "web" / "static"
    for f in static.iterdir():
        text = f.read_text(encoding="utf-8")
        assert (
            "http://" not in text.replace("http://www.w3.org/2000/svg", "")
            and "https://" not in text
        ), f.name
        if f.suffix == ".js":
            assert "innerHTML" not in text, f.name  # 자료 글은 textContent로만
