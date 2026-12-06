"""내보내기(HWP·PDF): 출처가 각주로 따라간다 (PRD 완료 기준 10), 외부 자료 약관, 작업 파일 정리.

한글을 실제로 부르는 시험은 `PREP_TEST_HWP=1`일 때만 (한글이 설치된 PC).
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path

import pytest
from satsat.store.workdir import plaintext_workdir

from prep.agent.deck import ExternalItem, ExternalQuery
from prep.agent.pipeline import build_deck
from prep.export.doc import build_export
from prep.export.hwp import Exporter, ExportUnavailable, write
from test_deck_flow import FIRE, OV, FakeSatsat, RuleModel, pool
from test_external import DIS, DIS_OV, DisModel

MARK = "설명표식VV"


def _fire_deck():
    return build_deck(FIRE, OV, model=RuleModel(), pool=pool(FakeSatsat()), user="kim")


def test_every_sentence_has_footnote_without_internal_urls() -> None:
    deck = _fire_deck()
    doc = build_export(deck, FIRE, created_at="2026-12-04T12:00:00+00:00")
    assert doc.blocks[0].kind == "title" and doc.blocks[0].text == OV
    assert "2026. 12. 04. 21:00" in doc.blocks[1].text  # 한국 시각
    sentences = [b for b in doc.blocks if b.text.startswith(("□ ", "○ "))]
    assert sentences and all(b.notes for b in sentences)  # 모든 문장에 각주
    n_sent = len(deck.all_sentences) + len(deck.summary)
    assert len(sentences) == n_sent
    # 각주는 짧게(문서 이름·쪽), 같은 근거가 다시 나오면 '앞 주 n)과 같음' (P-32)
    assert "화재감정 SOP 3쪽" in doc.footnotes
    assert not any("화재 샅샅" in n for n in doc.footnotes)
    assert any(n.startswith("앞 주 ") for n in doc.footnotes)
    assert any("(AI 판독)" in n for n in doc.footnotes)  # R2 근거 표시
    # 끝의 출처 목록은 작은 글씨로, 서버까지
    small = [b for b in doc.blocks if b.kind == "small"]
    assert small and any("화재감정 SOP 3쪽 · 화재 샅샅" in b.text for b in small)
    text = "\n".join(b.text for b in doc.blocks) + "\n".join(doc.footnotes)
    assert "127.0.0.1" not in text and "/view?" not in text  # 내부 주소 없음
    heads = [b.text for b in doc.blocks if b.kind == "heading"]
    assert (
        heads[0] == "Ⅰ. 핵심 요약"
        and heads[-1].endswith("출처")
        and any("확인 필요" in h for h in heads)
    )


def test_live_section_follows_terms_and_policy() -> None:
    deck = build_deck(DIS, DIS_OV, model=DisModel({"disaster_name": "", "disaster_kind": "태풍",
                      "region": "누리도 바다솔시", "stage": ""}), pool=pool(FakeSatsat()),
                      user="kim")  # fmt: skip
    deck.external = [
        ExternalItem("X1", "naver_news", "R4", "<b>태풍</b> 진로 &quot;속보&quot;",
                     "https://news.example/a", f"뉴스 설명 {MARK}", "2026-12-04T20:00:00+09:00",
                     "2026-12-04T12:00:00+00:00", "2026-12-25T12:00:00+00:00"),
        ExternalItem("X2", "kma_warning", "R3", "[기상특보] 태풍경보 발표",
                     "https://www.weather.go.kr/w/special-report/overall.do",
                     "(1) 태풍경보 : 누리도(바다솔)", "2026-12-04T20:00:00+09:00",
                     "2026-12-04T12:00:00+00:00", meta="기상청"),
    ]  # fmt: skip
    deck.external_queries = [ExternalQuery("naver_news", "누리도 바다솔시 태풍", "sent",
                                           "2026-12-04T12:00:00+00:00", 1)]  # fmt: skip
    # R4 정책 ask, 답 없음 → 뉴스는 빠짐
    doc = build_export(deck, DIS)
    lines = [b.text for b in doc.blocks]
    assert any("[공공 공식] [기상특보] 태풍경보 발표" in t for t in lines)
    assert (
        "  (1) 태풍경보 : 누리도(바다솔)" not in lines and "(1) 태풍경보 : 누리도(바다솔)" in lines
    )
    assert not any("진로" in t for t in lines)
    assert any("외부 검색에 쓴 낱말 '누리도 바다솔시 태풍'" in t for t in lines)
    # 넣기로 답하면 뉴스는 제목(태그 풀어)·원문 링크만, 설명문은 넣지 않음 (P-09)
    deck.tier_answers["R4"] = "include"
    doc = build_export(deck, DIS)
    news = next(b for b in doc.blocks if "진로" in b.text)
    assert news.text.startswith('- [언론] 태풍 진로 "속보" (')  # 뒤에 보도 시점 (최신·과거)
    assert "https://news.example/a" in news.notes[0] and "네이버 뉴스 검색 결과" in news.notes[0]
    assert MARK not in "\n".join(b.text for b in doc.blocks) + "\n".join(doc.footnotes)
    # 공식 자료가 언론보다 먼저
    order = [b.text for b in doc.blocks if b.text.startswith(("- [공공", "- [언론"))]
    assert order[0].startswith("- [공공") and order[1].startswith("- [언론")


class FakeOps:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def style(self, height: int, bold: bool) -> None:
        self.calls.append(("style", height, bold))

    def center(self, on: bool) -> None:
        self.calls.append(("center", on))

    def text(self, s: str) -> None:
        self.calls.append(("text", s))

    def footnote(self, s: str) -> None:
        self.calls.append(("fn", s))

    def picture(self, path: Path, width_mm: float, height_mm: float) -> None:
        assert path.exists()  # 작업 폴더에 잠깐 있는 파일
        self.calls.append(("pic", path.name, width_mm, height_mm))

    def para(self) -> None:
        self.calls.append(("para",))

    def save(self, hwp: Path, pdf: Path) -> None:
        self.dir = hwp.parent
        hwp.write_bytes(b"HWP" + MARK.encode())
        pdf.write_bytes(b"%PDF")

    def close(self) -> None:
        self.calls.append(("close",))


def test_writer_puts_footnote_right_after_sentence() -> None:
    doc = build_export(_fire_deck(), FIRE)
    ops = FakeOps()
    write(doc, ops)
    first = next(i for i, c in enumerate(ops.calls) if c[0] == "text" and c[1].startswith("□ "))
    assert ops.calls[first + 1][0] == "fn"  # 문장 바로 뒤 각주
    assert ops.calls[0] == ("center", True) and ("center", False) in ops.calls
    assert sum(1 for c in ops.calls if c[0] == "fn") == len(doc.footnotes)


def test_exporter_cleans_workdir_and_returns_bytes(tmp_path: Path) -> None:
    @contextmanager
    def workdir(purpose: str):
        with plaintext_workdir(tmp_path / "work", purpose, require_encrypted=False) as p:
            yield p

    ops = FakeOps()
    hwp, pdf = Exporter(workdir, lambda: ops).render(build_export(_fire_deck(), FIRE))
    assert hwp.startswith(b"HWP") and pdf == b"%PDF"
    assert ops.calls[-1] == ("close",) and not ops.dir.exists()  # 작업 파일은 바로 지움
    assert list((tmp_path / "work").iterdir()) == []

    def broken() -> FakeOps:
        raise ExportUnavailable("한글 없음")

    with pytest.raises(ExportUnavailable):
        Exporter(workdir, broken).render(build_export(_fire_deck(), FIRE))
    assert list((tmp_path / "work").iterdir()) == []


@pytest.mark.skipif(os.environ.get("PREP_TEST_HWP") != "1", reason="한글 설치 PC에서만")
def test_real_hangul_footnotes_in_pdf(tmp_path: Path) -> None:
    import pypdfium2

    @contextmanager
    def workdir(purpose: str):
        with plaintext_workdir(tmp_path / "work", purpose, require_encrypted=False) as p:
            yield p

    hwp, pdf = Exporter(workdir).render(build_export(_fire_deck(), FIRE))
    assert hwp[:4] == bytes.fromhex("D0CF11E0")  # HWP 5 (OLE)
    out = tmp_path / "d.pdf"
    out.write_bytes(pdf)
    doc = pypdfium2.PdfDocument(str(out))
    text = "".join(doc[i].get_textpage().get_text_range() for i in range(len(doc)))
    doc.close()
    assert "1) 화재감정 SOP 3쪽 · 화재 샅샅" in text  # 각주로 따라감
    assert "Ⅰ. 핵심 요약" in text


def test_web_export_owner_only_audit_and_unavailable(tmp_path: Path) -> None:
    from satsat.security import auth
    from satsat.security.keys import InMemoryKeyProvider
    from satsat.store.storage import Storage

    from prep.config import REPO_ROOT, Settings
    from prep.deckstore import DeckStore
    from prep.templates import load_templates
    from prep.web.app import PrepContext
    from prep.web.runner import DeckRunner
    from test_web import PW, client, make_deck

    storage = Storage(tmp_path / "data", InMemoryKeyProvider(), require_encrypted_workdir=False)
    templates = load_templates(REPO_ROOT / "templates")
    store = DeckStore(storage)
    runner = DeckRunner(store, templates, model_factory=RuleModel, pool=pool(FakeSatsat()))
    ops = FakeOps()
    exp = Exporter(lambda p: plaintext_workdir(tmp_path / "work", p, require_encrypted=False),
                   lambda: ops)  # fmt: skip
    c = PrepContext(Settings(data_dir=tmp_path / "data"), storage.connect(), store, templates,
                    runner, start_worker=False, exporter=exp)  # fmt: skip
    auth.ensure_schema(c.conn)
    for name in ("kim", "lee"):
        auth.add_user(c.conn, name, PW)

    anon = client(c)
    kim = client(c, "kim")
    did = make_deck(c, kim)
    assert anon.get(f"/api/decks/{did}/export/hwp").status_code == 401
    assert client(c, "lee").get(f"/api/decks/{did}/export/hwp").status_code == 404
    assert kim.get(f"/api/decks/{did}/export/docx").status_code == 404
    r = kim.get(f"/api/decks/{did}/export/hwp")
    assert r.status_code == 200 and r.content.startswith(b"HWP")
    assert r.headers["content-disposition"].startswith('attachment; filename="PREP-')
    assert r.headers["cache-control"] == "no-store"
    assert kim.get(f"/api/decks/{did}/export/pdf").content == b"%PDF"
    rows = c.conn.execute("SELECT target FROM audit_log WHERE action='export'").fetchall()
    assert rows == [(f"{did}:hwp",), (f"{did}:pdf",)]
    assert list((tmp_path / "work").iterdir()) == []  # 작업 파일 없음

    c.exporter = None  # 한글 없는 서버
    r = kim.get(f"/api/decks/{did}/export/pdf")
    assert r.status_code == 503 and "인쇄" in r.json()["detail"]
    store.close()


def test_repeated_footnotes_point_back_and_figures_go_in_sections() -> None:
    import io

    from PIL import Image

    from prep.export.doc import Block, _shorten_repeats, figure_candidates
    from prep.export.hwp import figure_size, write

    blocks = [Block("item", "가", ["문서A 1쪽"]), Block("item", "나", ["문서B 2쪽", "문서A 1쪽"]),
              Block("item", "다", ["문서B 2쪽"])]  # fmt: skip
    _shorten_repeats(blocks)
    assert [n for b in blocks for n in b.notes] == [
        "문서A 1쪽", "문서B 2쪽", "앞 주 1)과 같음", "앞 주 2)과 같음"]  # fmt: skip

    deck = _fire_deck()
    assert figure_candidates(deck) == []  # 그림 쪽이 없으면 없음
    eid = deck.all_sentences[0].evidence_ids[0]
    deck.evidence[eid].has_figure = True
    cands = figure_candidates(deck)
    assert cands and cands[0][1] == eid and len({s for s, _ in cands}) == len(cands)

    buf = io.BytesIO()
    Image.new("RGB", (800, 1200), "white").save(buf, format="PNG")
    png = buf.getvalue()
    doc = build_export(deck, FIRE, figures={eid: png})
    figs = [b for b in doc.blocks if b.kind == "figure"]
    assert len(figs) == 1 and figs[0].text.startswith("그림 1. ") and figs[0].image == png
    assert build_export(deck, FIRE, figures={}).blocks == [
        b for b in build_export(deck, FIRE).blocks
    ]  # 그림을 못 받으면 그림 없이
    assert figure_size(png) == (80.0, 120.0)  # 세로로 긴 쪽은 높이 120mm에 맞춤

    ops = FakeOps()
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        write(doc, ops, Path(d))
    pics = [c for c in ops.calls if c[0] == "pic"]
    assert pics == [("pic", pics[0][1], 80.0, 120.0)]
    assert ("style", 800, False) not in ops.calls  # 각주 글씨는 HwpOps가 따로(8pt)


def test_to_png_and_fetch_figures_skip_failures() -> None:
    import io

    from PIL import Image

    from prep.export.figures import to_png

    buf = io.BytesIO()
    Image.new("RGB", (3000, 1000), "white").save(buf, format="WEBP")
    png = to_png(buf.getvalue())
    with Image.open(io.BytesIO(png)) as im:
        assert im.format == "PNG" and max(im.size) == 1600
    with pytest.raises(ValueError):
        to_png(b"not an image")
