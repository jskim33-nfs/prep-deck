"""내보내기 재료를 샅샅에서 받기 (P-32·P-33): 근거 쪽 글·그림 설명(원문 발췌·그림 고르기)과
고른 그림.

- 쪽 글·그림·이미지는 샅샅 API로만(쪽 API, '/img/<id>', 서비스 토큰 + 요청자). 샅샅
  워터마크(열람자·시각)는 그대로 둔다. 받은 것은 메모리에서만 다루고, 파일은 한글 단계가
  암호화 작업 폴더에서만 쓴다.
- 고르는 규칙은 `export.material.pick_figures`(관련도·섹션당·문서당 장수).
- 못 받은 쪽·그림은 빼고 내보내기는 계속한다. 로그엔 숫자만.
"""

from __future__ import annotations

import io
import logging

from prep.agent.deck import Deck
from prep.client.satsat import SatsatError, SatsatPool
from prep.export.material import PageInfo, figure_candidates, judge_figures, pick_figures
from prep.models import JsonModel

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


def fetch_material(
    deck: Deck, pool: SatsatPool, user: str, model: JsonModel | None = None
) -> tuple[dict[str, PageInfo], dict[str, bytes]]:
    """(근거 id → 쪽 글·그림 설명, 근거 id → png). 덱 문장이 쓴 근거만.
    model: 그림 후보의 주제 판정(로컬, `judge_figures`). 없으면 낱말 규칙만."""
    pages: dict[str, PageInfo] = {}
    images: dict[str, str] = {}
    failed = 0
    for ev in deck.used_evidence():
        try:
            p = pool.get(ev.server).page(ev.doc_id, ev.page_no, user=user)
        except (SatsatError, KeyError):
            failed += 1
            continue
        pages[ev.id] = PageInfo(p.text, p.figure)
        if p.image:
            images[ev.id] = p.image
    figures: dict[str, bytes] = {}
    cands = figure_candidates(deck, pages)
    off = judge_figures(deck, pages, cands, model)
    for eids in pick_figures(deck, pages, set(cands) - off).values():
        for eid in eids:
            if eid not in images:
                continue
            try:
                ev = deck.evidence[eid]
                figures[eid] = to_png(pool.get(ev.server).image(images[eid], user=user))
            except (SatsatError, ValueError, KeyError):
                failed += 1
    log.info("내보내기 재료 쪽 %d 그림 후보 %d 주제 밖 %d 넣음 %d 실패 %d",
             len(pages), len(cands), len(off), len(figures), failed)  # fmt: skip
    return pages, figures
