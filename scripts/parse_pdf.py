"""Conservative, layout-aware PDF parsing with page-level evidence IDs.

The line text in ``blocks.jsonl`` and ``document.md`` is authoritative.  Paragraph,
section, table, equation and figure structures are explicitly heuristic views.
The module is deterministic and offline.  Native text/layout comes from the
first available backend in backends.py (PyMuPDF -> poppler -> pypdf);
pdfplumber (tables), pypdf (cross-check) and an external OCR command are
optional enrichments.  No backend means an honest failure report, never a crash.
"""
from __future__ import annotations

import argparse
import itertools
import json
import math
import os
import re
import shlex
import subprocess
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import change, clean_extraction, ensure_dir, sha256_file  # noqa: E402
from backends import open_backend  # noqa: E402

try:
    import pdfplumber  # type: ignore
except Exception:
    pdfplumber = None
try:
    import pypdf  # type: ignore
except Exception:
    pypdf = None

CAPTION_RE = re.compile(
    r"^\s*(figure|fig\.?|table|图|表)\s*(\d+|[ivxlcdm]+)"
    r"(?=[\s.,:;、，（）()\[\]\-]|[^\x00-\x7f]|$)",
    re.I,
)
MATH_CHARS = set("∑∏∫√∂∇≤≥≠≈±×÷∈∉⊂⊃→←↔αβγδεθλμπσφωΓΔΛΠΣΩ\\^_{}")
STRONG_MATH_CHARS = set("∑∏∫√∂∇")
HEADING_RE = re.compile(
    r"^\s*(?:\d+(?:\.\d+)*[.)]?\s+|"
    r"(?:abstract|introduction|background|methods?|methodology|results?|"
    r"discussion|conclusions?|references|bibliography|acknowledg(?:e)?ments?|"
    r"appendix|摘要|引言|背景|方法|结果|讨论|结论|参考文献|致谢|附录)(?=\s|$|[:：]))",
    re.I,
)
REFERENCE_START_RE = re.compile(r"^\s*(?:references|bibliography|参考文献)\s*$", re.I)
REFERENCE_ITEM_RE = re.compile(r"^\s*(?:\[\d+\]|\d{1,3}[.)])\s+")
FRONT_MATTER_RE = re.compile(
    r"(@|\b(?:university|institute|department|laboratory|college|school|"
    r"academy|hospital|correspond(?:ing|ence)|email|e-mail|orc?id)\b|"
    r"大学|研究院|研究所|学院|实验室|医院|通讯作者|电子邮箱)",
    re.I,
)


# ---------------------------------------------------------------------------
# Atomic output helpers (kept local so this parser does not alter common.py).


def atomic_write_text(path: str | Path, text: str) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, p)
    finally:
        if tmp.exists():
            tmp.unlink()
    return p


def atomic_json(path: str | Path, obj: Any) -> Path:
    return atomic_write_text(path, json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


def atomic_jsonl(path: str | Path, rows: Iterable[dict]) -> Path:
    return atomic_write_text(path, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))


def save_pixmap_atomic(pix: Any, path: Path) -> None:
    tmp = path.with_name(f".{path.stem}.tmp{path.suffix}")
    try:
        pix.save(str(tmp))
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def locator_for(page: int, bbox: list[float], suffix: str = "") -> str:
    return f"page {page}, bbox {bbox}" + (f" {suffix}" if suffix else "")


def nonspace_len(text: str) -> int:
    return len(re.sub(r"\s+", "", text or ""))


def valid_bbox(bbox: Any) -> bool:
    return (
        isinstance(bbox, (list, tuple)) and len(bbox) == 4
        and all(isinstance(v, (int, float)) and math.isfinite(float(v)) for v in bbox)
        and float(bbox[2]) > float(bbox[0]) and float(bbox[3]) > float(bbox[1])
    )


def union_bbox(items: Iterable[dict]) -> list[float] | None:
    boxes = [x["bbox"] for x in items if valid_bbox(x.get("bbox"))]
    if not boxes:
        return None
    return [round(float(v), 2) for v in (
        min(b[0] for b in boxes), min(b[1] for b in boxes),
        max(b[2] for b in boxes), max(b[3] for b in boxes),
    )]


# ---------------------------------------------------------------------------
# Text-occupancy column detection and band-wise reading order.


def _text_occupancy_gaps(lines: list[dict], page_w: float) -> list[dict]:
    """Find low-occupancy x runs, tolerating rare cross-column headings.

    Unlike a union of every bbox, the histogram does not let one full-width or
    cross-gutter heading erase an otherwise well-supported column gap.
    """
    resolution = max(0.5, page_w / 1200.0)
    bin_count = max(1, math.ceil(page_w / resolution))
    counts = [0] * bin_count
    for line in lines:
        x0 = max(0.0, min(page_w, float(line["bbox"][0])))
        x1 = max(0.0, min(page_w, float(line["bbox"][2])))
        start = max(0, min(bin_count - 1, int(x0 / resolution)))
        stop = max(start + 1, min(bin_count, math.ceil(x1 / resolution)))
        for idx in range(start, stop):
            counts[idx] += 1
    occupied_bins = [i for i, count in enumerate(counts) if count]
    if not occupied_bins:
        return []
    allowed_crossings = max(1, int(0.06 * len(lines)))
    min_gap = max(9.0, 0.012 * page_w)
    gaps: list[dict] = []
    start: int | None = None
    for idx in range(min(occupied_bins), max(occupied_bins) + 2):
        low = idx <= max(occupied_bins) and counts[idx] <= allowed_crossings
        if low and start is None:
            start = idx
        if not low and start is not None:
            x0, x1 = start * resolution, min(page_w, idx * resolution)
            center = (x0 + x1) / 2.0
            if x1 - x0 >= min_gap and 0.09 * page_w <= center <= 0.91 * page_w:
                gaps.append({"x0": x0, "x1": x1, "center": center, "width": x1 - x0})
            start = None
    return gaps


def _column_candidate(
    eligible: list[dict], selected_gaps: list[dict], page_w: float, page_h: float,
) -> dict | None:
    gutters = [g["center"] for g in selected_gaps]
    ncols = len(gutters) + 1
    bounds = [0.0] + gutters + [page_w]
    min_col_width = (0.16 if ncols == 2 else 0.115) * page_w
    if any(bounds[i + 1] - bounds[i] < min_col_width for i in range(ncols)):
        return None
    columns: list[list[dict]] = [[] for _ in range(ncols)]
    crossing = 0
    for line in eligible:
        x0, _, x1, _ = line["bbox"]
        if any(x0 < g - 2.0 and x1 > g + 2.0 for g in gutters):
            crossing += 1
            continue
        center = (x0 + x1) / 2.0
        idx = sum(center >= g for g in gutters)
        columns[idx].append(line)
    minimum = 3 if ncols == 2 else 2
    counts = [len(c) for c in columns]
    if min(counts) < minimum or crossing > max(1, int(0.06 * len(eligible))):
        return None

    # Real columns coexist vertically.  This rejects left-edge clusters caused by
    # sequential indented sections rather than competing simultaneous columns.
    band_count = 12
    activity: list[set[int]] = [set() for _ in range(ncols)]
    for idx, col in enumerate(columns):
        for line in col:
            cy = (float(line["bbox"][1]) + float(line["bbox"][3])) / 2.0
            activity[idx].add(min(band_count - 1, max(0, int(cy / page_h * band_count))))
    shared = [len(activity[i] & activity[i + 1]) for i in range(ncols - 1)]
    if min(shared, default=0) < 2:
        return None
    gap_widths = [g["width"] for g in selected_gaps]
    support_score = min(1.0, min(counts) / 8.0)
    coexist_score = min(1.0, min(shared) / 4.0)
    gap_score = min(1.0, min(gap_widths) / max(1.0, 0.035 * page_w))
    # Prefer a supported three-column interpretation over its supported two-
    # column subset, but never use column count to rescue weak evidence.
    score = 0.28 * ncols + 0.30 * support_score + 0.24 * coexist_score + 0.18 * gap_score
    high = (min(counts) >= 5 and min(shared) >= 3 and crossing == 0
            and min(gap_widths) >= max(12.0, 0.018 * page_w))
    return {
        "columns": ncols,
        "gutters": [round(g, 2) for g in gutters],
        "gap_intervals": [[round(g["x0"], 2), round(g["x1"], 2)] for g in selected_gaps],
        "confidence": "high" if high else "medium",
        "reason": "text_occupancy_gaps",
        "support": counts,
        "shared_vertical_bands": shared,
        "crossing_lines": crossing,
        "score": round(score, 5),
    }


