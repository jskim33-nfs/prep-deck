"""설정·저장 골격: 보안 기본값(데이터 폴더 위치, 샅샅 주소 규칙), 암호화 저장, git 제외."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from satsat.config import REPO_ROOT as SATSAT_ROOT
from satsat.security.keys import InMemoryKeyProvider

from prep.config import (
    REPO_ROOT,
    ConfigError,
    Settings,
    check_satsat_url,
    load_settings,
    read_dotenv,
)
from prep.store import MARKER, check_data_dir, open_store


def test_load_settings_parses_satsat_servers(tmp_path: Path) -> None:
    s = load_settings(
        {
            "PREP_DATA_DIR": str(tmp_path / "d"),
            "PREP_SATSAT": "fire=http://127.0.0.1:8000/; admin=http://localhost:8001",
            "PREP_SATSAT_TOKEN_FIRE": "sst_x",
            "PREP_EXTERNAL_SOURCES": "news, korea_kr",
        }
    )
    assert [(x.name, x.url, x.token) for x in s.satsat] == [
        ("fire", "http://127.0.0.1:8000", "sst_x"),
        ("admin", "http://localhost:8001", ""),
    ]
    assert s.external_sources == ("news", "korea_kr")
    assert s.port == 8002 and s.model == "ollama:gemma4:31b"
    assert load_settings({"PREP_DATA_DIR": str(tmp_path)}).external_sources == ()  # 기본: 외부 없음


def test_data_dir_must_be_outside_repos(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_settings({})
    for inside in (REPO_ROOT / "data", SATSAT_ROOT / "data"):
        with pytest.raises(ConfigError):
            Settings(data_dir=inside)


def test_satsat_url_rules() -> None:
    check_satsat_url("http://127.0.0.1:8000")
    check_satsat_url("https://satsat.example.org")
    for bad in (
        "http://192.168.0.5:8000",  # 다른 PC는 https만
        "ftp://127.0.0.1",
        "http://127.0.0.1:8000/api",
        "127.0.0.1:8000",
    ):
        with pytest.raises(ConfigError):
            check_satsat_url(bad)
    with pytest.raises(ConfigError):
        load_settings({"PREP_DATA_DIR": "x", "PREP_SATSAT": "Fire=http://127.0.0.1:1"})


def test_dotenv_reader(tmp_path: Path) -> None:
    p = tmp_path / ".env"
    p.write_text('# 주석\nPREP_PORT=8003\n\nPREP_MODEL="ollama:x"\nBAD LINE\n', encoding="utf-8")
    assert read_dotenv(p) == {"PREP_PORT": "8003", "PREP_MODEL": "ollama:x"}
    assert read_dotenv(tmp_path / "없음") == {}


def test_refuses_foreign_data_dir(tmp_path: Path) -> None:
    other = tmp_path / "satsat-data"
    other.mkdir()
    (other / "keycheck").write_bytes(b"x")  # 샅샅 데이터 폴더 흉내
    with pytest.raises(ConfigError):
        check_data_dir(other)
    mine = tmp_path / "prep-data"
    check_data_dir(mine)
    assert (mine / MARKER).exists()
    check_data_dir(mine)  # 두 번째부터는 표식으로 통과


def test_store_is_encrypted(tmp_path: Path) -> None:
    st = open_store(Settings(data_dir=tmp_path / "d"), InMemoryKeyProvider())
    conn = st.connect()
    conn.execute("CREATE TABLE t(x TEXT)")
    with conn:
        conn.execute("INSERT INTO t VALUES ('합성표식-qzxw')")
    conn.close()
    for f in (tmp_path / "d").rglob("*"):
        if f.is_file():
            raw = f.read_bytes()
            assert "합성표식-qzxw".encode() not in raw and b"qzxw" not in raw, f


def test_secrets_not_tracked_by_git() -> None:
    files = subprocess.run(
        ["git", "ls-files"], cwd=REPO_ROOT, capture_output=True, text=True, check=True
    ).stdout.split()
    assert ".env" not in files
    probe = ["git", "check-ignore", "-q", ".env", "data/x", "eval/scenarios.jsonl"]
    for path in probe[3:]:
        assert subprocess.run([*probe[:3], path], cwd=REPO_ROOT).returncode == 0, path


def test_satsat_off_drops_server(tmp_path: Path) -> None:
    """PREP_SATSAT_OFF에 넣은 서버는 연결 목록에서 빠진다 (부르면 '설정에 없는 서버')."""
    s = load_settings(
        {
            "PREP_DATA_DIR": str(tmp_path),
            "PREP_SATSAT": "fire=http://127.0.0.1:8000;admin=http://127.0.0.1:8001",
            "PREP_SATSAT_OFF": " fire ",
        }
    )
    assert [x.name for x in s.satsat] == ["admin"] and s.satsat_off == ("fire",)
    with pytest.raises(ConfigError):
        load_settings({"PREP_DATA_DIR": str(tmp_path), "PREP_SATSAT_OFF": "Fire!"})


def test_model_keep_alive(tmp_path: Path) -> None:
    """PREP_MODEL_KEEP_ALIVE: -1(계속)은 숫자로 보낸다. 비우면 keep_alive를 보내지 않는다."""
    from prep.models import OllamaJson

    assert (
        load_settings(
            {"PREP_DATA_DIR": str(tmp_path), "PREP_MODEL_KEEP_ALIVE": "-1"}
        ).model_keep_alive
        == "-1"
    )
    with pytest.raises(ConfigError):
        load_settings({"PREP_DATA_DIR": str(tmp_path), "PREP_MODEL_KEEP_ALIVE": "forever"})
    sent: list[dict] = []

    def poster(url: str, payload: dict, timeout: float) -> dict:
        sent.append(payload)
        return {"message": {"content": "{}"}}

    OllamaJson("m", poster=poster, keep_alive="-1").generate_json("s", "u", {})
    OllamaJson("m", poster=poster, keep_alive="30m").warm()
    OllamaJson("m", poster=poster).generate_json("s", "u", {})
    assert sent[0]["keep_alive"] == -1 and sent[1]["keep_alive"] == "30m"
    assert "keep_alive" not in sent[2]
