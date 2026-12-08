"""실행 설정 (환경 변수 `PREP_*`). 보안 기본값을 강제한다.

- 데이터 폴더는 PREP 저장소·샅샅 저장소 밖에 있어야 한다.
- 샅샅 서버 주소는 루프백이면 http, 그 밖이면 https만.
- 외부 자료 출처는 허용 목록에 적은 것만 (비우면 외부 연결 없음).
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from satsat.config import REPO_ROOT as SATSAT_ROOT

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MODEL = "ollama:gemma4:31b"
DEFAULT_PORT = 8002
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
_KEEP_RE = re.compile(r"^(-1|\d{1,4}[smh])$")
_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")


class ConfigError(ValueError):
    """설정 값이 잘못되었거나 보안 조건을 어길 때."""


def _is_within(child: Path, parent: Path) -> bool:
    return child == parent or parent in child.parents


@dataclass(frozen=True)
class SatsatServer:
    name: str  # 덱 틀에서 부르는 이름 (fire, admin …)
    url: str  # http://127.0.0.1:8000 (끝 / 없음)
    token: str  # 서비스 토큰 (sst_…). 비어 있으면 그 서버는 쓰지 않음
    view_base: str = (
        ""  # 덱의 근거 링크(사용자 브라우저가 여는 샅샅 주소, 예: Funnel 주소). 비우면 url
    )


@dataclass(frozen=True)
class ExternalKeys:
    """외부 출처 인증 정보 (`.env`에만, 사용자가 직접 발급 — SOURCES 6절).

    화면·로그에 내지 않는다.
    """

    data_go_kr: str = field(default="", repr=False)
    safetydata: str = field(default="", repr=False)
    safetykorea: str = field(default="", repr=False)  # 제품안전정보센터 리콜 (머리글 AuthKey)
    naver_id: str = field(default="", repr=False)
    naver_secret: str = field(default="", repr=False)


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    satsat: tuple[SatsatServer, ...] = ()
    model: str = DEFAULT_MODEL
    external_sources: tuple[str, ...] = ()
    external_keys: ExternalKeys = field(default_factory=ExternalKeys, repr=False)
    port: int = DEFAULT_PORT
    retention_days: int = 30
    templates_dir: Path = field(default=REPO_ROOT / "templates")
    # 끈 샅샅 서버 (예: 공개 주소에서 화재 자료를 막을 때 'fire'). 그 서버는 부르지 않고,
    # 그 서버를 쓰는 틀은 화면·새 덱·지난 덱 열람에서 모두 빠진다.
    satsat_off: tuple[str, ...] = ()
    # 모델을 GPU에 둘 시간 (Ollama keep_alive). '-1'=계속, '30m'·'4h' 등. 비우면 Ollama 기본(5분)
    model_keep_alive: str = ""

    def __post_init__(self) -> None:
        data_dir = self.data_dir.resolve()
        object.__setattr__(self, "data_dir", data_dir)
        for root in (REPO_ROOT, SATSAT_ROOT):
            if _is_within(data_dir, root):
                raise ConfigError("데이터 폴더는 PREP·샅샅 저장소 밖에 있어야 합니다.")
        names = [s.name for s in self.satsat]
        if len(set(names)) != len(names):
            raise ConfigError("샅샅 서버 이름이 겹칩니다.")
        for s in self.satsat:
            check_satsat_url(s.url)
        for src in self.external_sources:
            if not _NAME_RE.match(src):
                raise ConfigError("외부 자료 출처 이름이 올바르지 않습니다.")
        if self.model_keep_alive and not _KEEP_RE.match(self.model_keep_alive):
            raise ConfigError("PREP_MODEL_KEEP_ALIVE는 -1 또는 30m·4h 같은 값입니다.")
        for name in self.satsat_off:
            if not _NAME_RE.match(name):
                raise ConfigError("PREP_SATSAT_OFF의 서버 이름이 올바르지 않습니다.")
        # 끈 서버는 연결 목록에서 아예 뺀다 (부르면 '설정에 없는 서버'로 실패)
        object.__setattr__(
            self, "satsat", tuple(s for s in self.satsat if s.name not in self.satsat_off)
        )
        if not 1024 <= self.port <= 65535:
            raise ConfigError("포트는 1024~65535입니다.")
        if self.retention_days < 1:
            raise ConfigError("보관 기간은 1일 이상입니다.")


def check_satsat_url(url: str) -> None:
    """루프백이면 http 허용, 다른 곳이면 https만 (자료가 암호화 없이 오가지 않게)."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ConfigError("샅샅 서버 주소 형식이 올바르지 않습니다.")
    if parts.scheme == "http" and parts.hostname not in LOOPBACK_HOSTS:
        raise ConfigError("다른 PC의 샅샅 서버는 https로만 부릅니다.")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ConfigError("샅샅 서버 주소에는 경로를 붙이지 않습니다.")