def _competing_starts(a: dict, b: dict) -> bool:
    if a["columns"] != b["columns"]:
        return False
    return any(abs(x - y) > 5.0 for x, y in zip(a["gutters"], b["gutters"]))


def page_layout(lines: list[dict], page_w: float, page_h: float) -> dict:
    """Infer 1–3 columns from actual occupied x intervals and vertical support.

    Full-width lines do not erase gutters.  A low-evidence page is simply a
    single-column fallback; ``competing_column_starts`` is reserved for multiple
    materially different, similarly supported partitions of the same page.
    """
    if page_w <= 0 or page_h <= 0:
        return {"columns": 1, "gutters": [], "confidence": "low", "reason": "invalid_page_geometry"}
    eligible = [
        l for l in lines
        if valid_bbox(l.get("bbox")) and len((l.get("text") or "").strip()) > 3
        and 0 < float(l["bbox"][2]) - float(l["bbox"][0]) < 0.72 * page_w
        and 0 < float(l["bbox"][3]) - float(l["bbox"][1]) < 0.20 * page_h
    ]
    if len(eligible) < 6:
        return {"columns": 1, "gutters": [], "confidence": "low",
                "reason": "too_few_text_lines", "eligible_lines": len(eligible)}
    gaps = _text_occupancy_gaps(eligible, page_w)
    candidates: list[dict] = []
    for ncols in (2, 3):
        for selected in itertools.combinations(gaps, ncols - 1):
            candidate = _column_candidate(eligible, list(selected), page_w, page_h)
            if candidate is not None:
                candidates.append(candidate)
    if not candidates:
        return {"columns": 1, "gutters": [], "confidence": "low",
                "reason": "no_confident_text_occupancy_gap", "eligible_lines": len(eligible),
                "observed_gaps": len(gaps)}
    candidates.sort(key=lambda c: (-c["columns"], -c["score"], c["gutters"]))
    best = candidates[0]
    peers = [c for c in candidates if c["columns"] == best["columns"]]
    best_score = peers[0]["score"]
    close = [c for c in peers if best_score - c["score"] <= 0.055]
    competing = [c for c in close[1:] if _competing_starts(close[0], c)]
    if competing:
        alternatives = [
            {"columns": c["columns"], "gutters": c["gutters"], "score": c["score"]}
            for c in close[:4]
        ]
        return {"columns": 1, "gutters": [], "confidence": "low",
                "reason": "competing_column_starts", "eligible_lines": len(eligible),
                "alternatives": alternatives}
    best.pop("score", None)
    best["eligible_lines"] = len(eligible)
    return best


def is_full_width(line: dict, page_w: float, layout: dict) -> bool:
    x0, _, x1, _ = line["bbox"]
    if x1 - x0 > 0.62 * page_w:
        return True
    # A tiny bbox overshoot into a gutter is not a full-width block.
    return any(x0 < g - 4.0 and x1 > g + 4.0 for g in layout.get("gutters", []))


def column_of(line: dict, layout: dict) -> int:
    gutters = layout.get("gutters", [])
    center = (line["bbox"][0] + line["bbox"][2]) / 2.0
    return sum(1 for g in gutters if center >= g)


def order_page(lines: list[dict], page_w: float, layout: dict) -> list[dict]:
    """Order full-width-separated bands, then columns left-to-right in each band."""
    geometric = lambda l: (round(float(l["bbox"][1]), 1), round(float(l["bbox"][0]), 1))
    if layout.get("columns", 1) == 1:
        return sorted(lines, key=geometric)
    ordered: list[dict] = []
    band: list[dict] = []

    def flush() -> None:
        if band:
            ordered.extend(sorted(band, key=lambda l: (
                column_of(l, layout), round(float(l["bbox"][1]), 1), round(float(l["bbox"][0]), 1),
            )))
            band.clear()

    for line in sorted(lines, key=geometric):
        if is_full_width(line, page_w, layout):
            flush()
            ordered.append(line)
        else:
            band.append(line)
    flush()
    return ordered


# ---------------------------------------------------------------------------
# Native extraction and conservative structure views.


def classify_running(pages: list[dict]) -> None:
    n = max(1, len(pages))
    threshold = max(2, math.ceil(n * 0.30))
    counts: Counter[str] = Counter()
    for page in pages:
        for line in page["lines"]:
            if line.get("ocr"):
                continue
            y0, y1 = line["bbox"][1], line["bbox"][3]
            if y1 < 0.10 * page["height"] or y0 > 0.90 * page["height"]:
                counts[re.sub(r"\d+", "#", line["text"].strip().lower())] += 1
    for page in pages:
        for line in page["lines"]:
            if line.get("ocr"):
                continue
            y0, y1 = line["bbox"][1], line["bbox"][3]
            if y1 < 0.10 * page["height"] or y0 > 0.90 * page["height"]:
                key = re.sub(r"\d+", "#", line["text"].strip().lower())
                pure_number = bool(re.fullmatch(r"[\s#\-–—\.]*", key))
                if pure_number or counts[key] >= threshold:
                    line["role"] = "running"
                    line["structure_role"] = "running"


def looks_like_equation(text: str) -> bool:
    """Recognise text-level display equations, including simple ``F = ma``."""
    t = text.strip()
    if not t or len(t) > 220 or "\n" in t:
        return False
    words = re.findall(r"[A-Za-z]+", t)
    if len(words) > 14:
        return False
    if any(ch in STRONG_MATH_CHARS for ch in t):
        return True
    math_hits = sum(ch in MATH_CHARS for ch in t)
    if "=" in t and math_hits >= 2:
        return True
    if math_hits >= 3:
        return True
    if t.count("=") != 1 or len(words) > 8:
        return False
    left, right = (part.strip() for part in t.split("=", 1))
    expression = r"[A-Za-zΑ-Ωα-ω0-9_^{}()+\-*/.,\s]+"
    if not re.fullmatch(expression, left) or not re.fullmatch(expression, right):
        return False
    if not re.search(r"[A-Za-zΑ-Ωα-ω]", left) or not re.search(r"[A-Za-zΑ-Ωα-ω0-9]", right):
        return False
    allowed_functions = {"sin", "cos", "tan", "log", "ln", "exp", "min", "max"}
    if any(len(word) > 4 and word.lower() not in allowed_functions for word in words):
        return False
    # Reject sentence-like sides while accepting variables, products and numbers.
    return bool(left and right and not re.search(r"[.!?;:]$", left))


def _line_height(line: dict) -> float:
    return max(1.0, float(line["bbox"][3]) - float(line["bbox"][1]))


