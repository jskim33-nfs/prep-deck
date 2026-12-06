"""한글 자동화로 HWPX·PDF 만들기 (ARCHITECTURE 3절 — 샅샅 D-12의 한글 자동화 경험 재사용).

- 출처 주는 한글의 진짜 미주(InsertEndnote) → HWP·PDF 모두 문서 끝에 번호대로 모인다. 쪽 아래
  각주는 본문을 가려 뒤로 뺐다(사용자 2026-12-06, P-32 보강).
- 파일은 **암호화 작업 폴더**(샅샅 Storage.workdir, EFS)에서만 만들고, 바로 읽어 메모리로 넘긴 뒤
  폴더째 지운다(SECURITY 2절). 응답도 메모리에서.
- 한글은 한 번에 하나(잠금). 한컴 보안 모듈이 등록돼 있지 않으면 승인 창에 멈추므로 바로 실패.
- 한글이 없는 PC에서는 `ExportUnavailable` → 화면은 '브라우저 인쇄로 PDF'를 안내한다.
"""

from __future__ import annotations

import io
import logging
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Protocol

from prep.export.doc import ExportDoc

log = logging.getLogger(__name__)

LOCK_WAIT = 60.0
# 글자 크기(1/100pt)·굵게
STYLE = {
    "title": (1600, True),
    "meta": (1000, False),
    "heading": (1300, True),
    "item": (1100, False),
    "sub": (1100, False),
    "note": (1000, False),
    "plain": (1050, False),
    "small": (900, False),  # 끝의 출처 목록 — 본문보다 작게 (P-32)
    "figure": (900, False),  # 그림 설명 줄
    "excerpt": (950, False),  # 근거 원문 발췌 — 핵심 문구(굵게) 아래 보통 글씨 (P-33)
}
FOOTNOTE_HEIGHT = 800  # 미주 8pt (P-32: 출처가 본문을 가리지 않게)
FIGURE_WIDTH_MM = 110.0  # 한 장일 때
FIGURE_MAX_HEIGHT_MM = 120.0
# 두 장 나란히 (쪽 전체 이미지 두 장이 한 줄에, P-33) — 한글 기본 본문 폭(약 150mm) 안에
PAIR_WIDTH_MM = 70.0
PAIR_MAX_HEIGHT_MM = 99.0
INDENT = {"sub": "  ", "plain": "  ", "note": "  ", "excerpt": "      "}


class ExportUnavailable(RuntimeError):
    """한글이 없거나 쓸 수 없음 (또는 다른 내보내기가 오래 쓰는 중)."""


class Ops(Protocol):
    """한글 문서에 하는 일 (시험에서는 기록용 가짜로 바꾼다)."""

    def style(self, height: int, bold: bool) -> None: ...
    def center(self, on: bool) -> None: ...
    def text(self, s: str) -> None: ...
    def footnote(self, s: str) -> None: ...
    def picture(self, path: Path, width_mm: float, height_mm: float) -> None: ...
    def para(self) -> None: ...
    def save(self, hwp: Path, pdf: Path) -> None: ...
    def close(self) -> None: ...


def figure_size(
    png: bytes, width_mm: float = FIGURE_WIDTH_MM, max_height_mm: float = FIGURE_MAX_HEIGHT_MM
) -> tuple[float, float]:
    """그림 크기(mm): 폭 width_mm, 높이가 넘치면 높이에 맞춰 줄인다."""
    from PIL import Image

    with Image.open(io.BytesIO(png)) as im:
        w, h = im.size
    width, height = width_mm, width_mm * h / max(w, 1)
    if height > max_height_mm:
        width, height = width * max_height_mm / height, max_height_mm
    return round(width, 1), round(height, 1)


def write(doc: ExportDoc, ops: Ops, workdir: Path | None = None) -> None:
    """workdir: 그림 파일을 잠깐 둘 암호화 작업 폴더(없으면 그림은 설명 줄만)."""
    for i, blk in enumerate(doc.blocks):
        height, bold = STYLE[blk.kind]
        if blk.kind == "figure":
            ops.center(True)
            if blk.images and workdir is not None:
                pair = len(blk.images) > 1
                for k, png in enumerate(blk.images):
                    path = workdir / f"fig{i}_{k}.png"
                    path.write_bytes(png)
                    if k:
                        ops.text("  ")
                    size = (figure_size(png, PAIR_WIDTH_MM, PAIR_MAX_HEIGHT_MM) if pair
                            else figure_size(png))  # fmt: skip
                    ops.picture(path, *size)
                ops.para()
            ops.style(height, bold)
            for line in blk.text.split("\n"):  # 두 장이면 설명도 한 줄씩 (한 줄에 붙이면 잘림)
                ops.text(line)
                ops.para()
            ops.center(False)
            continue
        if blk.kind == "heading" and i:
            ops.style(600, False)
            ops.para()  # 장 앞 빈 줄 (작게)
        ops.center(blk.kind == "title")
        indent = INDENT.get(blk.kind, "")
        if blk.strong:  # 핵심 문구만 굵게, 나머지는 보통 (P-33)
            ops.style(height, True)
            ops.text(indent + blk.strong)
            indent = ""
        ops.style(height, bold)
        ops.text(indent + blk.text)
        for n in blk.notes:
            ops.footnote(n)
        ops.para()
        if blk.kind == "title":
            ops.para()


