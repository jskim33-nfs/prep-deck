"""암호화 저장 (P-06): 샅샅의 Storage(SQLCipher DB + AES-GCM 파일)를 그대로 쓰되 키는 PREP 것.

- 마스터 키: Windows 자격 증명 관리자 `prep-master-key` (샅샅 키와 별개)
- 데이터 폴더 표식 `prep-data`: 샅샅 데이터 폴더를 실수로 지정하면 거부한다
"""

from __future__ import annotations

from pathlib import Path

from satsat.security.keys import KeyProvider, WindowsCredentialKeyProvider
from satsat.store.storage import Storage

from prep.config import ConfigError, Settings

KEY_TARGET = "prep-master-key"
KEY_USER = "prep"
KEY_COMMENT = "PREP 회의 자료 마스터 키 - 삭제하면 저장된 덱을 열 수 없음"
MARKER = "prep-data"


def key_provider(*, create: bool = False) -> WindowsCredentialKeyProvider:
    return WindowsCredentialKeyProvider(
        KEY_TARGET, create=create, user=KEY_USER, comment=KEY_COMMENT
    )


def check_data_dir(data_dir: Path) -> None:
    """다른 프로그램(샅샅)의 데이터 폴더면 거부. 비었거나 PREP 것이면 통과(표식을 남김)."""
    data_dir.mkdir(parents=True, exist_ok=True)
    marker = data_dir / MARKER
    if marker.exists():
        return
    if any(data_dir.iterdir()):
        raise ConfigError("비어 있지 않은 다른 폴더입니다. 데이터 폴더는 새 폴더로 지정하세요.")
    marker.write_text("PREP 데이터 폴더 (암호화). 지우지 마세요.\n", encoding="utf-8")


def open_store(settings: Settings, keys: KeyProvider | None = None) -> Storage:
    check_data_dir(settings.data_dir)
    return Storage(settings.data_dir, keys or key_provider())