def classify_structure(pages: list[dict]) -> None:
    """Label only obvious roles; body line text and coordinates remain unchanged."""
    body_sizes = [
        float(l.get("size", 10)) for p in pages for l in p["lines"]
        if l.get("role") == "body" and not l.get("ocr") and len(l.get("text", "")) > 20
    ]
    median_size = sorted(body_sizes)[len(body_sizes) // 2] if body_sizes else 10.0
    in_references = False
    for page in pages:
        for line in page["lines"]:
            if line.get("role") != "body":
                continue
            text = line.get("text", "").strip()
            size = float(line.get("size", median_size))
            flags = int(line.get("flags", 0))
            role = "body"
            if CAPTION_RE.match(text):
                role = "caption"
            elif REFERENCE_START_RE.match(text):
                role = "heading"
                in_references = True
            elif in_references and REFERENCE_ITEM_RE.match(text):
                role = "reference"
            elif (line["bbox"][1] > 0.82 * page["height"] and size <= 0.88 * median_size
                  and re.match(r"^\s*(?:\d+|[*†‡])\s+", text)):
                role = "footnote"
            elif (page["number"] == 1 and line["bbox"][1] < 0.32 * page["height"]
                  and size >= 1.20 * median_size and len(text) <= 300
                  and not HEADING_RE.match(text)):
                role = "title"
            elif HEADING_RE.match(text) and len(text) <= 140 and (
                size >= 1.05 * median_size or bool(flags & 16)
                or re.match(r"^\s*\d+(?:\.\d+)*[.)]?\s+", text)
                or REFERENCE_START_RE.match(text)
            ):
                role = "heading"
            elif (page["number"] == 1 and line["bbox"][1] < 0.48 * page["height"]
                  and len(text) <= 240 and FRONT_MATTER_RE.search(text)):
                role = "front_matter_candidate"
            line["structure_role"] = role
            line["structure_confidence"] = "medium" if role != "body" else "not_applicable"


def _paragraph_record(lines: list[dict], seq: int, kind: str) -> dict:
    first, last = lines[0], lines[-1]
    same_page = all(l["page"] == first["page"] for l in lines)
    evidence = [{"evidence_id": l["evidence_id"], "page": l["page"], "bbox": l["bbox"]} for l in lines]
    return {
        "paragraph_id": f"p{first['page']:03d}-para{seq:04d}",
        "kind": kind, "page": first["page"], "page_start": first["page"],
        "page_end": last["page"], "bbox": union_bbox(lines) if same_page else None,
        "evidence_ids": [l["evidence_id"] for l in lines], "lines": evidence,
        "line_texts": [l["text"] for l in lines],
        "text": " ".join(l["text"].strip() for l in lines),
        "text_policy": "display text joins lines with one space; line_texts and blocks.jsonl are authoritative",
    }


def build_paragraphs(pages: list[dict]) -> list[dict]:
    """Group adjacent body lines without changing their authoritative text."""
    paragraphs: list[dict] = []
    per_page: defaultdict[int, int] = defaultdict(int)
    for page in pages:
        run: list[dict] = []
        run_column: int | None = None

        def emit() -> None:
            nonlocal run, run_column
            if run:
                per_page[page["number"]] += 1
                kind = run[0].get("structure_role", "body")
                paragraphs.append(_paragraph_record(run, per_page[page["number"]], kind))
                run = []
                run_column = None

        for line in page["lines"]:
            if line.get("role") != "body":
                continue
            role = line.get("structure_role", "body")
            col = int(line.get("column", 0))
            if role != "body" or line.get("ocr"):
                emit()
                run = [line]
                run_column = col
                emit()
                continue
            if not run:
                run = [line]
                run_column = col
                continue
            prev = run[-1]
            gap = float(line["bbox"][1]) - float(prev["bbox"][3])
            typical = max(_line_height(prev), _line_height(line))
            x_shift = float(line["bbox"][0]) - float(run[0]["bbox"][0])
            new_indented_sentence = (
                x_shift > max(8.0, 0.6 * float(prev.get("size", 10)))
                and bool(re.search(r"[.!?。！？:：]$", prev.get("text", "").strip()))
            )
            if col != run_column or gap > max(8.0, 1.25 * typical) or gap < -0.6 * typical or new_indented_sentence:
                emit()
                run = [line]
                run_column = col
            else:
                run.append(line)
        emit()
    return paragraphs


def _heading_level(text: str) -> int:
    match = re.match(r"^\s*(\d+(?:\.\d+)*)", text)
    return min(6, match.group(1).count(".") + 1) if match else 1


def build_sections(pages: list[dict]) -> dict:
    sections: list[dict] = []
    current: dict | None = None
    front_matter: list[dict] = []

    def finish() -> None:
        nonlocal current
        if current is not None and current["lines"]:
            current["evidence_ids"] = [l["evidence_id"] for l in current["lines"]]
            current["page_end"] = current["lines"][-1]["page"]
            current["bbox"] = union_bbox(current["lines"]) if current["page_start"] == current["page_end"] else None
            sections.append(current)
        current = None

    for page in pages:
        for line in page["lines"]:
            if line.get("role") != "body":
                continue
            evidence = {"evidence_id": line["evidence_id"], "page": line["page"], "bbox": line["bbox"]}
            if line.get("structure_role") == "front_matter_candidate":
                front_matter.append({
                    **evidence, "text": line["text"], "kind": "front_matter_candidate",
                    "confidence": "medium", "verified": False,
                    "note": "heuristic author/affiliation/contact candidate; not semantically verified",
                })
            if line.get("structure_role") == "heading":
                finish()
                current = {
                    "section_id": f"section-{len(sections) + 1:03d}",
                    "title": line["text"], "title_evidence_ids": [line["evidence_id"]],
                    "level": _heading_level(line["text"]), "page_start": line["page"],
                    "page_end": line["page"], "lines": [evidence],
                    "confidence": "medium", "verified": False,
                }
            else:
                if current is None:
                    current = {
                        "section_id": f"section-{len(sections) + 1:03d}", "title": None,
                        "title_evidence_ids": [], "level": 1, "page_start": line["page"],
                        "page_end": line["page"], "lines": [], "kind": "implicit_preamble",
                        "confidence": "low", "verified": False,
                    }
                current["lines"].append(evidence)
    finish()
    return {
        "method": "conservative heading heuristics; not semantic ground truth",
        "sections": sections, "front_matter_candidates": front_matter,
    }


# ---------------------------------------------------------------------------
# Tables.


def overlap_ratio(a: list[float], b: list[float]) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    aa = max(1.0, (a[2] - a[0]) * (a[3] - a[1]))
    bb = max(1.0, (b[2] - b[0]) * (b[3] - b[1]))
    return inter / max(aa, bb)


def containment_ratio(a: list[float], b: list[float]) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    smaller = max(1.0, min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1])))
    return ix * iy / smaller


def _table_text_key(table: dict) -> str:
    return re.sub(r"\s+", "", "\n".join("\t".join(row) for row in table.get("rows", [])))


def dedup_tables(found: list[dict]) -> list[dict]:
    kept: list[dict] = []
    # Prefer the richer extraction when one detector box contains another.
    ordered = sorted(found, key=lambda t: (-len(t.get("cells", [])), -(
        (t["bbox"][2] - t["bbox"][0]) * (t["bbox"][3] - t["bbox"][1])
    )))
    for table in ordered:
        duplicate = False
        for other in kept:
            contained = containment_ratio(table["bbox"], other["bbox"]) >= 0.90
            similar = overlap_ratio(table["bbox"], other["bbox"]) >= 0.80
            key, other_key = _table_text_key(table), _table_text_key(other)
            same_text = key == other_key or (key and other_key and (key in other_key or other_key in key))
            if (contained and same_text) or (similar and same_text):
                duplicate = True
                break
        if not duplicate:
            kept.append(table)
    return sorted(kept, key=lambda t: (t["page"], t["bbox"][1], t["bbox"][0]))


