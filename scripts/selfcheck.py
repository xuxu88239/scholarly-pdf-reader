"""Final package self-check: honest output, no secrets, resource limits."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import read_json, write_json  # noqa: E402

TEXT_SUFFIXES = {".md", ".txt", ".json", ".jsonl", ".yaml", ".yml", ".py", ".toml", ".sh", ".svg"}
SECRET_PATTERNS = [re.compile(p, re.I) for p in (
    r"Bearer\s+[A-Za-z0-9._\-]{16,}", r"\basp_[A-Za-z0-9]{10,}",
    r"\beyJ[A-Za-z0-9_\-]{20,}", r"\b(?:sk|ak)-[A-Za-z0-9]{16,}",
    r"PLAYGROUND_TOKEN\s*=\s*\S+",
)]
TIMING_KEYS = {"at", "duration_ms", "elapsed_ms", "timestamp", "render_ms"}


def strip_timing(obj):
    if isinstance(obj, dict):
        return {k: strip_timing(v) for k, v in obj.items() if k not in TIMING_KEYS}
    if isinstance(obj, list):
        return [strip_timing(v) for v in obj]
    return obj


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True)
    ap.add_argument("--output", required=True)
    ap.add_argument("--skill-dir", default="")
    ap.add_argument("--compare", default="")
    args = ap.parse_args()
    output = Path(args.output)
    result = read_json(output / "result.json", {}) or {}
    problems: list[str] = []

    if not result.get("case_id"):
        problems.append("result.json missing case_id")
    if result.get("status") not in {"success", "partial", "failure"}:
        problems.append("result.json status outside allowed enum")
    for key in ("result", "evidence", "sources", "uncertainty", "changes"):
        if key not in result:
            problems.append(f"result.json missing {key}")
    if result.get("status") != "success" and not result.get("uncertainty"):
        problems.append("non-success status without uncertainty")

    # Scan only delivered text files for accidental credential leakage.
    leaks: list[str] = []
    for p in output.rglob("*"):
        if not p.is_file() or p.suffix.lower() not in TEXT_SUFFIXES:
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if any(rx.search(text) for rx in SECRET_PATTERNS):
            leaks.append(str(p.relative_to(output)).replace("\\", "/"))
    if leaks:
        problems.append(f"possible credential-like text in: {leaks}")

    resource_report = None
    if args.skill_dir and Path(args.skill_dir).exists():
        root = Path(args.skill_dir)
        files = [p for p in root.rglob("*") if p.is_file()]
        symlinks = [p for p in root.rglob("*") if p.is_symlink()]
        text_files = [p for p in files if p.suffix.lower() in TEXT_SUFFIXES]
        sizes = [(p, p.stat().st_size) for p in text_files if p.stat().st_size > 512000]
        total = sum(p.stat().st_size for p in text_files)
        resource_report = {
            "text_files": len(text_files), "total_bytes": total,
            "oversize_files": [str(p.relative_to(root)) for p, _ in sizes],
            "symlinks": len(symlinks),
            "limits": {"text_files": 50, "per_file_bytes": 512000, "total_bytes": 2097152},
        }
        if len(text_files) > 50 or total > 2097152 or sizes or symlinks:
            problems.append("skill resource limits exceeded")

    # Measurable audit only: no self-assigned scores, no claimed correctness.
    # Structured evidence lives under evidence_records when the contract shadows
    # the top-level "evidence" name with a scalar type (see finalize.py).
    evidence = result.get("evidence_records")
    if not isinstance(evidence, list) or not evidence:
        evidence = result.get("evidence") if isinstance(result.get("evidence"), list) else []
    fields = result.get("contract_fields") or []
    parse = read_json(Path(args.work) / "parse_report.json", {}) or {}
    build = read_json(output / "build_report.json", {}) or {}
    qa = read_json(output / "qa_report.json", {}) or {}
    audit = {
        "completion": {
            "contract_fields": len(fields),
            "filled": max(0, len(fields) - len(result.get("contract_unresolved") or [])),
            "unresolved_fields": result.get("contract_unresolved") or [],
        },
        "verifiability": {
            "quotes_checked": len(evidence),
            "source_bound": sum(1 for e in evidence if isinstance(e, dict) and
                                (e.get("verification") or {}).get("state") in {"verbatim", "normalised"}),
            "numbers_checked": sum(1 for e in evidence if isinstance(e, dict) and
                                   re.search(r"\d", str(e.get("quote") or ""))),
            "anchored": sum(1 for e in evidence if isinstance(e, dict) and e.get("locator") and e.get("page")),
        },
        "coverage": {
            "body_blocks": parse.get("block_count"),
            "paragraph_candidates": (parse.get("structure") or {}).get("paragraphs"),
            "section_candidates": (parse.get("structure") or {}).get("sections"),
            "table_candidates": (parse.get("tables") or {}).get("count"),
            "equation_candidates": (parse.get("equations") or {}).get("count"),
            "slides": build.get("slides"),
            "qa_pass": qa.get("pass"), "qa_warn": qa.get("warn"), "qa_fail": qa.get("fail"),
        },
        "correctness": {"measured": False, "note": "correctness must be judged against actual case evidence"},
        "cost": {"model_requests": None, "elapsed_seconds": None},
    }

    compare_report = None
    if args.compare and Path(args.compare).exists():
        a = strip_timing(result)
        b = strip_timing(read_json(args.compare, {}) or {})
        compare_report = {"deterministic": a == b}
        if a != b:
            problems.append("second run differs beyond timing fields")

    report = {"status": "passed" if not problems else "failed", "problems": problems,
              "credential_scan_files": leaks, "resources": resource_report,
              "determinism": compare_report, "audit": audit}
    write_json(output / "selfcheck.json", report)
    print(json.dumps({"status": report["status"], "problems": problems}, ensure_ascii=False))
    return 0 if not problems else 1


if __name__ == "__main__":
    raise SystemExit(main())
