"""웹 서버 지킴이: `prep.cli serve`를 띄우고, 죽으면 잠시 뒤 다시 띄운다.
작업 스케줄러가 pythonw로 실행한다.

  pythonw scripts\\serve_forever.py

- PC에 로그인하면 `scripts/register_web_task.ps1`이 등록한 작업이 이것을 실행한다.
- 설정은 저장소 `.env`를 그대로 읽는다(포트·데이터 폴더·샅샅 주소).
- 외부 주기 수집은 서버 안 스레드가 한다.
- Ollama 지키기는 샅샅 지킴이가 이미 한다(같은 Ollama를 공유) — 여기서는 하지 않는다.
- 화면·파일에 아무것도 쓰지 않는다 (서버도 로그에 덱 ID·단계·숫자만).
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
RETRY_SECONDS = 10  # 죽은 뒤 다시 띄우기까지
MAX_RETRY_SECONDS = 120  # 계속 바로 죽으면 간격을 늘린다
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def main() -> None:
    python = Path(sys.executable).with_name("python.exe")  # 서버는 콘솔 없는 python으로
    cmd = [str(python), "-m", "prep.cli", "serve"]
    wait = RETRY_SECONDS
    while True:
        started = time.monotonic()
        subprocess.run(
            cmd, cwd=REPO, creationflags=NO_WINDOW,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )  # fmt: skip
        # 오래 잘 돌다 죽었으면 바로, 시작하자마자 죽으면(샅샅·Ollama 대기 등) 간격을 늘려 가며
        long_run = time.monotonic() - started > 300
        wait = RETRY_SECONDS if long_run else min(wait * 2, MAX_RETRY_SECONDS)
        time.sleep(wait)


if __name__ == "__main__":
    main()