def extract_tables(pdf_path: str) -> tuple[list[dict], str, list[dict]]:
    """Use pdfplumber table and per-cell boxes; retain all backend failures."""
    errors: list[dict] = []
    if pdfplumber is None:
        return [], "unavailable", errors
    tables: list[dict] = []
    try:
        with pdfplumber.open(pdf_path) as doc:
            for pno, page in enumerate(doc.pages, 1):
                try:
                    detected = page.find_tables() or []
                except Exception as exc:
                    errors.append({"page": pno, "stage": "find_tables", "error_type": type(exc).__name__,
                                   "detail": str(exc)[:500]})
                    continue
                found: list[dict] = []
                for table_index, table in enumerate(detected, 1):
                    try:
                        rows = table.extract() or []
                        if len(rows) < 2 or max((len(r) for r in rows), default=0) < 2:
                            continue
                        bbox = [round(float(v), 2) for v in (table.bbox or (0, 0, 0, 0))]
                        row_cells = [list(getattr(row, "cells", []) or []) for row in getattr(table, "rows", [])]
                        cells = []
                        for ri, row in enumerate(rows):
                            for ci, value in enumerate(row):
                                cell_bbox = None
                                if ri < len(row_cells) and ci < len(row_cells[ri]) and valid_bbox(row_cells[ri][ci]):
                                    cell_bbox = [round(float(v), 2) for v in row_cells[ri][ci]]
                                cells.append({
                                    "row": ri, "col": ci, "text": (value or "").strip(),
                                    "bbox": cell_bbox,
                                    "coordinate_precision": "cell" if cell_bbox else "unavailable",
                                })
                        found.append({
                            "page": pno, "bbox": bbox, "row_count": len(rows),
                            "column_count": max((len(r) for r in rows), default=0),
                            "rows": [[(c or "").strip() for c in r] for r in rows],
                            "cells": cells, "method": "pdfplumber", "verified": False,
                            "structure_status": "backend_candidate",
                            "merged_cells": "not_evaluated", "cross_page_continuation": "not_evaluated",
                        })
                    except Exception as exc:
                        errors.append({"page": pno, "table": table_index, "stage": "extract_table",
                                       "error_type": type(exc).__name__, "detail": str(exc)[:500]})
                tables.extend(dedup_tables(found))
        return tables, "pdfplumber", errors
    except Exception as exc:
        errors.append({"stage": "open_or_iterate", "error_type": type(exc).__name__, "detail": str(exc)[:500]})
        return [], "failed", errors


def _aligned_rows(run: list[list[dict]], tolerance: float) -> bool:
    if len(run) < 2 or len({len(row) for row in run}) != 1:
        return False
    for ci in range(len(run[0])):
        xs = [row[ci]["bbox"][0] for row in run]
        if max(xs) - min(xs) > tolerance:
            return False
    return True


def geometric_table_candidates(pages: list[dict]) -> list[dict]:
    """Unverified tables inside one column, with x-aligned cells across rows."""
    out: list[dict] = []

    def emit(run: list[list[dict]], pno: int, col: int, col_width: float) -> None:
        if not _aligned_rows(run, max(6.0, 0.018 * col_width)):
            return
        # Long sentence-like cells are prose, not enough geometric evidence.
        flat = [l for row in run for l in row]
        if sum(len(l["text"]) > 100 for l in flat) > len(flat) / 2:
            return
        cells = [{"row": ri, "col": ci, "text": l["text"], "bbox": l["bbox"],
                  "coordinate_precision": "line", "source_line_evidence_id": l.get("evidence_id")}
                 for ri, row in enumerate(run) for ci, l in enumerate(row)]
        pseudo = [{"bbox": l["bbox"]} for l in flat]
        out.append({
            "page": pno, "bbox": union_bbox(pseudo), "column": col,
            "row_count": len(run), "column_count": len(run[0]),
            "rows": [[l["text"] for l in row] for row in run], "cells": cells,
            "method": "geometric-candidate", "structure_status": "candidate_unverified",
            "verified": False, "x_aligned_rows": len(run),
            "uncertainty": "geometric candidate only; rules, merged cells and semantic table status not verified",
            "merged_cells": "not_evaluated", "cross_page_continuation": "not_evaluated",
        })

    for page in pages:
        layout = page.get("layout", {"columns": 1, "gutters": []})
        ncols = int(layout.get("columns", 1))
        for col in range(ncols):
            gutters = layout.get("gutters", [])
            left = gutters[col - 1] if col else 0.0
            right = gutters[col] if col < len(gutters) else page["width"]
            body = [
                l for l in page["lines"]
                if l.get("role") == "body" and l.get("structure_role", "body") == "body"
                and not l.get("ocr") and not looks_like_equation(l["text"])
                and (ncols == 1 or (not is_full_width(l, page["width"], layout) and column_of(l, layout) == col))
            ]
            rows: list[list[dict]] = []
            for line in sorted(body, key=lambda l: (l["bbox"][1], l["bbox"][0])):
                tolerance = max(3.0, 0.32 * _line_height(line))
                if rows and abs(line["bbox"][1] - rows[-1][0]["bbox"][1]) <= tolerance:
                    rows[-1].append(line)
                else:
                    rows.append([line])
            run: list[list[dict]] = []
            for row in rows + [[]]:
                row = sorted(row, key=lambda l: l["bbox"][0])
                separated = all(row[i + 1]["bbox"][0] - row[i]["bbox"][2] >= 4.0 for i in range(len(row) - 1))
                if len(row) >= 2 and separated:
                    if run and (len(row) != len(run[0]) or not _aligned_rows(run + [row], max(6.0, 0.018 * (right - left)))):
                        emit(run, page["number"], col, right - left)
                        run = []
                    run.append(row)
                else:
                    emit(run, page["number"], col, right - left)
                    run = []
    return dedup_tables(out)


def markdown_cell(value: Any) -> str:
    return str(value or "").replace("\\", "\\\\").replace("|", "\\|").replace("\r", "").replace("\n", "<br>")


def tables_markdown(tables: list[dict]) -> str:
    lines = ["# Table structure candidates", "", "All structures require verification; merged cells and cross-page continuation are not evaluated.", ""]
    for table in tables:
        lines += [f"## {table['evidence_id']} — page {table['page']}", "",
                  f"Method: `{table['method']}`; status: `{table.get('structure_status', 'candidate_unverified')}`.", ""]
        count = int(table.get("column_count", 0))
        rows = table.get("rows", [])
        if count and rows:
            header = [markdown_cell(v) for v in rows[0]] + [""] * max(0, count - len(rows[0]))
            lines.append("| " + " | ".join(header[:count]) + " |")
            lines.append("| " + " | ".join(["---"] * count) + " |")
            for row in rows[1:]:
                values = [markdown_cell(v) for v in row] + [""] * max(0, count - len(row))
                lines.append("| " + " | ".join(values[:count]) + " |")
        else:
            lines.append("No row/column structure recovered.")
        lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# OCR with safe placeholders, stale-output removal and nested deadlines.


def _error_excerpt(value: str | None) -> str:
    return (value or "").strip()[-2000:]


def run_ocr(
    command: str, pdf_path: str, page_no: int, out_dir: Path,
    per_call_timeout: float = 60.0, global_deadline: float | None = None,
) -> dict:
    result: dict = {"text": None, "page": page_no, "status": "not_run"}
    if not command:
        result.update(status="not_configured", error="OCR command not configured")
        return result
    remaining = per_call_timeout if global_deadline is None else min(per_call_timeout, global_deadline - time.monotonic())
    if remaining <= 0:
        result.update(status="global_timeout", error="global OCR deadline exhausted")
        return result
    started = time.monotonic()
    try:
        # Calls are sequential and page-specific.  Remove every old .txt before
        # starting so an empty/failing command can never reuse stale OCR text.
        target = ensure_dir(out_dir / f"ocr-p{page_no:03d}")
        for stale in target.glob("*.txt"):
            if stale.is_file():
                stale.unlink()
        # Placeholders are substituted as shell words, not interpolated into
        # quotes supplied by the template.  shlex.quote is POSIX-safe on Linux.
        cmd = (command.replace("{input_pdf}", shlex.quote(os.fspath(pdf_path)))
                      .replace("{page}", str(int(page_no)))
                      .replace("{output_dir}", shlex.quote(str(target))))
        try:
            proc = subprocess.run(
                cmd, shell=True, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=max(0.05, remaining),
            )
            result["returncode"] = proc.returncode
            result["stderr"] = _error_excerpt(proc.stderr)
            result["stdout"] = _error_excerpt(proc.stdout)
            if proc.returncode != 0:
                result.update(status="failed", error=f"OCR command exited {proc.returncode}")
                return result
            texts = []
            for path in sorted(target.glob("*.txt"), key=lambda p: p.name):
                if path.is_file():
                    texts.append(path.read_text(encoding="utf-8", errors="replace"))
            text = clean_extraction("\n".join(texts)).strip()
            if not text:
                result.update(status="empty", error="OCR produced no non-empty UTF-8 .txt output")
            else:
                result.update(status="success", text=text)
        except subprocess.TimeoutExpired as exc:
            status = "global_timeout" if global_deadline is not None and time.monotonic() >= global_deadline else "timeout"
            result.update(status=status, error=f"OCR exceeded {remaining:.2f}s deadline",
                          stderr=_error_excerpt(exc.stderr if isinstance(exc.stderr, str) else None))
        except Exception as exc:
            result.update(status="failed", error=f"{type(exc).__name__}: {str(exc)[:500]}")
    except Exception as exc:
        result.update(status="failed", error=f"cannot prepare fresh OCR workspace: {type(exc).__name__}: {str(exc)[:500]}")
    result["elapsed_seconds"] = round(time.monotonic() - started, 3)
    return result


