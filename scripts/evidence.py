"""Stable evidence references and source-bound verbatim quote verification."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import normalise_text, normalise_with_map, read_jsonl  # noqa: E402


def _ordered(blocks: list[dict]) -> list[dict]:
    return sorted(blocks, key=lambda b: (b.get("page", 0), b.get("reading_index", 0), str(b.get("evidence_id") or "")))


def _bound(match: dict, expected_id: str | None, expected_page: int | None) -> dict:
    ids = match.get("evidence_ids") or [match.get("evidence_id")]
    pages = match.get("pages") or [match.get("page")]
    if expected_id and expected_id not in ids:
        return {"state": "unverified", "reason": "evidence_id_mismatch", "matched": match}
    if expected_page is not None and expected_page not in pages:
        return {"state": "unverified", "reason": "page_mismatch", "matched": match}
    return match


def verify_quote(quote: str, blocks: list[dict], expected_id: str | None = None,
                 expected_page: int | None = None) -> dict:
    """Verify a quote in one record or a short, genuinely adjacent body-text stream.

    Numeric punctuation is never removed. An evidence ID/page declaration is binding,
    so a quotation found elsewhere cannot certify the requested source location.
    """
    if not quote or not str(quote).strip():
        return {"state": "unverified", "reason": "empty_quote"}
    q = str(quote).strip()
    qn = normalise_text(q)
    seq = _ordered([b for b in blocks if isinstance(b, dict)])
    for b in seq:
        text = str(b.get("text") or b.get("quote") or "")
        if q in text:
            match = {"state": "verbatim", "evidence_id": b.get("evidence_id"),
                     "evidence_ids": [b.get("evidence_id")], "page": b.get("page"),
                     "pages": [b.get("page")]}
            return _bound(match, expected_id, expected_page)
    for b in seq:
        text = str(b.get("text") or b.get("quote") or "")
        if qn and qn in normalise_text(text):
            match = {"state": "normalised", "evidence_id": b.get("evidence_id"),
                     "evidence_ids": [b.get("evidence_id")], "page": b.get("page"),
                     "pages": [b.get("page")],
                     "note": "matches after NFC/ligature/whitespace normalisation only"}
            return _bound(match, expected_id, expected_page)

    # Reconstruct only consecutive prose records. Running heads are excluded, and
    # a gap of more than one page terminates the candidate stream.
    prose = [b for b in seq if b.get("role", "body") not in {"running", "ocr_superseded"}
             and str(b.get("kind", "text")) in {"text", "paragraph", "caption", "equation"}]
    for start in range(len(prose)):
        ids: list[str] = []
        pages: list[int] = []
        combined = ""
        previous_page = None
        for b in prose[start:start + 16]:
            page = b.get("page")
            if previous_page is not None and isinstance(page, int) and page - previous_page > 1:
                break
            if isinstance(page, int):
                previous_page = page
                if page not in pages:
                    pages.append(page)
            ids.append(str(b.get("evidence_id") or ""))
            combined += "\n" + str(b.get("text") or b.get("quote") or "")
            if qn and qn in normalise_text(combined):
                match = {"state": "normalised", "evidence_id": ids[0], "evidence_ids": ids,
                         "page": pages[0] if pages else None, "pages": pages,
                         "note": "continuous adjacent prose; whitespace/ligatures normalised only"}
                return _bound(match, expected_id, expected_page)
            if len(combined) > max(4000, len(q) * 4 + 500):
                break
    return {"state": "unverified", "reason": "quote_not_in_declared_material"}


def locate(quote: str, blocks: list[dict], window: int = 90) -> dict:
    q = str(quote or "").strip()
    qn = normalise_text(q)
    for b in _ordered(blocks):
        text = str(b.get("text") or b.get("quote") or "")
        idx = text.find(q)
        if idx < 0 and qn:
            normalised, index_map = normalise_with_map(text)
            norm_idx = normalised.find(qn)
            idx = index_map[norm_idx] if norm_idx >= 0 and norm_idx < len(index_map) else -1
        if idx >= 0:
            return {
                "found": True, "page": b.get("page"), "block_id": b.get("evidence_id"),
                "bbox": b.get("bbox"), "char": idx,
                "snippet": text[max(0, idx): idx + max(len(q), window)],
            }
    return {"found": False, "reason": "quote_not_in_material"}


def make_evidence(block: dict, quote: str | None = None, kind: str | None = None) -> dict:
    text = str(block.get("text") or block.get("quote") or "")
    quote = (quote or text).strip()
    if len(quote) > 300:
        quote = quote[:300]
    page = block.get("page")
    bbox = block.get("bbox")
    return {
        "evidence_id": block.get("evidence_id") or block.get("id"),
        "source_id": block.get("source_id") or "source_pdf",
        "page": page,
        "bbox": bbox,
        "kind": kind or block.get("kind", "text"),
        "role": block.get("role", "body"),
        "quote": quote,
        "locator": block.get("locator") or f"page {page}, bbox {bbox}",
        "ocr": bool(block.get("ocr", False)),
        "coordinate_precision": block.get("coordinate_precision", "line"),
    }


def evidence_from_ids(ids: list[str], blocks: list[dict], quotes: dict[str, str] | None = None) -> list[dict]:
    by_id = {b.get("evidence_id") or b.get("id"): b for b in blocks}
    out = []
    for eid in ids or []:
        b = by_id.get(eid)
        if b:
            out.append(make_evidence(b, (quotes or {}).get(eid)))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--blocks", required=True, help="blocks.jsonl or evidence-index.jsonl")
    ap.add_argument("--quote")
    ap.add_argument("--evidence-id")
    ap.add_argument("--page", type=int)
    ap.add_argument("--mode", choices=["verify", "locate"], default="verify")
    args = ap.parse_args()
    blocks = read_jsonl(args.blocks)
    if args.mode == "verify":
        res = verify_quote(args.quote or "", blocks, args.evidence_id, args.page)
    else:
        res = locate(args.quote or "", blocks)
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res.get("state") != "unverified" and res.get("found", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
