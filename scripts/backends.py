"""Backend abstraction for PDF parsing: PyMuPDF -> poppler -> pypdf.

Every backend exposes the same page/line interface so the layout pipeline in
parse_pdf.py never depends on one library.  Selection records every attempt;
when a backend is unavailable the next one is tried instead of failing hard.
"""
from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import clean_extraction  # noqa: E402

try:
    import pymupdf as _fitz  # type: ignore
except Exception:
    try:
        import fitz as _fitz  # type: ignore
    except Exception:
        _fitz = None
try:
    import pypdf as _pypdf  # type: ignore
except Exception:
    _pypdf = None

POPPLER_TEXT_TIMEOUT = 120.0
POPPLER_PREVIEW_DPI = 110


class BackendOpenError(Exception):
    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(detail or reason)
        self.reason = reason
        self.detail = detail


def _run(cmd: list[str], timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout)


def _atomic_write(path: Path, data: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)
    return path


# ---------------------------------------------------------------------------
# Shared line helpers (same IR as parse_pdf.extract_lines historically used).


def _line_record(page_no: int, bbox: list[float], raw: str, markup: str,
                 size: float, font: str, flags: int, precision: str,
                 extra: dict | None = None) -> dict:
    record = {
        "page": page_no, "bbox": [round(float(v), 2) for v in bbox],
        "text": raw, "text_markup": markup or raw,
        "size": round(float(size), 2), "font": font, "flags": int(flags),
        "coordinate_precision": precision, "kind": "text", "role": "body",
        "structure_role": "body", "ocr": False,
    }
    if extra:
        record.update(extra)
    return record


# ---------------------------------------------------------------------------
# PyMuPDF backend (richest: fonts, superscript flags, graphics, crops).


class FitzBackend:
    name = "pymupdf"
    font_features = True
    supports_graphics = True

    def __init__(self, pdf_path: str, work_dir: Path) -> None:
        if _fitz is None:
            raise BackendOpenError("pymupdf_unavailable", "import pymupdf/fitz failed")
        try:
            self._doc = _fitz.open(pdf_path)
        except Exception as exc:
            raise BackendOpenError("cannot_open_pdf", f"{type(exc).__name__}: {str(exc)[:300]}")
        self.encrypted = bool(getattr(self._doc, "needs_pass", False))
        self._fitz = _fitz

    def page_count(self) -> int:
        return len(self._doc)

    def page_size(self, pno: int) -> tuple[float, float]:
        rect = self._doc[pno - 1].rect
        return float(rect.width), float(rect.height)

    def extract_lines(self, pno: int) -> list[dict]:
        page = self._doc[pno - 1]
        data = page.get_text("dict")
        lines: list[dict] = []
        for block in data.get("blocks", []):
            if block.get("type") != 0:
                continue
            for line in block.get("lines", []):
                spans = line.get("spans", [])
                if not spans:
                    continue
                raw = clean_extraction("".join(s.get("text", "") for s in spans))
                if not raw.strip():
                    continue
                base_size = max((float(s.get("size", 10)) for s in spans), default=10.0)
                markup_parts: list[str] = []
                for span in spans:
                    txt = clean_extraction(span.get("text", ""))
                    if not txt:
                        continue
                    flags = int(span.get("flags", 0))
                    size = float(span.get("size", base_size))
                    origin_y = float(span.get("origin", [0, 0])[1])
                    if flags & 1:
                        txt = f"<sup>{txt}</sup>"
                    elif (size < 0.80 * base_size and origin_y >
                          float(line.get("bbox", [0, 0, 0, 0])[1]) + 0.10 * base_size):
                        txt = f"<sub>{txt}</sub>"
                    markup_parts.append(txt)
                font_name = spans[0].get("font", "")
                extra: dict = {}
                if "symbol" in font_name.lower() and raw.isascii():
                    # Base-14 Symbol fonts without ToUnicode map glyphs to ASCII
                    # code points; the letters are preserved verbatim but their
                    # Greek meaning is recorded as unmapped, never guessed.
                    extra["symbol_font_unmapped"] = True
                lines.append(_line_record(
                    pno, [float(v) for v in line.get("bbox", [0, 0, 0, 0])], raw,
                    "".join(markup_parts) or raw, base_size,
                    font_name, int(spans[0].get("flags", 0)), "line", extra))
        return lines

    def raw_text(self, pno: int) -> str:
        return self._doc[pno - 1].get_text("text") or ""

    def render_preview(self, pno: int, out_path: Path) -> bool:
        try:
            pix = self._doc[pno - 1].get_pixmap(matrix=self._fitz.Matrix(1.2, 1.2), alpha=False)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = out_path.with_name(f".{out_path.stem}.tmp{out_path.suffix}")
            pix.save(str(tmp))
            os.replace(tmp, out_path)
            return True
        except Exception:
            return False

    def graphic_regions(self, pno: int) -> tuple[list[dict], list[dict]]:
        page = self._doc[pno - 1]
        pw, ph = float(page.rect.width), float(page.rect.height)
        regions: list[dict] = []
        errors: list[dict] = []

        def _as_bbox(value: Any) -> list[float] | None:
            try:
                bbox = [float(v) for v in value]
                return bbox if len(bbox) == 4 and bbox[2] > bbox[0] and bbox[3] > bbox[1] else None
            except Exception:
                return None

        try:
            for info in page.get_image_info() or []:
                bbox = _as_bbox(info.get("bbox"))
                if bbox:
                    regions.append({"bbox": bbox, "kind": "image"})
        except Exception as exc:
            errors.append({"stage": "get_image_info", "error_type": type(exc).__name__, "detail": str(exc)[:500]})
        try:
            for drawing in page.get_drawings() or []:
                bbox = _as_bbox(drawing.get("rect"))
                if not bbox:
                    continue
                width, height = bbox[2] - bbox[0], bbox[3] - bbox[1]
                if width < 3 or height < 3 or width * height < 16:
                    continue
                if width > 0.92 * pw and height > 0.92 * ph:
                    continue
                regions.append({"bbox": bbox, "kind": "drawing"})
        except Exception as exc:
            errors.append({"stage": "get_drawings", "error_type": type(exc).__name__, "detail": str(exc)[:500]})
        return regions, errors

    def crop(self, pno: int, region: list[float], zoom: float, out_path: Path) -> bool:
        try:
            clip = self._fitz.Rect(*region)
            pix = self._doc[pno - 1].get_pixmap(matrix=self._fitz.Matrix(zoom, zoom), clip=clip, alpha=False)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = out_path.with_name(f".{out_path.stem}.tmp{out_path.suffix}")
            pix.save(str(tmp))
            os.replace(tmp, out_path)
            return True
        except Exception:
            return False

    def close(self) -> None:
        try:
            self._doc.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Poppler backend (pdftotext -bbox-layout + pdftoppm previews).