# ---------------------------------------------------------------------------
# Figures: crop only graphics-supported regions, never caption-width strips.


def _as_bbox(value: Any) -> list[float] | None:
    try:
        bbox = [float(v) for v in value]
        return bbox if valid_bbox(bbox) else None
    except Exception:
        return None


def horizontal_overlap(a: list[float], b: list[float]) -> float:
    return max(0.0, min(a[2], b[2]) - max(a[0], b[0]))


def figure_region_for_caption(cap: dict, page: dict, graphics: list[dict]) -> tuple[list[float] | None, str]:
    bbox = cap["bbox"]
    pw, ph = page["width"], page["height"]
    layout = page.get("layout", {})
    if is_full_width(cap, pw, layout):
        left, right = 0.0, pw
    else:
        col = column_of(cap, layout)
        gutters = layout.get("gutters", [])
        left = gutters[col - 1] if col else 0.0
        right = gutters[col] if col < len(gutters) else pw
    column_box = [left, 0.0, right, ph]
    candidates = []
    for graphic in graphics:
        g = graphic["bbox"]
        width, height = g[2] - g[0], g[3] - g[1]
        if g[3] > bbox[1] + 6 or bbox[1] - g[3] > 0.80 * ph:
            continue
        if horizontal_overlap(g, column_box) < max(5.0, 0.20 * width):
            continue
        candidates.append(graphic)
    if not candidates:
        return None, "no_image_or_drawing_bounds_in_caption_column"
    candidates.sort(key=lambda g: (g["bbox"][3], g["bbox"][1]), reverse=True)
    selected = [candidates[0]]
    current = candidates[0]["bbox"][:]
    for graphic in candidates[1:]:
        g = graphic["bbox"]
        vertical_gap = current[1] - g[3]
        vertical_overlap = min(current[3], g[3]) - max(current[1], g[1])
        overlaps_x = horizontal_overlap(g, current) >= min(5.0, 0.15 * min(g[2] - g[0], current[2] - current[0]))
        if ((-8 <= vertical_gap <= 36) or vertical_overlap > 0) and overlaps_x:
            selected.append(graphic)
            current = [min(current[0], g[0]), min(current[1], g[1]), max(current[2], g[2]), max(current[3], g[3])]
    x0, y0, x1, y1 = current
    if x1 - x0 < 20 or y1 - y0 < 20:
        return None, "graphics_bounds_too_small"
    if bbox[1] - y1 > max(80.0, 0.20 * ph):
        return None, "caption_too_far_from_graphics"
    # Prose between graphics and caption means the spatial association is unsafe.
    intervening = [
        l for l in page["lines"] if l.get("role") == "body" and l["evidence_id"] != cap.get("source_line_evidence_id")
        and l["bbox"][1] >= y1 - 1 and l["bbox"][3] <= bbox[1] + 1
        and horizontal_overlap(l["bbox"], current) > 5 and not CAPTION_RE.match(l.get("text", ""))
    ]
    if intervening:
        return None, "intervening_prose_between_graphics_and_caption"
    clip = [max(0.0, x0 - 4), max(0.0, y0 - 4), min(pw, x1 + 4), min(bbox[1] - 2, y1 + 4)]
    if not valid_bbox(clip) or clip[2] - clip[0] < 20 or clip[3] - clip[1] < 20:
        return None, "invalid_graphics_crop"
    kinds = {g["kind"] for g in selected}
    basis = "+".join(sorted(kinds)) + "_bounds"
    return [round(float(v), 2) for v in clip], basis


# ---------------------------------------------------------------------------
# Main pipeline.