class HwpOps:
    """실제 한글(HWPFrame.HwpObject)."""

    def __init__(self) -> None:
        try:
            import pythoncom
            import win32com.client as win32
        except ImportError as e:
            raise ExportUnavailable("pywin32 없음") from e
        pythoncom.CoInitialize()
        try:
            self.hwp = win32.gencache.EnsureDispatch("HWPFrame.HwpObject")
        except Exception as e:  # noqa: BLE001 — 한글 미설치·COM 등록 없음
            pythoncom.CoUninitialize()
            raise ExportUnavailable("한글 없음") from e
        if not self.hwp.RegisterModule("FilePathCheckDLL", "FilePathCheckerModuleExample"):
            self.close()
            raise ExportUnavailable("한글 보안 모듈 미등록")
        self.hwp.XHwpWindows.Item(0).Visible = False

    def _run(self, action: str, pset_name: str, **values: object) -> None:
        ps = getattr(self.hwp.HParameterSet, pset_name)
        self.hwp.HAction.GetDefault(action, ps.HSet)
        for k, v in values.items():
            setattr(ps, k, v)
        self.hwp.HAction.Execute(action, ps.HSet)

    def style(self, height: int, bold: bool) -> None:
        self._run("CharShape", "HCharShape", Height=height, Bold=1 if bold else 0)

    def center(self, on: bool) -> None:
        self._run("ParagraphShape", "HParaShape", AlignType=3 if on else 0)  # 3 가운데·0 양쪽

    def text(self, s: str) -> None:
        if s:
            self._run("InsertText", "HInsertText", Text=s)

    def footnote(self, s: str) -> None:
        self.hwp.HAction.Run("InsertEndnote")  # 미주 칸(문서 끝)으로 들어감
        self._run("ParagraphShape", "HParaShape", AlignType=1)  # 왼쪽 (링크가 벌어지지 않게)
        self._run("CharShape", "HCharShape", Height=FOOTNOTE_HEIGHT, Bold=0)
        self.text(s)
        self.hwp.HAction.Run("CloseEx")  # 본문으로 돌아옴

    def picture(self, path: Path, width_mm: float, height_mm: float) -> None:
        # 문서에 넣기(Embedded)·크기 지정(sizeoption 1, mm) — 파일은 작업 폴더째 지워진다
        ctrl = self.hwp.InsertPicture(str(path), True, 1, False, False, 0, width_mm, height_mm)
        if not ctrl:
            raise ExportUnavailable("그림 넣기 실패")
        prop = ctrl.Properties  # 글자처럼 취급 → 두 장이 한 줄에 나란히
        prop.SetItem("TreatAsChar", True)
        ctrl.Properties = prop
        self.hwp.HAction.Run("Cancel")  # 그림 선택을 풀고 본문으로

    def para(self) -> None:
        self.hwp.HAction.Run("BreakPara")

    def save(self, hwp: Path, pdf: Path) -> None:
        # HWPX(개방형 한글 문서, P-33 — 사용자 요청)
        if not self.hwp.SaveAs(str(hwp), "HWPX", ""):
            raise ExportUnavailable("HWPX 저장 실패")
        ps = self.hwp.HParameterSet.HFileOpenSave
        self.hwp.HAction.GetDefault("FileSaveAsPdf", ps.HSet)
        ps.filename = str(pdf)
        ps.Format = "PDF"
        if not self.hwp.HAction.Execute("FileSaveAsPdf", ps.HSet):
            raise ExportUnavailable("PDF 저장 실패")

    def close(self) -> None:
        import pythoncom

        try:
            self.hwp.Clear(1)
            self.hwp.Quit()
        except Exception:  # noqa: BLE001 — 닫다가 실패해도 응답은 이미 만듦
            log.warning("한글 종료 실패")
        finally:
            pythoncom.CoUninitialize()


Workdir = Callable[[str], AbstractContextManager[Path]]


class Exporter:
    def __init__(self, workdir: Workdir, ops_factory: Callable[[], Ops] = HwpOps) -> None:
        self.workdir = workdir
        self.ops_factory = ops_factory
        self._lock = threading.Lock()

    def render(self, doc: ExportDoc) -> tuple[bytes, bytes]:
        """(HWPX 바이트, PDF 바이트). 파일은 암호화 작업 폴더 안에서만 잠깐 있다."""
        if not self._lock.acquire(timeout=LOCK_WAIT):
            raise ExportUnavailable("다른 내보내기가 진행 중")
        t0 = time.monotonic()
        try:
            with self.workdir("export") as wd:
                ops = self.ops_factory()
                try:
                    write(doc, ops, wd)
                    ops.save(wd / "deck.hwpx", wd / "deck.pdf")
                finally:
                    ops.close()
                out = (wd / "deck.hwpx").read_bytes(), (wd / "deck.pdf").read_bytes()
        except OSError as e:
            raise ExportUnavailable("파일 처리 실패") from e
        finally:
            self._lock.release()
        log.info("내보내기 문단 %d 각주 %d 초 %.1f", len(doc.blocks), len(doc.footnotes),
                 time.monotonic() - t0)  # fmt: skip
        return out


def iter_lines(doc: ExportDoc) -> Iterator[str]:
    """시험·확인용: 문단과 각주를 글로."""
    for blk in doc.blocks:
        head = "[그림] " if blk.kind == "figure" else ""
        yield head + blk.strong + blk.text + "".join(f" [주: {n}]" for n in blk.notes)