def _parse_satsat(raw: str, env: Mapping[str, str]) -> tuple[SatsatServer, ...]:
    out = []
    for item in raw.split(";"):
        if not item.strip():
            continue
        name, sep, url = item.partition("=")
        name, url = name.strip(), url.strip().rstrip("/")
        if not sep or not _NAME_RE.match(name):
            raise ConfigError("PREP_SATSAT 형식은 '이름=주소;이름=주소'입니다.")
        token = env.get(f"PREP_SATSAT_TOKEN_{name.upper()}", "").strip()
        view = env.get(f"PREP_SATSAT_VIEW_{name.upper()}", "").strip().rstrip("/")
        if view and not view.startswith(("https://", "http://127.0.0.1", "http://localhost")):
            raise ConfigError("샅샅 원본 링크 주소는 https(또는 이 PC)만 씁니다.")
        out.append(SatsatServer(name, url, token, view))
    return tuple(out)


def read_dotenv(path: Path) -> dict[str, str]:
    """`.env`의 KEY=VALUE 줄 (주석·빈 줄 무시, 따옴표 벗김). 없으면 빈 사전."""
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """설정 읽기. env를 주지 않으면 저장소의 `.env` 위에 실제 환경 변수를 덮어 쓴다."""
    if env is None:
        env = read_dotenv(REPO_ROOT / ".env") | dict(os.environ)
    data_dir = env.get("PREP_DATA_DIR", "").strip()
    if not data_dir:
        raise ConfigError("PREP_DATA_DIR(데이터 폴더)를 지정해야 합니다.")
    try:
        port = int(env.get("PREP_PORT", "").strip() or DEFAULT_PORT)
        retention = int(env.get("PREP_RETENTION_DAYS", "").strip() or 30)
    except ValueError as e:
        raise ConfigError("PREP_PORT·PREP_RETENTION_DAYS는 숫자입니다.") from e
    return Settings(
        data_dir=Path(data_dir),
        satsat=_parse_satsat(env.get("PREP_SATSAT", ""), env),
        model=env.get("PREP_MODEL", "").strip() or DEFAULT_MODEL,
        external_sources=tuple(
            s.strip() for s in env.get("PREP_EXTERNAL_SOURCES", "").split(",") if s.strip()
        ),
        external_keys=ExternalKeys(
            data_go_kr=env.get("PREP_DATA_GO_KR_KEY", "").strip(),
            safetydata=env.get("PREP_SAFETYDATA_KEY", "").strip(),
            safetykorea=env.get("PREP_SAFETYKOREA_KEY", "").strip(),
            naver_id=env.get("PREP_NAVER_CLIENT_ID", "").strip(),
            naver_secret=env.get("PREP_NAVER_CLIENT_SECRET", "").strip(),
        ),
        port=port,
        retention_days=retention,
        model_keep_alive=env.get("PREP_MODEL_KEEP_ALIVE", "").strip(),
        satsat_off=tuple(s.strip() for s in env.get("PREP_SATSAT_OFF", "").split(",") if s.strip()),
    )
