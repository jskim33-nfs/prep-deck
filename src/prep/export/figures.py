"""내보내기 그림: 샅샅 쪽 이미지를 받아 한글이 읽는 png로 (P-32).

- 고르는 것은 `doc.figure_candidates`(근거 쪽 중 샅샅이 그림·사진을 본 쪽, 섹션마다 하나).
- 이미지는 샅샅 API로만(쪽 API가 준 '/img/<id>', 서비스 토큰 + 요청자). 샅샅 워터마크(열람자·시각)는
  그대로 둔다. 받은 바이트는 메모리에서 바꾸고, 파일은 한글 단계가 암호화 작업 폴더에서만 쓴다.
- 그림을 못 받아도 내보내기는 계속한다(그림 없이). 로그엔 숫자만.
"""

from __future__ import annotations

import io
import logging

from prep.agent.deck import Deck
from prep.client.satsat import SatsatError, SatsatPool
from prep.export.doc import figure_candidates

log = logging.getLogger(__name__)

MAX_PX = 1600  # 긴 변 — 문서 크기를 줄이고 인쇄에는 넉넉하게


def to_png(data: bytes, max_px: int = MAX_PX) -> bytes:
    """이미지 바이트(webp 등) → png. 그림이 아니면 ValueError."""
    from PIL import Image, UnidentifiedImageError

    try:
        with Image.open(io.BytesIO(data)) as im:
            im.load()
            img = im.convert("RGB")
    except (UnidentifiedImageError, OSError) as e:
        raise ValueError("그림이 아님") from e
    img.thumbnail((max_px, max_px))
    out = io.BytesIO()
    img.save(out, format="PNG", optimize=True)
    return out.getvalue()


def fetch_figures(deck: Deck, pool: SatsatPool, user: str) -> dict[str, bytes]:
    """근거 id → png. 받지 못한 그림은 빠진다."""
    out: dict[str, bytes] = {}
    failed = 0
    for _, eid in figure_candidates(deck):
        ev = deck.evidence[eid]
        try:
            client = pool.get(ev.server)
            page = client.page(ev.doc_id, ev.page_no, user=user)
            if not page.image:
                failed += 1
                continue
            out[eid] = to_png(client.image(page.image, user=user))
        except (SatsatError, ValueError, KeyError):
            failed += 1
    log.info("내보내기 그림 %d 실패 %d", len(out), failed)
    return out
