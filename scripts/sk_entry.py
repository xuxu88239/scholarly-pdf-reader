"""Deterministic parse-first entry point; task answers are finalized separately.

The default path performs input discovery, PDF parsing, artifact export and an
honest partial result. It never replaces the Agent's task answer with a summary
and never builds a PPT unless explicitly requested through the separate scripts.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import change, read_json, read_jsonl, sha256_file, write_json  # noqa: E402
from contract import ensure_contract_fields, find_contract, initial_result  # noqa: E402

PDF_KEYS = {"pdf", "paper", "paper_path", "document", "material", "input_pdf", "reference_pdf"}
PARSE_TEXT_ARTIFACTS = (
    "blocks.jsonl", "evidence-index.jsonl", "document.md", "structured.md",
    "paragraphs.json", "sections.json", "tables.json", "tables.md",
    "equations.json", "figures.json", "paper-figures.json", "parse_report.json",
)


def run(script: Path, args: list[str], timeout: int = 320) -> tuple[int, str]:
    cmd = [sys.executable, str(script)] + args
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout)
        message = "\n".join(x for x in (proc.stdout.strip(), proc.stderr.strip()) if x)
        return proc.returncode, message[-4000:]
    except subprocess.TimeoutExpired:
        return 124, f"TimeoutExpired after {timeout}s: {script.name}"
    except Exception as exc:
        return 2, f"{type(exc).__name__}: {str(exc)[:500]}"


def _declared_pdf_values(node: object, depth: int = 0) -> list[str]:
    if depth > 6:
        return []
    found: list[str] = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key in PDF_KEYS and isinstance(value, str) and value:
                found.append(value)
            elif isinstance(value, (dict, list)):
                found.extend(_declared_pdf_values(value, depth + 1))
    elif isinstance(node, list):
        for value in node:
            if isinstance(value, (dict, list)):
                found.extend(_declared_pdf_values(value, depth + 1))
    return found


def find_pdf(input_dir: Path, case: dict) -> tuple[Path | None, list[dict]]:
    """Resolve declared PDFs inside /input; report missing and ambiguous inputs."""
    problems: list[dict] = []
    root = input_dir.resolve()
    for raw in _declared_pdf_values(case):
        candidate = Path(raw)
        if not candidate.is_absolute():
            candidate = input_dir / candidate
        try:
            resolved = candidate.resolve()
            resolved.relative_to(root)
        except (OSError, ValueError):
            problems.append({"kind": "material_path_invalid", "item": raw,
                             "detail": "declared PDF is outside /input or cannot be resolved"})
            continue
        if resolved.is_file() and resolved.suffix.lower() == ".pdf":
            return resolved, problems
        problems.append({"kind": "material_missing", "item": raw,
                         "detail": "declared PDF does not exist as a file"})
    preferred = input_dir / "reference" / "paper.pdf"
    if preferred.is_file():
        return preferred.resolve(), problems
    found = sorted(p.resolve() for p in input_dir.rglob("*")
                   if p.is_file() and p.suffix.lower() == ".pdf")
    if len(found) == 1:
        return found[0], problems
    if len(found) > 1:
        problems.append({"kind": "material_ambiguous", "item": "pdf",
                         "detail": "multiple PDFs found; first lexical path used",
                         "candidates": [str(p.relative_to(root)) for p in found],
                         "resolution": "declare the intended PDF in case.json for deterministic selection"})
        return found[0], problems
    return None, problems


def export_parse_artifacts(work: Path, output: Path) -> list[str]:
    target = output / "parsed"
    target.mkdir(parents=True, exist_ok=True)
    exported: list[str] = []
    for name in PARSE_TEXT_ARTIFACTS:
        source = work / name
        if source.is_file():
            shutil.copy2(source, target / name)
            exported.append(f"parsed/{name}")
    for name in ("figures", "previews"):
        source = work / name
        if source.is_dir():
            shutil.copytree(source, target / name, dirs_exist_ok=True)
            exported.append(f"parsed/{name}/")
    return exported


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--skill-dir", required=True)
    ap.add_argument("--input", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--output", required=True)
    args = ap.parse_args()
    skill, inp, work, output = (Path(args.skill_dir), Path(args.input),
                                Path(args.work), Path(args.output))
    work.mkdir(parents=True, exist_ok=True)
    output.mkdir(parents=True, exist_ok=True)
    scripts = skill / "scripts"

    try:
        with open(inp / "case.json", "r", encoding="utf-8-sig") as handle:
            case = json.load(handle)
        if not isinstance(case, dict):
            raise ValueError("case.json root is not an object")
    except Exception as exc:
        result = initial_result({}, [], {})
        result["status"] = "failure"
        result["status_reason"] = "case.json missing, unreadable or invalid"
        result["uncertainty"].append({"kind": "input_contract_unreadable", "item": "case.json",
                                      "detail": f"{type(exc).__name__}: {str(exc)[:500]}"})
        write_json(output / "result.json", result)
        print(json.dumps({"status": "failure", "reason": "invalid_case_json"}, ensure_ascii=False))
        return 2

    fields, raw_contract = find_contract(case)
    result = initial_result(case, fields, raw_contract.get("field_specs"))
    result["contract_discovery"] = raw_contract
    result = ensure_contract_fields(result, fields, raw_contract.get("field_specs"))
    write_json(output / "result.json", result)  # early, before optional task I/O
    try:
        task_text = (inp / "task.md").read_text(encoding="utf-8-sig") if (inp / "task.md").is_file() else ""
    except Exception as exc:
        task_text = ""
        result["uncertainty"].append({"kind": "task_unreadable", "item": "task.md",
                                      "detail": f"{type(exc).__name__}: {str(exc)[:500]}"})
    (work / "task.md").write_text(task_text, encoding="utf-8")
    write_json(output / "result.json", result)

    pdf, discovery_problems = find_pdf(inp, case)
    result["uncertainty"].extend(discovery_problems)
    if pdf is None:
        result["status"] = "failure"
        result["status_reason"] = "no usable PDF found under /input"
        result["uncertainty"].append({"kind": "material_missing", "item": "pdf",
                                      "detail": "no readable PDF path declared or discovered in /input"})
        result["changes"].append(change("entry", "Stopped: no PDF input."))
        write_json(output / "result.json", ensure_contract_fields(result, fields))
        print(json.dumps({"status": "failure", "reason": "pdf_missing"}, ensure_ascii=False))
        return 2

    old_report = work / "parse_report.json"
    if old_report.exists():
        old_report.unlink()
    rc, msg = run(scripts / "parse_pdf.py", ["--pdf", str(pdf), "--work", str(work),
                                             "--ocr-global-timeout", "120"], timeout=180)
    parse = read_json(work / "parse_report.json", {}) or {}
    result["sources"].append({"kind": "pdf", "name": pdf.name, "sha256": sha256_file(pdf),
                              "pages": parse.get("pdf_pages")})
    result["changes"].append(change("parse_pdf", msg[:500] or f"parse rc={rc}"))
    if rc != 0 and not parse:
        result["status"] = "failure"
        result["status_reason"] = "PDF parser exited without a fresh parse_report.json"
        result["uncertainty"].append({"kind": "extraction_failed", "item": pdf.name,
                                      "detail": msg or f"parser exit {rc}; no parse report",
                                      "resolution": "no extracted content claimed"})
        write_json(output / "result.json", ensure_contract_fields(result, fields))
        print(json.dumps({"status": "failure", "reason": "parse_crashed"}, ensure_ascii=False))
        return 2
    if parse.get("status") == "failure":
        result["status"] = "failure"
        result["status_reason"] = f"PDF parsing failed ({parse.get('reason') or 'unknown'})"
        result["uncertainty"].extend(parse.get("uncertainty") or [])
        write_json(output / "result.json", ensure_contract_fields(result, fields))
        print(json.dumps({"status": "failure", "reason": "parse_failed"}, ensure_ascii=False))
        return 2

    result["uncertainty"].extend(parse.get("uncertainty") or [])
    result["artifacts"] = export_parse_artifacts(work, output)
    blocks = read_jsonl(work / "blocks.jsonl")
    first_body = next((b for b in blocks if b.get("role") == "body"), None)
    summary = {
        "paper_first_body_line": first_body.get("text") if first_body else None,
        "body_blocks": sum(1 for b in blocks if b.get("role") == "body"),
        "tables": parse.get("tables", {}).get("count"),
        "figure_captions": parse.get("figures", {}).get("figure_captions"),
        "equations": parse.get("equations", {}).get("count"),
        "paragraph_candidates": parse.get("structure", {}).get("paragraphs"),
        "section_candidates": parse.get("structure", {}).get("sections"),
        "note": "自动解析摘要，不是题目答案；Agent 须按 task.md 作答并用 finalize.py 校验。",
    }
    result["result"] = summary
    result["status"] = "partial"
    result["status_reason"] = "deterministic parsing finished; task-specific answer and evidence verification pending"
    result["changes"].append(change("entry", "Parse-first baseline complete; no PPT built and no task answer invented."))
    result = ensure_contract_fields(result, fields, raw_contract.get("field_specs"))
    write_json(output / "result.json", result)
    run(scripts / "qa_gate.py", ["--work", str(work), "--output", str(output),
                                 "--input", str(inp), "--profile", "parse"], timeout=60)
    qa = read_json(output / "qa_report.json", {}) or {}
    print(json.dumps({"status": "partial", "pdf": pdf.name, "blocks": len(blocks),
                      "qa_fail": qa.get("fail"), "qa_warn": qa.get("warn")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
