"""웹 서버 지킴이: `prep.cli serve`를 띄우고, 죽으면 잠시 뒤 다시 띄운다.
작업 스케줄러가 pythonw로 실행한다.

  pythonw scripts\\serve_forever.py

- PC에 로그인하면 `scripts/register_web_task.ps1`이 등록한 작업이 이것을 실행한다.
- 설정은 저장소 `.env`를 그대로 읽는다(포트·데이터 폴더·샅샅 주소).
- 외부 주기 수집은 서버 안 스레드가 한다.
- Ollama 지키기는 샅샅 지킴이가 이미 한다(같은 Ollama를 공유) — 여기서는 하지 않는다.
- 서버가 끝날 때마다 시각·종료 코드·실행 초만 `PREP_DATA_DIR/logs/serve_forever.log`에 한 줄
  (밤사이 꺼진 원인 찾기용). 서버 출력·덱 내용은 남기지 않는다. 기록 실패는 무시.
"""

from __future__ import annotations

import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
RETRY_SECONDS = 10  # 죽은 뒤 다시 띄우기까지
MAX_RETRY_SECONDS = 120  # 계속 바로 죽으면 간격을 늘린다
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
MAX_LOG_BYTES = 256 * 1024  # 넘으면 앞부분을 버린다


def log_path() -> Path | None:
    """`.env`의 PREP_DATA_DIR 아래 logs/serve_forever.log (설정이 없으면 기록 안 함)."""
    sys.path.insert(0, str(REPO / "src"))
    try:
        from prep.config import read_dotenv
    except ImportError:
        return None
    data = read_dotenv(REPO / ".env").get("PREP_DATA_DIR", "")
    return Path(data) / "logs" / "serve_forever.log" if data else None


def record(path: Path | None, code: int, seconds: float, wait: int) -> None:
    """숫자만 한 줄: 시각 · 종료 코드 · 실행 초 · 다시 띄우기까지 초."""
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > MAX_LOG_BYTES:
            keep = path.read_text(encoding="utf-8")[-MAX_LOG_BYTES // 2 :]
            path.write_text(keep, encoding="utf-8")
        stamp = datetime.now().isoformat(timespec="seconds")
        with path.open("a", encoding="utf-8") as f:
            f.write(f"{stamp} 종료코드={code} 실행초={int(seconds)} 대기초={wait}\n")
    except OSError:
        pass


def main() -> None:
    python = Path(sys.executable).with_name("python.exe")  # 서버는 콘솔 없는 python으로
    cmd = [str(python), "-m", "prep.cli", "serve"]
    wait = RETRY_SECONDS
    log = log_path()
    while True:
        started = time.monotonic()
        proc = subprocess.run(
            cmd, cwd=REPO, creationflags=NO_WINDOW,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )  # fmt: skip
        # 오래 잘 돌다 죽었으면 바로, 시작하자마자 죽으면(샅샅·Ollama 대기 등) 간격을 늘려 가며
        ran = time.monotonic() - started
        wait = RETRY_SECONDS if ran > 300 else min(wait * 2, MAX_RETRY_SECONDS)
        record(log, proc.returncode, ran, wait)
        time.sleep(wait)


if __name__ == "__main__":
    main()