def positive_float(value: str) -> float:
    parsed = float(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be positive")
    return parsed


def failure_report(work: Path, reason: str, detail: dict) -> int:
    atomic_json(work / "parse_report.json", {
        "status": "failure", "reason": reason,
        "uncertainty": [{"kind": reason, "item": "input PDF", **detail}],
        "changes": [],
    })
    print(json.dumps({"status": "failure", "reason": reason}, ensure_ascii=False))
    return 2


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pdf", required=True)
    parser.add_argument("--work", required=True)
    parser.add_argument("--ocr-command", default=os.environ.get("PDF_OCR_COMMAND", ""))
    parser.add_argument("--ocr-timeout", type=positive_float, default=60.0, help="per-page OCR deadline in seconds")
    parser.add_argument("--ocr-global-timeout", type=positive_float, default=240.0, help="whole-document OCR deadline")
    parser.add_argument("--zoom", type=positive_float, default=3.0)
    args = parser.parse_args()
    if not 0.5 <= args.zoom <= 8:
        parser.error("--zoom must be between 0.5 and 8")

    work = ensure_dir(args.work)
    fig_dir = ensure_dir(work / "figures")
    preview_dir = ensure_dir(work / "previews")
    changes: list[dict] = []
    uncertainty: list[dict] = []
    status = "success"
    backend, backend_attempts = open_backend(args.pdf, work)
    if backend is None:
        reasons = {a.get("reason") for a in backend_attempts}
        if "encrypted" in reasons:
            atomic_json(work / "parse_report.json", {
                "status": "partial", "reason": "encrypted", "backend_attempts": backend_attempts,
                "uncertainty": [{"kind": "encrypted", "item": "input PDF",
                                 "detail": "PDF requires a password; content not extracted"}],
                "changes": [],
            })
            print(json.dumps({"status": "partial", "reason": "encrypted"}, ensure_ascii=False))
            return 1
        return failure_report(work, "no_pdf_backend", {
            "detail": "no usable PDF backend (pymupdf, poppler pdftotext, pypdf)",
            "attempts": backend_attempts,
        })
    if getattr(backend, "encrypted", False):
        page_total = 0
        try:
            page_total = backend.page_count()
        except Exception:
            pass
        atomic_json(work / "parse_report.json", {
            "status": "partial", "reason": "encrypted", "pdf_pages": page_total,
            "backend": backend.name, "backend_attempts": backend_attempts,
            "uncertainty": [{"kind": "encrypted", "item": "input PDF",
                             "detail": "PDF requires a password; content not extracted"}],
            "changes": [],
        })
        print(json.dumps({"status": "partial", "reason": "encrypted"}, ensure_ascii=False))
        backend.close()
        return 1
    page_total = backend.page_count()
    if page_total == 0:
        backend.close()
        return failure_report(work, "zero_page_pdf", {"detail": "PDF contains zero pages; no extraction was attempted",
                                                      "backend": backend.name})
    if backend.name != "pymupdf":
        uncertainty.append({
            "kind": "backend_fallback", "item": "document",
            "detail": f"primary PyMuPDF backend unavailable; using {backend.name}",
            "attempts": backend_attempts,
            "resolution": ("line-level coordinates retained but font metrics unavailable"
                           if backend.name == "poppler_bbox" else
                           "page-precision text only; reading order is the backend's own order; verify against previews"),
        })
        status = "partial"

    pages: list[dict] = []
    preview_failures: list[dict] = []
    for pno in range(1, page_total + 1):
        pw, ph = backend.page_size(pno)
        try:
            lines = backend.extract_lines(pno)
            extraction_error = None
        except Exception as exc:
            lines = []
            extraction_error = {"error_type": type(exc).__name__, "detail": str(exc)[:500]}
            uncertainty.append({"kind": "text_extraction_failed", "item": f"page {pno}", **extraction_error,
                                "resolution": "native page excluded from prose; OCR fallback may still run"})
            status = "partial"
        try:
            raw_page_text = backend.raw_text(pno) or ""
            raw_count = nonspace_len(raw_page_text)
            raw_error = None
        except Exception as exc:
            raw_page_text, raw_count = "", None
            raw_error = {"error_type": type(exc).__name__, "detail": str(exc)[:500]}
            uncertainty.append({"kind": "raw_text_proxy_failed", "item": f"page {pno}", **raw_error})
            status = "partial"
        layout = page_layout(lines, pw, ph)
        if layout.get("reason") == "competing_column_starts":
            uncertainty.append({
                "kind": "layout_ambiguous", "item": f"page {pno}",
                "detail": "materially different column starts have similar text-occupancy support",
                "resolution": "conservative single-column geometric order; inspect page preview",
                "alternatives": layout.get("alternatives", []),
            })
            status = "partial"
        if not backend.render_preview(pno, preview_dir / f"page-{pno:03d}.png"):
            failure = {"page": pno, "backend": backend.name,
                       "detail": "preview renderer unavailable or failed for this backend"}
            preview_failures.append(failure)
            uncertainty.append({"kind": "preview_failed", "item": f"page {pno}", **failure,
                                "resolution": "status downgraded; no preview claimed for this page"})
            status = "partial"
        pages.append({
            "number": pno, "width": pw, "height": ph, "lines": lines, "layout": layout,
            "raw_page_text": raw_page_text, "raw_native_char_count": raw_count,
            "native_extraction_error": extraction_error, "raw_proxy_error": raw_error,
        })

    symbol_pages = [str(p["number"]) for p in pages
                    if any(l.get("symbol_font_unmapped") for l in p["lines"])]
    if symbol_pages:
        uncertainty.append({
            "kind": "symbol_font_unmapped", "item": "pages " + ", ".join(symbol_pages),
            "detail": "text in Symbol-type fonts extracted as ASCII code points; Greek mapping not guessed",
            "resolution": "verbatim code points and font name retained; verify glyphs against page previews",
        })
        status = "partial"

    classify_running(pages)

    # OCR is integrated into each page before ordering, evidence IDs, global
    # reading indices, document.md, paragraphs or sections are assigned.
    ocr_pages: list[int] = []
    ocr_attempts: list[dict] = []
    ocr_deadline = time.monotonic() + args.ocr_global_timeout
    for page in pages:
        native_chars = sum(nonspace_len(l["text"]) for l in page["lines"] if l.get("role") != "running")
        if native_chars >= 20:
            continue
        if not args.ocr_command:
            uncertainty.append({"kind": "no_text_layer", "item": f"page {page['number']}",
                                "detail": "fewer than 20 native non-whitespace characters and OCR not configured",
                                "resolution": "page excluded from prose flow; not described as parsed"})
            status = "partial"
            continue
        result = run_ocr(args.ocr_command, args.pdf, page["number"], work,
                         args.ocr_timeout, ocr_deadline)
        public_result = {k: v for k, v in result.items() if k != "text"}
        ocr_attempts.append(public_result)
        if result.get("text"):
            # Preserve native evidence but do not interleave tiny native fragments
            # with a whole-page OCR transcription in the reading flow.
            for line in page["lines"]:
                if line.get("role") == "body":
                    line["role"] = "ocr_superseded"
                    line["structure_role"] = "ocr_superseded"
                    line["superseded_by"] = f"p{page['number']:03d}-o01"
            text = result["text"]
            bbox = [0.0, 0.0, round(page["width"], 2), round(page["height"], 2)]
            page["lines"].append({
                "page": page["number"], "bbox": bbox, "text": text, "text_markup": text,
                "size": 10.0, "font": "ocr", "flags": 0, "coordinate_precision": "region",
                "kind": "text", "role": "body", "structure_role": "body", "ocr": True,
                "ocr_scope": "whole_page", "ocr_status": "unverified_transcription",
            })
            ocr_pages.append(page["number"])
            uncertainty.append({"kind": "ocr_unverified", "item": f"page {page['number']}",
                                "detail": "whole-page OCR replaced small native fragments in the prose flow",
                                "resolution": "native fragments retained as ocr_superseded; verify OCR against preview"})
            status = "partial"
        else:
            uncertainty.append({
                "kind": "no_text_layer", "item": f"page {page['number']}",
                "detail": f"no usable native text; OCR {result.get('status')}: {result.get('error', 'unknown error')}",
                "ocr": public_result,
                "resolution": "page excluded from prose flow; error details retained; not described as parsed",
            })
            status = "partial"

    blocks: list[dict] = []
    reading_index = 0
    for page in pages:
        ordered = order_page(page["lines"], page["width"], page["layout"])
        line_seq = ocr_seq = 0
        for line in ordered:
            line["column"] = -1 if is_full_width(line, page["width"], page["layout"]) else column_of(line, page["layout"])
            if line.get("ocr"):
                ocr_seq += 1
                line["evidence_id"] = f"p{page['number']:03d}-o{ocr_seq:02d}"
            else:
                line_seq += 1
                line["evidence_id"] = f"p{page['number']:03d}-l{line_seq:04d}"
            reading_index += 1
            line["reading_index"] = reading_index
            line["locator"] = locator_for(line["page"], line["bbox"], "(OCR region)" if line.get("ocr") else "")
            blocks.append(line)
        page["lines"] = ordered

    classify_structure(pages)
    paragraphs = build_paragraphs(pages)
    section_data = build_sections(pages)

    document_parts = ["# PDF reading-order extraction", ""]
    for block in blocks:
        if block.get("role") != "body":
            continue
        anchor = f"<!-- {{#{block['evidence_id']} p{block['page']} bbox={','.join(str(v) for v in block['bbox'])}}} -->"
        document_parts += [anchor, block.get("text_markup") or block.get("text", ""), ""]
    atomic_write_text(work / "document.md", "\n".join(document_parts))

    structured_parts = [
        "# Structured reading view", "",
        "Paragraph joins are heuristic display aids. Authoritative text remains line-faithful in document.md and blocks.jsonl.", "",
    ]
    for paragraph in paragraphs:
        ids = ",".join(paragraph["evidence_ids"])
        structured_parts.append(f"<!-- {{#{paragraph['paragraph_id']} lines={ids}}} -->")
        if paragraph["kind"] == "heading":
            structured_parts += ["#" * min(6, 1 + _heading_level(paragraph["text"])) + " " + paragraph["text"], ""]
        else:
            structured_parts += [paragraph["text"], ""]
    atomic_write_text(work / "structured.md", "\n".join(structured_parts))
    atomic_jsonl(work / "blocks.jsonl", blocks)
    atomic_json(work / "paragraphs.json", paragraphs)
    atomic_json(work / "sections.json", section_data)
    changes.append(change("extract_text", f"Extracted {len(blocks)} line/region blocks from {page_total} pages via {backend.name}."))
    changes.append(change("structure", f"Built {len(paragraphs)} paragraph and {len(section_data['sections'])} section candidates."))

    # Tables: backend diagnostics survive fallback, and Markdown is only a view.
    tables, table_method, table_backend_errors = extract_tables(args.pdf)
    if table_method != "pdfplumber" or table_backend_errors:
        geometric = geometric_table_candidates(pages)
        existing_keys = {(t["page"], _table_text_key(t)) for t in tables}
        tables.extend(t for t in geometric if (t["page"], _table_text_key(t)) not in existing_keys)
        tables = dedup_tables(tables)
        if geometric:
            uncertainty.append({"kind": "table_structure_unverified", "item": f"{len(geometric)} geometric candidates",
                                "detail": "geometric fallback is restricted to one detected column and x-aligned rows",
                                "resolution": "candidate_unverified; inspect table rules, cells and previews"})
            status = "partial"
    if table_backend_errors:
        uncertainty.append({"kind": "table_backend_error", "item": "pdfplumber",
                            "detail": "one or more table backend operations failed",
                            "errors": table_backend_errors,
                            "resolution": "successfully extracted tables retained; geometric candidates added where possible"})
        status = "partial"
    per_page_table: dict[int, int] = {}
    for table in sorted(tables, key=lambda t: (t["page"], t["bbox"][1], t["bbox"][0], t["method"])):
        seq = per_page_table.get(table["page"], 0) + 1
        per_page_table[table["page"]] = seq
        table["table_id"] = f"p{int(table['page']):03d}-t{seq:02d}"
        table["evidence_id"] = table["table_id"]
        table["kind"] = "table"
        table["locator"] = locator_for(table["page"], table["bbox"])
    tables = sorted(tables, key=lambda t: t["evidence_id"])
    atomic_json(work / "tables.json", tables)
    atomic_write_text(work / "tables.md", tables_markdown(tables))

    # Equations and complete caption ledger.
    equations: list[dict] = []
    figures: list[dict] = []
    paper_figures: list[dict] = []
    per_page_equation: dict[int, int] = defaultdict(int)
    per_page_caption: dict[int, int] = defaultdict(int)
    for page in pages:
        pno = page["number"]
        for line in page["lines"]:
            if line.get("role") != "body":
                continue
            if looks_like_equation(line["text"]):
                per_page_equation[pno] += 1
                equations.append({
                    "evidence_id": f"p{pno:03d}-e{per_page_equation[pno]:02d}", "kind": "equation",
                    "page": pno, "bbox": line["bbox"], "text": line["text"],
                    "text_markup": line["text_markup"], "locator": locator_for(pno, line["bbox"]),
                    "source_line_evidence_id": line["evidence_id"],
                    "structure_status": "text_level_candidate", "verified": False,
                    "latex_structural_recovery": "not_performed",
                    "note": "character-level extraction only; LaTeX structural recovery is not performed",
                })
            match = CAPTION_RE.match(line["text"])
            if match:
                per_page_caption[pno] += 1
                kind = "table" if match.group(1).lower().startswith("table") or match.group(1) == "表" else "figure"
                evidence_id = f"p{pno:03d}-c{per_page_caption[pno]:02d}"
                line["caption_evidence_id"] = evidence_id
                paper_figures.append({
                    "evidence_id": evidence_id, "kind": kind, "page": pno,
                    "caption": line["text"], "text": line["text"], "bbox": line["bbox"],
                    "locator": locator_for(pno, line["bbox"]),
                    "source_line_evidence_id": line["evidence_id"],
                    "caption_status": "single_start_line; continuation lines not inferred",
                })
    uncertainty.append({
        "kind": "latex_structure_not_recovered", "item": "all equations",
        "detail": "LaTeX structural recovery is not performed; equation records are text-level candidates only",
        "resolution": "use source line evidence and text_markup; do not claim semantic mathematical parsing",
    })

    per_page_figure: dict[int, int] = defaultdict(int)
    graphics_cache: dict[int, tuple[list[dict], list[dict]]] = {}
    for cap in [c for c in paper_figures if c["kind"] == "figure"]:
        pno = cap["page"]
        per_page_figure[pno] += 1
        figure_id = f"p{pno:03d}-f{per_page_figure[pno]:02d}"
        base = {
            "figure_id": figure_id, "evidence_id": figure_id, "kind": "figure", "page": pno,
            "caption": cap["caption"], "caption_evidence_id": cap["evidence_id"],
            "source_line_evidence_id": cap["source_line_evidence_id"], "caption_bbox": cap["bbox"],
            "locator": locator_for(pno, cap["bbox"]),
        }
        if pno not in graphics_cache:
            try:
                graphics_cache[pno] = backend.graphic_regions(pno)
            except Exception as exc:
                graphics_cache[pno] = ([], [{"stage": "graphic_regions", "error_type": type(exc).__name__,
                                             "detail": str(exc)[:500]}])
        graphics, graphics_errors = graphics_cache[pno]
        region, basis = figure_region_for_caption(cap, pages[pno - 1], graphics)
        if region is None:
            reason = basis
            if graphics_errors:
                reason += "; graphics backend errors: " + json.dumps(graphics_errors, ensure_ascii=False)
            figures.append({**base, "bbox": cap["bbox"], "source_type": "caption-only",
                            "region_status": "unreliable", "region_reason": reason,
                            "uncertainty": "caption retained; no reliable image/drawing crop region"})
            uncertainty.append({"kind": "figure_region_unreliable", "item": figure_id,
                                "detail": reason, "graphics_errors": graphics_errors,
                                "resolution": "caption-only record; no caption-width strip or invented crop produced"})
            status = "partial"
            continue
        try:
            out = fig_dir / f"{figure_id}.png"
            if not backend.crop(pno, region, args.zoom, out):
                raise RuntimeError(f"crop unsupported or failed for backend {backend.name}")
            figures.append({
                **base, "bbox": region, "path": str(out.relative_to(work)).replace("\\", "/"),
                "sha256": sha256_file(out), "source_type": "pdf-crop",
                "region_status": "graphics_bounded", "region_basis": basis,
                "region_verified": False,
            })
        except Exception as exc:
            figures.append({**base, "bbox": cap["bbox"], "source_type": "caption-only",
                            "region_status": "crop_failed", "uncertainty": f"{type(exc).__name__}: {str(exc)[:500]}"})
            uncertainty.append({"kind": "figure_crop_failed", "item": figure_id,
                                "error_type": type(exc).__name__, "detail": str(exc)[:500],
                                "resolution": "caption-only record retained; status downgraded"})
            status = "partial"
    atomic_json(work / "equations.json", equations)
    atomic_json(work / "figures.json", figures)
    atomic_json(work / "paper-figures.json", paper_figures)

    # Independent backend cross-check: only character volumes are compared.
    cross_check: dict = {"method": "unavailable", "pages_compared": 0, "disagreements": []}
    if pypdf is not None and backend.name != "pypdf_text":
        try:
            reader = pypdf.PdfReader(args.pdf)
            mine: dict[int, int] = defaultdict(int)
            for block in blocks:
                if not block.get("ocr"):
                    mine[block["page"]] += nonspace_len(block["text"])
            disagreements = []
            for pno, ref_page in enumerate(reader.pages, 1):
                reference = nonspace_len(ref_page.extract_text() or "")
                local = mine.get(pno, 0)
                if max(local, reference) and abs(local - reference) / max(local, reference) > 0.15:
                    disagreements.append({"page": pno, "backend_chars": local, "pypdf_chars": reference})
            page_count_mismatch = len(reader.pages) != page_total
            cross_check = {"method": "pypdf_char_count", "pages_compared": len(reader.pages),
                           "page_count_mismatch": page_count_mismatch,
                           "backend": backend.name, "backend_pages": page_total,
                           "pypdf_pages": len(reader.pages),
                           "disagreements": disagreements}
            if page_count_mismatch:
                uncertainty.append({
                    "kind": "text_layer_disagreement", "item": "document page count",
                    "detail": f"{backend.name} reports {page_total} pages but pypdf reports {len(reader.pages)}",
                    "resolution": "status downgraded; inspect PDF page tree and previews",
                })
                status = "partial"
            if disagreements:
                uncertainty.append({
                    "kind": "text_layer_disagreement",
                    "item": "pages " + ", ".join(str(d["page"]) for d in disagreements),
                    "detail": f"per-page non-whitespace character counts differ by >15% between {backend.name} and pypdf",
                    "resolution": "status downgraded; primary backend coordinates remain authoritative; verify previews",
                })
                status = "partial"
        except Exception as exc:
            cross_check = {"method": "pypdf_failed", "pages_compared": 0, "disagreements": [],
                           "error_type": type(exc).__name__, "detail": str(exc)[:500]}

    # Honest quality signals: raw page get_text('text') is an independent API
    # count proxy, not a claim of reading-order, completeness or semantic accuracy.
    native_line_chars = sum(nonspace_len(b["text"]) for b in blocks if not b.get("ocr"))
    raw_counts = [p["raw_native_char_count"] for p in pages if p["raw_native_char_count"] is not None]
    raw_page_chars = sum(raw_counts) if len(raw_counts) == len(pages) else None
    native_raw_ratio = round(native_line_chars / raw_page_chars, 4) if raw_page_chars else None
    relevant_blocks = [b for b in blocks if b.get("role") != "ocr_superseded"]
    body_chars = sum(len(b["text"]) for b in relevant_blocks if b.get("role") == "body")
    captured = sum(len(b["text"]) for b in relevant_blocks)
    flow_share = round(body_chars / captured, 4) if captured else None
    if native_raw_ratio is not None and native_raw_ratio < 0.97:
        uncertainty.append({"kind": "native_raw_text_count_low", "item": "document",
                            "detail": f"native line/raw-page non-whitespace character ratio={native_raw_ratio} below 0.97",
                            "resolution": "diagnostic only, not a completeness metric; status downgraded for preview review"})
        status = "partial"
    if flow_share is not None and flow_share < 0.70:
        uncertainty.append({"kind": "flow_share_low", "item": "document",
                            "detail": f"reading_flow_char_share={flow_share} below 0.70",
                            "resolution": "many retained blocks are running/superseded; verify reading flow"})
        status = "partial"

    native_quality_parts = []
    for page in pages:
        if page["raw_native_char_count"] is not None:
            native_quality_parts.append(page["raw_page_text"])
        else:
            native_quality_parts.append("".join(l["text"] for l in page["lines"] if not l.get("ocr")))
    native_raw_text = "".join(native_quality_parts)
    ocr_text = "".join(b["text"] for b in blocks if b.get("ocr"))
    quality_text = native_raw_text + ocr_text
    replacement_count = quality_text.count("\ufffd")
    quality_chars = len(quality_text)
    replacement_ratio = replacement_count / quality_chars if quality_chars else 0.0
    replacement_limit = max(20, quality_chars / 2000)
    excessive_replacement = bool(quality_chars and (
        replacement_ratio > 0.002 or replacement_count > replacement_limit
    ))
    if excessive_replacement:
        uncertainty.append({
            "kind": "text_layer_damaged", "item": "document",
            "detail": f"excessive U+FFFD: count={replacement_count}, ratio={replacement_ratio:.6f}, absolute_limit={replacement_limit:.1f}",
            "resolution": "replacement characters preserved without guessing; status downgraded",
        })
        status = "partial"

    # Evidence index is deliberately last so every derived ID and locator exists.
    evidence_records: list[dict] = []
    for block in blocks:
        evidence_records.append({
            "record_type": "line", "evidence_id": block["evidence_id"], "kind": "text",
            "page": block["page"], "bbox": block["bbox"], "text": block["text"],
            "role": block.get("role"), "structure_role": block.get("structure_role"),
            "ocr": bool(block.get("ocr")), "coordinate_precision": block.get("coordinate_precision"),
            "locator": block["locator"], "reading_index": block["reading_index"],
        })
    for table in tables:
        evidence_records.append({
            "record_type": "table", "evidence_id": table["evidence_id"], "kind": "table",
            "page": table["page"], "bbox": table["bbox"],
            "text": "\n".join("\t".join(row) for row in table.get("rows", [])),
            "locator": table["locator"], "structure_status": table.get("structure_status"),
        })
    for equation in equations:
        evidence_records.append({
            "record_type": "equation", "evidence_id": equation["evidence_id"], "kind": "equation",
            "page": equation["page"], "bbox": equation["bbox"], "text": equation["text"],
            "locator": equation["locator"], "source_line_evidence_id": equation["source_line_evidence_id"],
            "latex_structural_recovery": "not_performed",
        })
    for caption in paper_figures:
        evidence_records.append({
            "record_type": "caption", "evidence_id": caption["evidence_id"], "kind": caption["kind"],
            "page": caption["page"], "bbox": caption["bbox"], "text": caption["text"],
            "locator": caption["locator"], "source_line_evidence_id": caption["source_line_evidence_id"],
        })
    atomic_jsonl(work / "evidence-index.jsonl", evidence_records)

    changes.append(change("extract_tables", f"{len(tables)} row/column candidates via {table_method}."))
    changes.append(change("extract_figures",
                          f"{sum(f['source_type'] == 'pdf-crop' for f in figures)} graphics-bounded crops; "
                          f"{sum(f['source_type'] == 'caption-only' for f in figures)} caption-only; "
                          f"{len(paper_figures)} total figure/table captions."))
    changes.append(change("cross_check", f"{cross_check['method']}; {len(cross_check['disagreements'])} page disagreements."))
    report = {
        "status": status, "pdf_pages": page_total, "block_count": len(blocks),
        "backend": {"selected": backend.name, "attempts": backend_attempts,
                    "font_features": bool(getattr(backend, "font_features", False)),
                    "graphics_support": bool(getattr(backend, "supports_graphics", False))},
        "ocr_pages": ocr_pages,
        "ocr": {"per_call_timeout_seconds": args.ocr_timeout,
                "global_timeout_seconds": args.ocr_global_timeout, "attempts": ocr_attempts},
        "columns_per_page": {str(p["number"]): p["layout"] for p in pages},
        "preview_failures": preview_failures,
        "tables": {"count": len(tables), "method": table_method, "backend_errors": table_backend_errors},
        "equations": {"count": len(equations), "latex_structural_recovery": "not_performed"},
        "figures": {"captions": len(paper_figures),
                    "figure_captions": sum(c["kind"] == "figure" for c in paper_figures),
                    "cropped": sum(f["source_type"] == "pdf-crop" for f in figures),
                    "caption_only": sum(f["source_type"] == "caption-only" for f in figures)},
        "structure": {"paragraphs": len(paragraphs), "sections": len(section_data["sections"]),
                      "front_matter_candidates": len(section_data["front_matter_candidates"]),
                      "verified": False},
        "quality": {
            "native_line_nonspace_chars": native_line_chars,
            "raw_page_nonspace_chars": raw_page_chars,
            "native_line_to_raw_page_char_ratio": native_raw_ratio,
            "raw_page_count_proxy_note": "independent raw page text API count proxy; not a semantic, order or completeness metric",
            "reading_flow_char_share": flow_share,
            "replacement_characters": {"count": replacement_count, "total_chars": quality_chars,
                                       "ratio": round(replacement_ratio, 6), "excessive": excessive_replacement},
        },
        "cross_check": cross_check, "evidence_index_records": len(evidence_records),
        "external_supplement_used": False,
        "tables_merged_cells": "not_evaluated", "tables_cross_page_continuation": "not_evaluated",
        "uncertainty": uncertainty, "changes": changes,
    }
    atomic_json(work / "parse_report.json", report)
    print(json.dumps({"status": status, "pages": page_total, "blocks": len(blocks),
                      "backend": backend.name,
                      "tables": len(tables), "figures": sum(f["source_type"] == "pdf-crop" for f in figures)},
                     ensure_ascii=False))
    backend.close()
    return 0 if status == "success" else 1


if __name__ == "__main__":
    raise SystemExit(main())