def _xhtml_pages(xml_path: Path) -> list[dict]:
    """Parse poppler -bbox-layout XHTML into per-page line records.

    Uses iterparse so multi-megabyte files stay bounded.  Words are grouped
    by their <line> parent; when a line wrapper is absent, words are clustered
    by vertical overlap within their block.
    """
    pages: list[dict] = []
    current_page: dict | None = None
    current_line_words: list[dict] = []
    page_no = 0

    def flush_line() -> None:
        nonlocal current_line_words
        if current_page is not None and current_line_words:
            current_page["word_lines"].append(current_line_words)
        current_line_words = []

    for event, elem in ET.iterparse(str(xml_path), events=("start", "end")):
        tag = elem.tag.rsplit("}", 1)[-1].lower()
        if event == "start" and tag == "page":
            page_no += 1
            current_page = {
                "number": page_no,
                "width": float(elem.get("width", 0) or 0),
                "height": float(elem.get("height", 0) or 0),
                "word_lines": [],
            }
        elif event == "end" and tag == "word" and current_page is not None:
            text = clean_extraction("".join(elem.itertext()))
            if text.strip():
                attrs = {k.lower(): v for k, v in elem.attrib.items()}
                try:
                    current_line_words.append({
                        "bbox": [float(attrs.get("xmin", 0)), float(attrs.get("ymin", 0)),
                                 float(attrs.get("xmax", 0)), float(attrs.get("ymax", 0))],
                        "text": text,
                    })
                except (TypeError, ValueError):
                    pass
            elem.clear()
        elif event == "end" and tag == "line":
            flush_line()
            elem.clear()
        elif event == "end" and tag in {"block", "flow"}:
            flush_line()
            elem.clear()
        elif event == "end" and tag == "page" and current_page is not None:
            flush_line()
            pages.append(current_page)
            current_page = None
            elem.clear()
    if current_page is not None:
        flush_line()
        pages.append(current_page)
    return pages


