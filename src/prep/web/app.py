"""웹 서비스 (FastAPI). 실행: `python -m prep.cli serve` (루프백 PREP_PORT, 기본 8002).

보안 (SECURITY 5절, 샅샅 웹과 같은 규칙):
- 기본 거부: 로그인 화면·로그인 API·정적 파일 외 모든 경로는 세션 필요
  (미들웨어 — 새 경로도 자동 보호).
- 세션 쿠키 HttpOnly·Secure·SameSite=Strict. 상태를 바꾸는 요청은 X-Prep 머리글 필수(CSRF).
- 덱은 만든 사람만: 남의 덱은 404(있는지도 알리지 않음).
- API 문서 끔, 응답 캐시 금지, CSP는 같은 출처만(외부 CDN 없음).
- 감사 로그: 로그인·덱 만들기·덱 지우기·질문 답·외부 검색·내보내기
  (덱 ID·종류만, 외부 검색은 보낸 낱말). 애플리케이션 로그에 개요·문장 금지.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

import sqlcipher3
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import (
    FileResponse,
    JSONResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from satsat.security import auth
from satsat.store.storage import Storage
from satsat.store.workdir import WorkdirError

from prep.agent.checkpoint import DEFAULT, SPLIT_KINDS
from prep.agent.deck import Deck, Question, filtered_note, no_data_reason, summary_source
from prep.agent.edit import REBUILD, EditError, edit_section, editable
from prep.agent.external import in_place, visible_external
from prep.agent.pipeline import Job, new_job
from prep.client.satsat import SatsatError, SatsatPool
from prep.config import ConfigError, Settings, load_settings
from prep.deckstore import DECK_ID_RE, DeckStore
from prep.emphasis import SectionEmphasis
from prep.export.doc import build_export
from prep.export.figures import fetch_material, figure_png
from prep.export.hwp import Exporter, ExportUnavailable
from prep.export.material import deck_heading, export_name
from prep.models import JsonModel, ModelError, make_model
from prep.sources import CATALOG
from prep.sources.collect import plain_html
from prep.sources.live import ExternalSources
from prep.sources.local import LocalExternal
from prep.sources.news_filter import age_label, live_age_note
from prep.store import open_store
from prep.templates import QA_KEY, Template, load_templates, missing_servers
from prep.web.runner import DeckRunner

log = logging.getLogger(__name__)
STATIC_DIR = Path(__file__).resolve().parent / "static"
COOKIE = "prep_session"
CSRF_HEADER = "x-prep"
PUBLIC_PATHS = {"/login", "/api/login"}
RATE_LIMITS = {
    "deck_create": 5, "deck_read": 120, "deck_answer": 30, "deck_export": 10, "deck_figure": 240,
}  # fmt: skip
EXPORT_TYPES = {"hwpx": "application/hwp+zip", "pdf": "application/pdf"}
NO_EXPORT = "이 서버에서 한글(HWP)·PDF를 만들 수 없습니다. 화면의 인쇄로 PDF를 저장하세요."
MAX_OVERVIEW = 1000
SSE_WAIT = 15.0
FIGURE_PX = 1100  # 화면 그림 긴 변 (내보내기보다 작게)
PURGE_EVERY = 6 * 3600
COLLECT_EVERY = 30 * 60  # 주기 수집형 외부 자료 (ARCHITECTURE 10절)

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self'; script-src 'self'; style-src 'self'; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    ),
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "Strict-Transport-Security": "max-age=31536000",
}
SHELL_CACHE = {"Cache-Control": "private, no-cache"}

STAGE_LABELS = {
    "intake": "개요에서 정보 뽑기",
    "plan": "물어볼 것 정하기",
    "research": "샅샅에서 자료 찾기",
    "external": "실시간 외부 자료",
    "compose": "문장 고르기",
    "checkpoint": "갈리는 곳 점검",
    "verify": "근거 확인",
}
QID_RE = re.compile(r"^Q\d{1,3}$")
SECTION_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
SENT_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}-\d{1,3}$")
EID_RE = re.compile(r"^E\d{1,4}$")
DISABLED_NOTICE = "보안상 이 주소에서는 비활성화해 두었습니다 (내부 감식 자료 보호)."


@dataclass
class PrepContext:
    settings: Settings
    conn: sqlcipher3.Connection  # 계정·세션·감사 로그 (암호화 DB)
    store: DeckStore
    templates: dict[str, Template]
    runner: DeckRunner
    lock: threading.RLock = field(default_factory=threading.RLock)
    limiter: auth.RateLimiter = field(default_factory=lambda: auth.RateLimiter(RATE_LIMITS))
    start_worker: bool = True
    exporter: Exporter | None = None  # 한글 자동화 (없으면 화면 인쇄만)
    # 꺼 둔 틀(PREP_SATSAT_OFF) — 화면에 '보안상 비활성화'로만 보인다. 만들기·열람 불가
    disabled: dict[str, Template] = field(default_factory=dict)


class LoginBody(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class DeckBody(BaseModel):
    template: str = Field(min_length=1, max_length=48)
    overview: str = Field(min_length=4, max_length=MAX_OVERVIEW)
    ask: bool = True  # False = "묻지 말고 진행"


class EditBody(BaseModel):
    """다 만든 덱 다듬기: 문장 빼기·되돌리기·순서 (PRD 4.5 P1)."""

    section: str = Field(max_length=32)
    remove: list[str] = Field(default_factory=list, max_length=50)
    order: list[str] | None = Field(default=None, max_length=200)
    restore: bool = False


class RebuildBody(BaseModel):
    section: str = Field(max_length=32)


class AnswerBody(BaseModel):
    answers: dict[str, str] = Field(default_factory=dict, max_length=20)
    all_default: bool = False  # "모두 기본값으로"


def _ip(request: Request) -> str:
    """루프백(Funnel)에서 온 요청만 X-Forwarded-For 맨 끝 값을 믿는다 (샅샅과 같음)."""
    host = request.client.host if request.client else "unknown"
    fwd = request.headers.get("x-forwarded-for", "")
    if fwd and host in ("127.0.0.1", "::1"):
        last = fwd.split(",")[-1].strip()
        if last:
            return last
    return host


def _is_public(path: str) -> bool:
    return path in PUBLIC_PATHS or path.startswith("/static/")


# ───────── 덱 → 화면 ─────────


def live_view(
    deck: Deck, t: Template | None, connected: list[str], only: frozenset[str] | None = None
) -> dict:
    """실시간(외부) 구획: 받은 그대로 + 출처·게시·수집 시각·등급. 정책상 뺀 등급은 건수만.
    only: 내부 섹션 안에 따로 보일 출처들(리콜 목록, P-43). None이면 실시간 구획(그 출처는 뺌)."""
    if t is None or (only is None and not t.has_live):
        return {}
    here = [x for x in deck.external if in_place(t, x.source, only)]
    # 공식 자료(R3)를 언론(R4)보다 먼저, 같은 등급은 최신 게시 먼저
    shown = [x for x in visible_external(t, deck) if in_place(t, x.source, only)]
    shown.sort(key=lambda x: x.published_at, reverse=True)
    shown.sort(key=lambda x: x.tier)
    return {
        "sources": [{"name": n, "label": CATALOG[n].label, "connected": n in connected}
                    for n in t.external_sources if in_place(t, n, only)],
        "queries": [{"source": CATALOG[q.source].label, "kind": q.source, "text": q.text,
                     "status": q.status,
                     "sent_at": q.sent_at, "count": q.count, "purged": q.purged,
                     "filtered": filtered_note(q)}
                    for q in deck.external_queries if in_place(t, q.source, only)],
        "items": [{"id": x.id, "source": CATALOG[x.source].label, "kind": x.source,
                   "tier": x.tier,
                   "title": x.title, "url": x.url,
                   # 리콜: 예전 덱에 남은 HTML도 평문으로 (받을 때도 정리함)
                   "description": plain_html(x.description)
                   if x.source == "safety_recall" else x.description,
                   "published_at": x.published_at, "fetched_at": x.fetched_at,
                   "meta": x.meta,
                   "recent": age_label(x.published_at, x.fetched_at, x.source)[0],
                   "age": age_label(x.published_at, x.fetched_at, x.source)[1]}
                  for x in shown],
        "age_note": live_age_note(shown),
        "hidden": len(here) - len(shown),
    }  # fmt: skip


def deck_view(
    deck: Deck, t: Template | None, info: dict, connected: list[str] | None = None
) -> dict:
    """화면에 필요한 것만 (샅샅 후보 문장·하위 질문 원문은 보내지 않음).
    connected: 이 틀에서 실제로 부를 수 있는 외부 출처 (설정 허용 목록·키)."""

    def sent(x: Any, emph: SectionEmphasis | None = None) -> dict:
        return {"id": x.id, "text": x.text, "evidence": x.evidence_ids, "kind": x.kind,
                "tier": x.tier, "marked": x.marked,
                "strong": emph(x.text) if emph else []}  # fmt: skip

    # 문장 속 핵심 굵게(화면만): 틀 낱말 + 개요의 공개 칸 값(섹션에서 처음 한 번)
    terms = t.emphasis if t else ()
    names = [deck.slots.get(k, "") for k in t.public_slot_keys] if t else []

    def emphasis() -> SectionEmphasis:
        return SectionEmphasis(terms, names)

    titles = {s.key: s.title for s in deck.sections}
    used = deck.used_evidence()
    num = {e.id: i + 1 for i, e in enumerate(used)}  # 화면 번호는 1부터 차례로
    figs = deck.shown_figures()
    sections = []
    for s in deck.sections:
        body_em = emphasis()  # 칸 값은 섹션마다 처음 한 번만 굵게 (요약은 따로)
        view = {
            # 참고 그림(P-37): 그림 자체는 /figure/{근거}로 따로 (샅샅에서 그때그때)
            "figures": [{"id": e, "n": num.get(e), "title": deck.evidence[e].title,
                         "page": deck.evidence[e].page_no} for e in figs.get(s.key, [])],
            "key": s.key, "title": s.title, "kind": s.kind, "status": s.status,
            "sentences": [sent(x, body_em) for x in s.sentences],
            "empty_text": no_data_reason(s, screen=True)
            if s.kind == "internal" and not s.sentences else "",
            "editable": editable(t, s.key),
            "removed": sum(1 for x in deck.removed_sentences if x.section == s.key),
            "recent_days": s.recent_days, "period_lifted": s.period_lifted,
            # 기간 밖 자료(P-31): 덱 문장이 아니라 참고 — 샅샅 문장 그대로와 원본 쪽 링크
            "stale": [{"text": c.text, "sources": [
                {"title": deck.evidence[e].title, "page": deck.evidence[e].page_no,
                 "date": deck.evidence[e].doc_date, "url": deck.evidence[e].url}
                for e in c.evidence_ids if e in deck.evidence]} for c in s.stale_claims],
        }  # fmt: skip
        ts = next((x for x in t.sections if x.key == s.key), None) if t else None
        if ts and ts.external:  # 공식 리콜 목록 등 — 이 섹션 안에 외부 표시를 달고 따로 (P-43)
            view["live"] = live_view(deck, t, connected or [], only=frozenset(ts.external))
            view["external_title"] = ts.external_title or "외부 공개 목록"
            view["internal_title"] = ts.internal_title or "내부 자료"
        if s.key == QA_KEY:  # 예상 질문은 내용이라 보낸다 (다른 섹션의 하위 질문은 보내지 않음)
            qa_em = emphasis()
            view["qa"] = [{"question": q,
                           "answers": [sent(x, qa_em) for x in s.sentences if x.qa == q]}
                          for q in s.queries]  # fmt: skip
        sections.append(view)
    by_id = {x.id: x for x in deck.all_sentences}
    titles = {s.key: s.title for s in deck.sections}
    claims = {(s.key, c.id): c for s in deck.sections for c in s.claims}

    def preview(q: Question, eids: list[str], cids: list[str]) -> list[dict]:
        out = [{"text": claims[(q.section, c)].text} for c in cids if (q.section, c) in claims]
        for i, e in enumerate(eids[: len(out) or 3]):
            ev = deck.evidence.get(e)
            if ev is None:
                continue
            item = {"n": num.get(e), "title": ev.title, "page": ev.page_no, "url": ev.url,
                    "server": ev.server}  # fmt: skip
            if i < len(out):
                out[i] |= item
            else:
                out.append(item)
        return out

    def where(q: Question) -> str:
        keys = q.affects if q.kind in SPLIT_KINDS else [q.section]
        return "·".join(titles[k] for k in keys if k in titles)

    def label_of(q: Question) -> str:
        if q.kind == "외부":
            return "보냄" if q.answer == "send" else "보내지 않음"
        if q.kind == "부족":  # 선택형은 선택지 이름으로
            pick = next((o.label for o in q.options if o.key and o.key == q.answer), "")
            return pick or q.answer or "그 정보 없이"
        return next((o.label for o in q.options if o.key == q.answer), "")

    questions = [
        {"id": q.id, "kind": q.kind, "section": where(q), "prompt": q.prompt,
         "status": q.status, "answer": q.answer, "default": q.default, "free_text": q.free_text,
         "options": [{"key": o.key, "label": o.label,
                      "preview": preview(q, o.evidence_ids, o.claims)} for o in q.options]}
        for q in deck.questions if not q.same_as
    ]  # fmt: skip
    history = [
        {"section": q.section,
         "text": f"외부 검색: {label_of(q)}" if q.kind == "외부"
         else f"{q.item}: {label_of(q)} 기준으로 정리함",
         "by": "사용자 선택" if q.status == "answered" else "기본값"}
        for q in deck.questions if q.status != "open" and q.kind != "신뢰"
    ]  # fmt: skip
    return info | {
        "ask": deck.ask,
        "questions": questions,
        "history": history,
        "template_title": deck.title,
        "overview": deck.overview,
        "heading": deck_heading(deck, t),  # 짧은 제목 (P-37)
        "slots": [
            {"label": t.slot(k).label if t else k, "value": v} for k, v in deck.slots.items() if v
        ],
        "summary": [
            sent(by_id[i], sum_em) | {"from": summary_source(deck, by_id[i])}
            for sum_em in [emphasis()]
            for i in deck.summary
            if i in by_id
        ],  # 어느 섹션 문장인지 함께
        "sections": sections,
        "check": [
            {
                "kind": c.kind,
                "section": c.section,
                "text": c.text,
                "reason": c.reason,
                "evidence": c.evidence_ids,
            }
            for c in deck.check
        ],  # fmt: skip
        "evidence": [
            {
                "id": e.id,
                "n": num[e.id],
                "title": e.title,
                "page": e.page_no,
                "server": e.server,
                "url": e.url,
                "tier": e.tier,
                "ai_read": e.ai_read,
                "doc_date": e.doc_date,
            }
            for e in used
        ],  # fmt: skip
        # 확인 필요 항목이 가리키는 근거도 번호가 있어야 → 나머지 근거는 따로
        "other_evidence": [
            {"id": e.id, "title": e.title, "page": e.page_no, "server": e.server, "url": e.url}
            for k, e in deck.evidence.items()
            if k not in num
        ],
        "timings": deck.timings,
        "live": live_view(deck, t, connected or []),
    }


def create_app(ctx: PrepContext) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if ctx.start_worker:
            ctx.store.purge_expired()
            ctx.runner.start()
            ctx.runner.resume_unfinished()

            def purge_loop() -> None:
                while True:
                    time.sleep(PURGE_EVERY)
                    ctx.store.purge_expired()

            threading.Thread(target=purge_loop, name="prep-purge", daemon=True).start()
            if ctx.settings.model_keep_alive:  # 모델을 미리 GPU에 (첫 덱도 기다리지 않게)

                def warm() -> None:
                    m = ctx.runner.model_factory()
                    try:
                        if m is not None and hasattr(m, "warm"):
                            m.warm()
                    except ModelError:
                        log.warning("모델 미리 올리기 실패")

                threading.Thread(target=warm, name="prep-warm", daemon=True).start()
            src = ctx.runner.sources
            if src is not None and src.local is not None and src.collect_sources():

                def collect_loop() -> None:
                    while True:
                        try:
                            src.collect_all()
                            src.local.purge_expired()
                        except Exception as e:  # noqa: BLE001 — 수집 실패로 서버가 멈추지 않게
                            log.warning("수집 실패 (%s)", type(e).__name__)
                        time.sleep(COLLECT_EVERY)

                threading.Thread(target=collect_loop, name="prep-collect", daemon=True).start()
        yield
        ctx.runner.stop()

    app = FastAPI(title="PREP", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    with ctx.lock:
        auth.ensure_schema(ctx.conn)

    @app.middleware("http")
    async def guard(request: Request, call_next: Any) -> Response:
        path = request.url.path
        if request.method not in ("GET", "HEAD") and request.headers.get(CSRF_HEADER) != "1":
            resp: Response = JSONResponse({"detail": "잘못된 요청입니다."}, status_code=403)
        elif _is_public(path):
            resp = await call_next(request)
        else:
            with ctx.lock:
                session = auth.get_session(ctx.conn, request.cookies.get(COOKIE))
            if session is None:
                if path.startswith("/api/"):
                    resp = JSONResponse({"detail": "로그인이 필요합니다."}, status_code=401)
                else:
                    resp = RedirectResponse("/login", status_code=303)
            else:
                request.state.session = session
                resp = await call_next(request)
        for k, v in SECURITY_HEADERS.items():
            resp.headers.setdefault(k, v)
        return resp

    def user_of(request: Request) -> str:
        return request.state.session.username

    def limit(request: Request, kind: str) -> None:
        if not ctx.limiter.allow(user_of(request), kind):
            raise HTTPException(429, "요청이 너무 많습니다. 잠시 뒤에 다시 시도하세요.")

    def audit(request: Request, action: str, target: str | None) -> None:
        with ctx.lock:
            auth.audit(ctx.conn, user_of(request), action, target, _ip(request))

    def own_deck_id(deck_id: str) -> str:
        if not DECK_ID_RE.match(deck_id):
            raise HTTPException(404, "자료를 찾을 수 없습니다.")
        return deck_id

    def get_job(deck_id: str, user: str) -> Job | None:
        """만든 사람의 덱. 꺼진 틀(PREP_SATSAT_OFF)의 덱은 없는 것으로 — 지난 덱도 열 수 없게."""
        job = ctx.store.get(own_deck_id(deck_id), user)
        if job is None or job.deck.template not in ctx.templates:
            return None
        return job

    def require_open(deck_id: str, user: str) -> None:
        """덱 내용을 읽지 않는 경로(다듬기·진행 표시)도 꺼진 틀이면 404."""
        if get_job(deck_id, user) is None:
            raise HTTPException(404, "자료를 찾을 수 없습니다.")

    # ───────── 화면 ─────────

    @app.get("/login", include_in_schema=False)
    def login_page() -> FileResponse:
        return FileResponse(STATIC_DIR / "login.html")

    @app.get("/", include_in_schema=False)
    def index_page() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html", headers=SHELL_CACHE)

    @app.get("/deck", include_in_schema=False)
    def deck_page() -> FileResponse:
        return FileResponse(STATIC_DIR / "deck.html", headers=SHELL_CACHE)

    # ───────── 인증 ─────────

    @app.post("/api/login")
    def api_login(body: LoginBody, request: Request) -> JSONResponse:
        with ctx.lock:
            try:
                token, session = auth.login(ctx.conn, body.username, body.password, _ip(request))
            except auth.AuthError as e:
                code = 429 if isinstance(e, auth.LockedError) else 401
                return JSONResponse({"detail": str(e)}, status_code=code)
        resp = JSONResponse({"username": session.username})
        resp.set_cookie(COOKIE, token, max_age=auth.ABSOLUTE_TIMEOUT, httponly=True, secure=True,
                        samesite="strict", path="/")  # fmt: skip
        return resp

    @app.post("/api/logout")
    def api_logout(request: Request) -> JSONResponse:
        s = request.state.session
        with ctx.lock:
            auth.logout(ctx.conn, s)
            auth.audit(ctx.conn, s.username, "logout", None, _ip(request))
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="strict")
        return resp

    @app.get("/api/me")
    def api_me(request: Request) -> dict:
        return {
            "username": user_of(request),
            "external_sources": list(ctx.settings.external_sources),
            "templates": [
                {
                    "name": t.name,
                    "title": t.title,
                    "description": t.description,
                    "external_query": t.external_query,
                }
                for t in ctx.templates.values()
            ],  # fmt: skip
            # 꺼 둔 틀: 이름만 보이고 고를 수 없다 (설명·예시 없음)
            "disabled_templates": [
                {"name": t.name, "title": t.title, "notice": DISABLED_NOTICE}
                for t in ctx.disabled.values()
            ],
            "stages": STAGE_LABELS,
        }

    # ───────── 덱 ─────────

    @app.post("/api/decks")
    def api_deck_create(body: DeckBody, request: Request) -> dict:
        limit(request, "deck_create")
        if body.template in ctx.disabled:
            raise HTTPException(403, DISABLED_NOTICE)
        t = ctx.templates.get(body.template)
        if t is None:
            raise HTTPException(400, "알 수 없는 회의 종류입니다.")
        overview = " ".join(body.overview.split())
        if len(overview) < 4:
            raise HTTPException(400, "사건 개요를 한 줄 이상 적어 주세요.")
        user = user_of(request)
        deck_id = ctx.store.create(user, new_job(t, overview, ask=body.ask))
        audit(request, "deck_create", deck_id)
        ctx.runner.submit(deck_id, user)
        return {"id": deck_id}

    @app.get("/api/decks")
    def api_deck_list(request: Request) -> dict:
        limit(request, "deck_read")
        items = ctx.store.list(user_of(request))
        return {"decks": [d.__dict__ for d in items if d.template in ctx.templates]}

    @app.get("/api/decks/{deck_id}")
    def api_deck(deck_id: str, request: Request) -> dict:
        limit(request, "deck_read")
        job = get_job(deck_id, user_of(request))
        meta = ctx.store.info(deck_id, user_of(request))
        if job is None or meta is None:
            raise HTTPException(404, "자료를 찾을 수 없습니다.")
        t = ctx.templates.get(job.deck.template)
        info = {"id": deck_id} | meta
        src = ctx.runner.sources
        connected = src.connected(t) if src and t else []
        return deck_view(job.deck, t, info, connected)

    @app.post("/api/decks/{deck_id}/answers")
    def api_deck_answers(deck_id: str, body: AnswerBody, request: Request) -> dict:
        """질문 답 (또는 모두 기본값으로). 덱은 일꾼이 영향받은 섹션만 다시 만든다."""
        limit(request, "deck_answer")
        user = user_of(request)
        job = get_job(deck_id, user)
        if job is None:
            raise HTTPException(404, "자료를 찾을 수 없습니다.")
        answers = {k: v[:200] for k, v in body.answers.items() if QID_RE.match(k)}
        if body.all_default:
            answers |= {q.id: DEFAULT for q in job.deck.questions if q.status == "open"}
        known = {q.id: q for q in job.deck.questions}
        answers = {k: v for k, v in answers.items() if k in known}
        if not answers:
            raise HTTPException(400, "답할 질문이 없습니다.")
        ctx.store.add_answers(deck_id, user, answers)
        for k in answers:  # 감사 로그: 질문 종류만 (답 내용 없음)
            audit(request, "answer_question", f"{deck_id}:{known[k].kind}")
        ctx.runner.submit(deck_id, user)
        return {"ok": True, "count": len(answers)}

    @app.post("/api/decks/{deck_id}/edit")
    def api_deck_edit(deck_id: str, body: EditBody, request: Request) -> dict:
        """문장 빼기·되돌리기·순서 바꾸기. 다 만든 덱만(다시 만드는 중이면 409)."""
        limit(request, "deck_answer")
        user = user_of(request)
        ids = [*body.remove, *(body.order or [])]
        if not SECTION_RE.match(body.section) or not all(SENT_RE.match(i) for i in ids):
            raise HTTPException(400, "잘못된 요청입니다.")
        require_open(deck_id, user)

        def change(job: Job) -> None:
            edit_section(job.deck, ctx.templates.get(job.deck.template), body.section,
                         remove=body.remove, order=body.order, restore=body.restore)  # fmt: skip

        try:
            result = ctx.store.edit_done(own_deck_id(deck_id), user, change)
        except (EditError, StopIteration) as e:
            raise HTTPException(400, str(e) or "다듬을 수 없는 섹션입니다.") from e
        if result == "missing":
            raise HTTPException(404, "자료를 찾을 수 없습니다.")
        if result == "busy":
            raise HTTPException(409, "자료를 다시 만드는 중입니다. 끝난 뒤에 다듬어 주세요.")
        audit(request, "deck_edit", f"{deck_id}:{body.section}")
        return {"ok": True}

    @app.post("/api/decks/{deck_id}/rebuild")
    def api_deck_rebuild(deck_id: str, body: RebuildBody, request: Request) -> dict:
        """섹션 하나만 다시 만들기 — 일꾼이 그 섹션의 계획·조사부터 다시."""
        limit(request, "deck_answer")
        user = user_of(request)
        job = get_job(deck_id, user)
        meta = ctx.store.info(deck_id, user)
        if job is None or meta is None:
            raise HTTPException(404, "자료를 찾을 수 없습니다.")
        if not editable(ctx.templates.get(job.deck.template), body.section):
            raise HTTPException(400, "다시 만들 수 없는 섹션입니다.")
        if meta["status"] == "running":
            raise HTTPException(409, "자료를 만드는 중입니다. 끝난 뒤에 다시 만들어 주세요.")
        ctx.store.add_answers(deck_id, user, {REBUILD + body.section: "1"})
        audit(request, "deck_rebuild", f"{deck_id}:{body.section}")
        ctx.runner.submit(deck_id, user)
        return {"ok": True}

    @app.get("/api/decks/{deck_id}/figure/{eid}")
    def api_deck_figure(deck_id: str, eid: str, request: Request) -> Response:
        """덱에 골라 둔 참고 그림 하나 (P-37). 샅샅에서 받아 메모리에서 바로 — 저장·캐시 없음."""
        limit(request, "deck_figure")
        user = user_of(request)
        if not EID_RE.match(eid):
            raise HTTPException(404, "그림이 없습니다.")
        job = get_job(deck_id, user)
        if job is None:
            raise HTTPException(404, "자료를 찾을 수 없습니다.")
        try:
            png = figure_png(job.deck, eid, ctx.runner.pool, user, max_px=FIGURE_PX)
        except KeyError as e:
            raise HTTPException(404, "그림이 없습니다.") from e
        except (SatsatError, ValueError) as e:
            raise HTTPException(502, "샅샅에서 그림을 받지 못했습니다.") from e
        return Response(png, media_type="image/png",
                        headers={"Cache-Control": "private, no-store"})  # fmt: skip

    @app.get("/api/decks/{deck_id}/export/{fmt}")
    def api_deck_export(deck_id: str, fmt: str, request: Request) -> Response:
        """HWP·PDF 내려받기 (출처는 각주). 메모리에서 바로 내려 준다. 다 만들어진 덱만."""
        if fmt not in EXPORT_TYPES:
            raise HTTPException(404, "없는 형식입니다.")
        limit(request, "deck_export")
        user = user_of(request)
        job = get_job(deck_id, user)
        meta = ctx.store.info(deck_id, user)
        if job is None or meta is None:
            raise HTTPException(404, "자료를 찾을 수 없습니다.")
        if meta["status"] != "done":
            raise HTTPException(409, "자료를 다 만든 뒤에 내려받을 수 있습니다.")
        if ctx.exporter is None:
            raise HTTPException(503, NO_EXPORT)
        # 근거 쪽 글(원문 발췌)·그림 (P-32·P-33)
        pages, figures = fetch_material(job.deck, ctx.runner.pool, user,
                                        ctx.runner.model_factory())  # fmt: skip
        t = ctx.templates.get(job.deck.template)
        doc = build_export(job.deck, t, created_at=meta["created_at"],
                           pages=pages, figures=figures)  # fmt: skip
        try:
            hwp, pdf = ctx.exporter.render(doc)
        except (ExportUnavailable, WorkdirError) as e:
            log.warning("내보내기 실패 (%s)", type(e).__name__)
            raise HTTPException(503, NO_EXPORT) from e
        audit(request, "export", f"{deck_id}:{fmt}")
        body = hwp if fmt == "hwpx" else pdf
        # 파일 이름은 내용으로 짧게 (틀 file_name, 공개 칸만 — P-33). 한글 이름은 RFC 5987
        name = f"{export_name(job.deck, t, meta['created_at'] or '')}.{fmt}"
        disp = {"Content-Disposition": f'attachment; filename="PREP.{fmt}"; '
                f"filename*=UTF-8''{quote(name)}"}  # fmt: skip
        return Response(body, media_type=EXPORT_TYPES[fmt], headers=disp)

    @app.delete("/api/decks/{deck_id}")
    def api_deck_delete(deck_id: str, request: Request) -> dict:
        if not ctx.store.delete(own_deck_id(deck_id), user_of(request)):
            raise HTTPException(404, "자료를 찾을 수 없습니다.")
        audit(request, "deck_delete", deck_id)
        return {"ok": True}

    @app.get("/api/decks/{deck_id}/events")
    def api_deck_events(deck_id: str, request: Request) -> StreamingResponse:
        """진행 상황 (Server-Sent Events). 단계·섹션 제목·숫자만."""
        user = user_of(request)
        require_open(deck_id, user)
        status = ctx.store.status(deck_id, user)
        if status is None:
            raise HTTPException(404, "자료를 찾을 수 없습니다.")

        def sse(obj: dict) -> str:
            return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"

        def gen() -> Iterator[str]:
            if status != "running" or not ctx.runner.known(deck_id):
                # 이미 끝났거나(서버 재시작 뒤 등) 진행 기록이 없음 → 상태만 알리고 닫기
                end = {"done": "done", "failed": "failed"}.get(status, "queued")
                yield sse({"stage": end, "section": "", "i": 0, "n": 0})
                if end != "queued":
                    return
            seen = 0
            while True:
                events, finished = ctx.runner.events_since(deck_id, seen, SSE_WAIT)
                for e in events:
                    yield sse(e)
                seen += len(events)
                if finished and not events:
                    return
                if finished:
                    continue
                if not events:
                    yield ": 대기\n\n"  # 연결 유지

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"X-Accel-Buffering": "no"})  # fmt: skip

    return app


# ───────── 실행 ─────────


def split_templates(settings: Settings) -> tuple[dict[str, Template], dict[str, Template]]:
    """(쓸 덱 틀, 꺼 둔 덱 틀). 끈 샅샅 서버(PREP_SATSAT_OFF)를 쓰는 틀은 꺼 둔다 → 화면에는
    '보안상 비활성화'로만 보이고, 새 덱·지난 덱 열람은 모두 막힌다
    (공개 주소에서 화재 자료를 막을 때)."""
    off = set(settings.satsat_off)
    active: dict[str, Template] = {}
    disabled: dict[str, Template] = {}
    for k, t in load_templates(settings.templates_dir).items():
        (disabled if off & set(missing_servers(t, ())) else active)[k] = t
    if not active:
        raise ConfigError("PREP_SATSAT_OFF로 모든 덱 틀이 꺼졌습니다.")
    return active, disabled


def active_templates(settings: Settings) -> dict[str, Template]:
    return split_templates(settings)[0]


def build_context(settings: Settings, storage: Storage | None = None) -> PrepContext:
    storage = storage or open_store(settings)
    templates, disabled = split_templates(settings)
    store = DeckStore(storage, retention_days=settings.retention_days)
    pool = SatsatPool.from_settings(settings)

    def model_factory() -> JsonModel | None:
        try:
            return make_model(settings.model, keep_alive=settings.model_keep_alive)
        except ModelError:
            return None  # 모델 없이도 덱은 끝까지 (샅샅 문장 그대로)

    conn = storage.connect()
    lock = threading.RLock()

    def audit(user: str, action: str, target: str) -> None:
        with lock:
            auth.audit(conn, user, action, target, "server")

    local = LocalExternal(storage, retention_days=settings.retention_days)
    sources = ExternalSources(settings.external_sources, settings.external_keys, local=local)
    runner = DeckRunner(store, templates, model_factory=model_factory, pool=pool,
                        sources=sources, audit=audit)  # fmt: skip
    return PrepContext(settings, conn, store, templates, runner, lock=lock,
                       exporter=Exporter(storage.workdir), disabled=disabled)  # fmt: skip


_app: FastAPI | None = None
_app_lock = threading.Lock()


def __getattr__(name: str) -> Any:
    """`uvicorn prep.web.app:app` — 처음 읽을 때 설정·키로 앱을 만든다(시험은 create_app을 직접)."""
    global _app
    if name != "app":
        raise AttributeError(name)
    with _app_lock:
        if _app is None:
            _app = create_app(build_context(load_settings()))
    return _app
