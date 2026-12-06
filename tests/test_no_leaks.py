"""SECURITY 7절: 로그·콘솔에 개요·덱 문장 없음 · `.env`·토큰이 git에 없음.

1) 덱 한 벌의 전 과정(만들기 → 외부 자료 → 질문 답 → 다시 만들기 → 내보내기 → 실패 경로)을
   웹으로 돌리면서 모든 로그(DEBUG까지)와 콘솔 출력을 모아, 개요·칸 값·샅샅 문장·외부 자료·
   보낸 낱말·토큰·키가 한 글자도 없는지 본다.
2) git이 추적하는 파일에 비밀 파일·토큰·실제 `.env` 값이 없는지 본다.
"""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from satsat.security import auth
from satsat.security.keys import InMemoryKeyProvider
from satsat.store.storage import Storage
from satsat.store.workdir import plaintext_workdir

from prep.client.satsat import SatsatPool
from prep.config import REPO_ROOT, ExternalKeys, SatsatServer, Settings, read_dotenv
from prep.deckstore import DeckStore
from prep.export.hwp import Exporter
from prep.sources.live import ExternalSources
from prep.sources.local import LocalExternal
from prep.templates import load_templates
from prep.web.app import PrepContext
from prep.web.runner import DeckRunner
from test_collect import MARK as GOV_MARK
from test_collect import FakeGov
from test_deck_flow import OV, PAGES, SLOTS, FakeSatsat
from test_export import FakeOps
from test_external import NEWS_MARK, DisModel, FakeWeb
from test_web import PW, H, client

OV_MARK = "개요누출표식KK"
FIRE_OV = f"{OV} {OV_MARK}"
DIS_OV = f"태풍이 누리도 바다솔시 쪽으로 북상 {OV_MARK}"
DIS_SLOTS = {"disaster_name": "", "disaster_kind": "태풍", "region": "누리도 바다솔시", "stage": ""}
SECRETS = ("sst_fire_secretvalue", "sst_admin_secretvalue", "naver-secret-zz", "naver-id-zz",
           "data-go-key-zz")  # fmt: skip


class Model(DisModel):
    """화재·재난 둘 다: 칸 추출은 틀에 맞게."""

    def generate_json(self, system: str, user: str, schema: dict) -> dict:
        if "place" in schema["properties"]:
            return dict(SLOTS)
        return super().generate_json(system, user, schema)


class Boom:
    """샅샅 연결 도중 내용이 든 예외 → 일꾼 로그에 예외 이름만 남아야."""

    def __call__(self, *a: object) -> tuple[int, bytes]:
        raise RuntimeError(f"내부 오류 {OV_MARK} 김치냉장고")


def _ctx(tmp_path: Path, transport: object) -> PrepContext:
    storage = Storage(tmp_path / "data", InMemoryKeyProvider(), require_encrypted_workdir=False)
    templates = load_templates(REPO_ROOT / "templates")
    store = DeckStore(storage)
    keys = ExternalKeys(data_go_kr=SECRETS[4], naver_id=SECRETS[3], naver_secret=SECRETS[2])
    gov, news = FakeGov(), FakeWeb()
    src = ExternalSources(
        ("naver_news", "kma_warning", "policy_news"),
        keys,
        local=LocalExternal(storage),
        transport=lambda u, h, t: (gov if "data.go.kr" in u else news)(u, h, t),
    )
    src.collect_all()
    servers = [
        SatsatServer("fire", "http://127.0.0.1:8000", SECRETS[0]),
        SatsatServer("admin", "http://127.0.0.1:8001", SECRETS[1]),
    ]
    sat = SatsatPool(servers, transport=transport, retries=0, sleep=lambda s: None)
    conn = storage.connect()

    def audit(user: str, action: str, target: str) -> None:
        auth.audit(conn, user, action, target, "server")

    runner = DeckRunner(
        store, templates, model_factory=lambda: Model(DIS_SLOTS), pool=sat, sources=src, audit=audit
    )
    exp = Exporter(
        lambda p: plaintext_workdir(tmp_path / "work", p, require_encrypted=False), FakeOps
    )
    c = PrepContext(
        Settings(data_dir=tmp_path / "data"),
        conn,
        store,
        templates,
        runner,
        start_worker=False,
        exporter=exp,
    )
    auth.ensure_schema(conn)
    auth.add_user(conn, "kim", PW)
    return c  # fmt: skip


def _forbidden() -> list[str]:
    claims = [p["text"] for p in PAGES.values() if p.get("text")]
    words = [OV_MARK, NEWS_MARK, GOV_MARK, *SECRETS, *SLOTS.values(), "누리도 바다솔시",
             *(s.split(".")[0] for s in claims), "아파트 주방 김치냉장고 화재"]  # fmt: skip
    return [w for w in words if len(w) >= 3]