def _markup_words(words: list[dict]) -> str:
    """Conservative sup/sub markup from word geometry within a line."""
    if not words:
        return ""
    line_h = max(w["bbox"][3] - w["bbox"][1] for w in words)
    base = [w for w in words if (w["bbox"][3] - w["bbox"][1]) >= 0.72 * line_h]
    if line_h <= 0 or not base or len(words) < 2:
        return " ".join(w["text"] for w in words)
    base_bottom = min(w["bbox"][3] for w in base)
    base_top = max(w["bbox"][1] for w in base)
    parts: list[str] = []
    for word in words:
        x0, y0, x1, y1 = word["bbox"]
        h = y1 - y0
        text = word["text"]
        if 0 < h < 0.72 * line_h:
            if y1 <= base_bottom - 0.05 * line_h:
                text = f"<sup>{text}</sup>"
            elif y0 >= base_top + 0.35 * line_h:
                text = f"<sub>{text}</sub>"
        parts.append(text)
    return " ".join(parts)


class PopplerBackend:
    name = "poppler_bbox"
    font_features = False
    supports_graphics = False

    def __init__(self, pdf_path: str, work_dir: Path, timeout: float = POPPLER_TEXT_TIMEOUT) -> None:
        exe = shutil.which("pdftotext")
        if not exe:
            raise BackendOpenError("pdftotext_unavailable", "pdftotext not found on PATH")
        self._exe = exe
        self._pdf = pdf_path
        bbox_dir = work_dir / ".poppler"
        bbox_dir.mkdir(parents=True, exist_ok=True)
        self._bbox_path = bbox_dir / "bbox.html"
        try:
            proc = _run([exe, "-bbox-layout", pdf_path, str(self._bbox_path)], timeout)
        except subprocess.TimeoutExpired:
            raise BackendOpenError("pdftotext_timeout", f"bbox extraction exceeded {timeout}s")
        except Exception as exc:
            raise BackendOpenError("pdftotext_failed", f"{type(exc).__name__}: {str(exc)[:300]}")
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "")[-300:]
            reason = "encrypted" if "password" in detail.lower() else "pdftotext_failed"
            raise BackendOpenError(reason, detail)
        try:
            self._pages = _xhtml_pages(self._bbox_path)
        except Exception as exc:
            raise BackendOpenError("poppler_bbox_parse_failed", f"{type(exc).__name__}: {str(exc)[:300]}")
        self.encrypted = False
        # Whole-document plain text, split per page by form feed.
        self._raw_pages: list[str] = []
        try:
            plain = _run([exe, "-enc", "UTF-8", pdf_path, "-"], timeout)
            if plain.returncode == 0:
                self._raw_pages = (plain.stdout or "").split("\f")
        except Exception:
            self._raw_pages = []

    def page_count(self) -> int:
        return len(self._pages)

    def page_size(self, pno: int) -> tuple[float, float]:
        page = self._pages[pno - 1]
        return float(page["width"]), float(page["height"])

    def extract_lines(self, pno: int) -> list[dict]:
        lines: list[dict] = []
        for words in self._pages[pno - 1]["word_lines"]:
            if not words:
                continue
            x0 = min(w["bbox"][0] for w in words)
            y0 = min(w["bbox"][1] for w in words)
            x1 = max(w["bbox"][2] for w in words)
            y1 = max(w["bbox"][3] for w in words)
            raw = clean_extraction(" ".join(w["text"] for w in words))
            if not raw.strip():
                continue
            size = max(1.0, (y1 - y0) * 0.78)
            lines.append(_line_record(
                pno, [x0, y0, x1, y1], raw, _markup_words(words), size,
                "poppler-unknown", 0, "line",
                {"font_features": "unavailable", "backend": self.name}))
        return lines

    def raw_text(self, pno: int) -> str:
        if 1 <= pno <= len(self._raw_pages):
            return self._raw_pages[pno - 1] or ""
        return "".join(l["text"] for l in self.extract_lines(pno))

    def render_preview(self, pno: int, out_path: Path) -> bool:
        exe = shutil.which("pdftoppm")
        if not exe:
            return False
        prefix_dir = out_path.parent
        prefix_dir.mkdir(parents=True, exist_ok=True)
        prefix = prefix_dir / f".ppm-{pno:03d}"
        try:
            proc = _run([exe, "-png", "-r", str(POPPLER_PREVIEW_DPI), "-f", str(pno),
                         "-l", str(pno), "-singlefile", self._pdf, str(prefix)], 60.0)
            produced = prefix.with_suffix(".png")
            if proc.returncode == 0 and produced.is_file():
                os.replace(produced, out_path)
                return True
        except Exception:
            pass
        return False

    def graphic_regions(self, pno: int) -> tuple[list[dict], list[dict]]:
        return [], [{"stage": "graphics", "error_type": "backend_unsupported",
                     "detail": "poppler backend provides no image/vector bounds; captions only"}]

    def crop(self, pno: int, region: list[float], zoom: float, out_path: Path) -> bool:
        return False

    def close(self) -> None:
        try:
            if self._bbox_path.is_file():
                self._bbox_path.unlink()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# pypdf backend (page-precision text only; last resort before OCR/none).


