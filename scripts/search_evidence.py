"""Small deterministic retrieval CLI over extracted evidence; no model calls."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import read_json, read_jsonl  # noqa: E402


def public_block(block: dict) -> dict:
    return {k: block.get(k) for k in (
        "evidence_id", "page", "bbox", "kind", "role", "text", "text_markup",
        "ocr", "locator", "section_id", "paragraph_id",
    ) if k in block}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True)
    ap.add_argument("--query", action="append", default=[], help="Literal term; repeat for AND")
    ap.add_argument("--regex", action="append", default=[], help="Optional regular expression; repeat for AND")
    ap.add_argument("--page", type=int, action="append", default=[])
    ap.add_argument("--kind", action="append", default=[])
    ap.add_argument("--limit", type=int, default=12)
    ap.add_argument("--context", type=int, default=1)
    args = ap.parse_args()
    work = Path(args.work)
    blocks = read_jsonl(work / "evidence-index.jsonl") or read_jsonl(work / "blocks.jsonl")
    if not args.query and not args.regex:
        sections = read_json(work / "sections.json", []) or []
        print(json.dumps({"mode": "inventory", "records": len(blocks), "sections": sections}, ensure_ascii=False))
        return 0
    try:
        regexes = [re.compile(p, re.I) for p in args.regex]
    except re.error as exc:
        print(json.dumps({"error": "invalid_regex", "detail": str(exc)}, ensure_ascii=False))
        return 2
    queries = [q.casefold() for q in args.query if q]
    pages = set(args.page)
    kinds = set(args.kind)
    matches = []
    for idx, block in enumerate(blocks):
        text = str(block.get("text") or block.get("quote") or "")
        if pages and block.get("page") not in pages:
            continue
        if kinds and block.get("kind") not in kinds:
            continue
        folded = text.casefold()
        if any(q not in folded for q in queries) or any(not rx.search(text) for rx in regexes):
            continue
        lo = max(0, idx - max(0, args.context))
        hi = min(len(blocks), idx + max(0, args.context) + 1)
        context = [public_block(b) for b in blocks[lo:hi]
                   if b.get("page") == block.get("page") and b.get("evidence_id") != block.get("evidence_id")]
        matches.append({"match": public_block(block), "context": context})
        if len(matches) >= max(1, min(args.limit, 50)):
            break
    print(json.dumps({"mode": "search", "returned": len(matches), "matches": matches}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