def test_logs_and_console_never_show_content(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    caplog.set_level(logging.DEBUG)  # 모든 로거, 가장 자세히
    ctx = _ctx(tmp_path, FakeSatsat())
    c = client(ctx, "kim")
    for tmpl, ov in (("fire-briefing", FIRE_OV), ("disaster-meeting", DIS_OV)):
        did = c.post("/api/decks", json={"template": tmpl, "overview": ov}, headers=H).json()["id"]
        ctx.runner.run_one(did, "kim")
        d = c.get(f"/api/decks/{did}").json()
        assert d["status"] == "done"
        # 질문에 답(허락 포함) → 다시 만들기
        answers = {q["id"]: ("send" if q["kind"] == "외부" else "include" if q["kind"] == "신뢰"
                             else "김치냉장고 010-1234-5678" if q["free_text"] else q["default"])
                   for q in d["questions"]}  # fmt: skip
        if answers:
            c.post(f"/api/decks/{did}/answers", json={"answers": answers}, headers=H)
            ctx.runner.run_one(did, "kim")
        assert c.get(f"/api/decks/{did}/export/hwpx").status_code == 200
    # 실패 경로: 샅샅 연결 중 내용이 든 예외
    bad = _ctx(tmp_path / "b", Boom())
    cb = client(bad, "kim")
    did = cb.post("/api/decks", json={"template": "fire-briefing", "overview": FIRE_OV},
                  headers=H).json()["id"]  # fmt: skip
    bad.runner.run_one(did, "kim")
    # 외부 검색은 실제로 나갔다 (검사가 헛돌지 않게)
    rows = ctx.conn.execute("SELECT count(*) FROM audit_log WHERE action='external_query'")
    assert rows.fetchone()[0] >= 1

    logs = "\n".join(f"{r.name} {r.getMessage()} {r.exc_text or ''}" for r in caplog.records)
    out = capsys.readouterr()
    assert len(caplog.records) > 10  # 로그는 남는다 (단계·숫자)
    for word in _forbidden():
        assert word not in logs, f"로그에 내용: {word[:4]}…"
        assert word not in out.out and word not in out.err, f"콘솔에 내용: {word[:4]}…"
    ctx.store.close()
    bad.store.close()


# ───────── git ─────────

GIT = shutil.which("git")
pytestmark_git = pytest.mark.skipif(
    GIT is None or not (REPO_ROOT / ".git").exists(), reason="git 저장소 아님"
)


def _git(*args: str) -> str:
    return subprocess.run([GIT or "git", *args], cwd=REPO_ROOT, capture_output=True, text=True,
                          encoding="utf-8", check=True).stdout  # fmt: skip


def _tracked() -> list[str]:
    return [f for f in _git("ls-files", "-z").split("\0") if f]


@pytestmark_git
def test_secret_files_not_tracked_and_ignored() -> None:
    files = _tracked()
    banned = re.compile(r"(^|/)\.env$|\.key$|\.token$|\.(hwp|hwpx|pdf|docx|xlsx)$|"
                        r"^eval/(scenarios.*\.jsonl|results/)|(^|/)CLAUDE\.local\.md$")  # fmt: skip
    assert [f for f in files if banned.search(f)] == []
    # .env는 무시 목록에 (실수로 git add . 해도 안 들어가게)
    r = subprocess.run([GIT or "git", "check-ignore", "-q", ".env"], cwd=REPO_ROOT)
    assert r.returncode == 0
    # 과거 커밋에도 .env가 들어간 적 없음
    ever = _git("log", "--all", "--name-only", "--format=").split()
    assert ".env" not in ever


@pytestmark_git
def test_no_tokens_or_real_env_values_in_tracked_files() -> None:
    env = read_dotenv(REPO_ROOT / ".env")
    real = [v for k, v in env.items() if len(v) >= 8 and re.search(r"KEY|SECRET|TOKEN|_ID$", k)]
    token = re.compile(r"sst_[A-Za-z0-9_-]{40,}")
    assign = re.compile(r"^PREP_\w*(KEY|SECRET|TOKEN)\w*=[ \t]*[^\s#]", re.M)
    found: list[str] = []
    for f in _tracked():
        p = REPO_ROOT / f
        if not p.is_file():
            continue
        text = p.read_bytes().decode("utf-8", errors="ignore")
        if token.search(text) or any(v in text for v in real):
            found.append(f)  # 값은 출력하지 않는다
        if f == ".env.example" and assign.search(text):
            found.append(f + " (예시 파일에 값이 채워짐)")
    assert found == []