class PypdfBackend:
    name = "pypdf_text"
    font_features = False
    supports_graphics = False

    def __init__(self, pdf_path: str, work_dir: Path) -> None:
        if _pypdf is None:
            raise BackendOpenError("pypdf_unavailable", "import pypdf failed")
        self._pdf = pdf_path
        try:
            self._reader = _pypdf.PdfReader(pdf_path)
        except Exception as exc:
            detail = f"{type(exc).__name__}: {str(exc)[:300]}"
            reason = "encrypted" if "password" in detail.lower() or "encrypt" in detail.lower() else "cannot_open_pdf"
            raise BackendOpenError(reason, detail)
        self.encrypted = bool(getattr(self._reader, "is_encrypted", False))
        if not self.encrypted:
            try:
                _ = len(self._reader.pages)
            except Exception as exc:
                raise BackendOpenError("cannot_open_pdf", f"{type(exc).__name__}: {str(exc)[:300]}")
        self._text_cache: dict[int, str] = {}

    def page_count(self) -> int:
        try:
            return len(self._reader.pages)
        except Exception:
            return 0

    def page_size(self, pno: int) -> tuple[float, float]:
        try:
            box = self._reader.pages[pno - 1].mediabox
            return float(box.width), float(box.height)
        except Exception:
            return 612.0, 792.0

    def _page_text(self, pno: int) -> str:
        if pno not in self._text_cache:
            try:
                self._text_cache[pno] = self._reader.pages[pno - 1].extract_text() or ""
            except Exception:
                self._text_cache[pno] = ""
        return self._text_cache[pno]

    def extract_lines(self, pno: int) -> list[dict]:
        w, h = self.page_size(pno)
        lines: list[dict] = []
        y = 0.0
        step = max(12.0, h / 60.0)
        for raw_line in (self._page_text(pno) or "").splitlines():
            text = clean_extraction(raw_line).strip()
            if not text:
                continue
            y0, y1 = y, min(h, y + step)
            lines.append(_line_record(
                pno, [0.0, y0, w, y1], text, text, 10.0, "pypdf-unknown", 0, "page",
                {"bbox_synthetic": True, "font_features": "unavailable", "backend": self.name}))
            y = y1
            if y >= h:
                y = 0.0
        return lines

    def raw_text(self, pno: int) -> str:
        return self._page_text(pno)

    def render_preview(self, pno: int, out_path: Path) -> bool:
        exe = shutil.which("pdftoppm")
        if not exe:
            return False
        prefix_dir = out_path.parent
        prefix_dir.mkdir(parents=True, exist_ok=True)
        prefix = prefix_dir / f".ppm-{pno:03d}"
        try:
            proc = _run([exe, "-png", "-r", str(POPPLER_PREVIEW_DPI), "-f", str(pno),
                         "-l", str(pno), "-singlefile", self._pdf, str(prefix)], 60.0)
            produced = prefix.with_suffix(".png")
            if proc.returncode == 0 and produced.is_file():
                os.replace(produced, out_path)
                return True
        except Exception:
            pass
        return False

    def graphic_regions(self, pno: int) -> tuple[list[dict], list[dict]]:
        return [], [{"stage": "graphics", "error_type": "backend_unsupported",
                     "detail": "pypdf backend provides no image/vector bounds; captions only"}]

    def crop(self, pno: int, region: list[float], zoom: float, out_path: Path) -> bool:
        return False

    def close(self) -> None:
        try:
            stream = getattr(self._reader, "stream", None)
            if stream is not None:
                stream.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Ordered selection with full attempt records.


BACKEND_ORDER = (FitzBackend, PopplerBackend, PypdfBackend)


def open_backend(pdf_path: str, work_dir: Path) -> tuple[Any | None, list[dict]]:
    attempts: list[dict] = []
    for backend_cls in BACKEND_ORDER:
        try:
            backend = backend_cls(pdf_path, work_dir)
        except BackendOpenError as exc:
            attempts.append({"backend": backend_cls.name, "status": "unavailable",
                             "reason": exc.reason, "detail": exc.detail[:300]})
            continue
        except Exception as exc:
            attempts.append({"backend": backend_cls.name, "status": "error",
                             "error_type": type(exc).__name__, "detail": str(exc)[:300]})
            continue
        attempts.append({"backend": backend_cls.name, "status": "selected"})
        return backend, attempts
    return None, attempts
