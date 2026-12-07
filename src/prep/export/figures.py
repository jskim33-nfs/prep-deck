"""내보내기 재료를 샅샅에서 받기 (P-32·P-33): 근거 쪽 글·그림 설명(원문 발췌·그림 고르기)과
고른 그림. 그림은 덱을 만들 때 골라 두고(`choose_figures`, P-37) 화면·내보내기가 함께 쓴다.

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


def _fetch_pages(
    deck: Deck, pool: SatsatPool, user: str
) -> tuple[dict[str, PageInfo], dict[str, str], int]:
    """(근거 id → 쪽 글·그림 설명, 근거 id → 그림 경로, 실패 수). 덱 문장이 쓴 근거만."""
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
    return pages, images, failed


def choose_figures(deck: Deck, pool: SatsatPool, user: str, model: JsonModel | None) -> None:
    """참고 그림을 골라 덱에 적어 둔다(P-37) — 낱말 규칙 → 로컬 모델 주제 판정 → 장수 제한.
    화면과 내보내기가 같은 그림을 쓴다. 샅샅에서 쪽을 못 받으면 그 근거만 빠진다."""
    pages, images, failed = _fetch_pages(deck, pool, user)
    cands = figure_candidates(deck, pages)
    off = judge_figures(deck, pages, cands, model)
    picked = pick_figures(deck, pages, {e for e in cands if e not in off and e in images})
    deck.figures = picked
    deck.figure_images = {e: images[e] for eids in picked.values() for e in eids}
    log.info("그림 고르기 쪽 %d 후보 %d 주제 밖 %d 고름 %d 실패 %d", len(pages), len(cands),
             len(off), len(deck.figure_images), failed)  # fmt: skip


def figure_png(deck: Deck, eid: str, pool: SatsatPool, user: str, max_px: int = MAX_PX) -> bytes:
    """골라 둔 그림 하나(png). 화면·내보내기 공용.
    없거나 못 받으면 KeyError·SatsatError·ValueError."""
    if not any(eid in v for v in deck.shown_figures().values()):
        raise KeyError(eid)
    ev = deck.evidence[eid]
    return to_png(pool.get(ev.server).image(deck.figure_images[eid], user=user), max_px)


def fetch_material(
    deck: Deck, pool: SatsatPool, user: str, model: JsonModel | None = None
) -> tuple[dict[str, PageInfo], dict[str, bytes]]:
    """(근거 id → 쪽 글·그림 설명, 근거 id → png). 덱 문장이 쓴 근거만.
    덱에 골라 둔 그림(P-37)이 있으면 그대로, 없으면(이전 덱) 여기서 고른다
    (model: 그림 후보의 주제 판정, 없으면 낱말 규칙만)."""
    if deck.figures is None:
        choose_figures(deck, pool, user, model)
    pages, _, failed = _fetch_pages(deck, pool, user)
    figures: dict[str, bytes] = {}
    for eids in deck.shown_figures().values():
        for eid in eids:
            try:
                figures[eid] = figure_png(deck, eid, pool, user)
            except (SatsatError, ValueError, KeyError):
                failed += 1
    log.info("내보내기 재료 쪽 %d 그림 %d 실패 %d", len(pages), len(figures), failed)
    return pages, figures
