"""Schema-aware discovery and validation of the case output contract."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import change, read_json, write_json  # noqa: E402

CONTRACT_KEYS = (
    "output_contract", "outputContract", "output-contract",
    "result_contract", "resultContract", "expected_output", "expectedOutput",
    "output_fields", "outputFields", "deliverable_contract", "required_fields",
    "output_schema", "answer_schema",
)
SCHEMA_KEYS = {
    "$schema", "$id", "$ref", "$defs", "definitions", "type", "description",
    "title", "default", "example", "examples", "enum", "format", "required",
    "properties", "items", "additionalProperties", "allOf", "anyOf", "oneOf",
    "minimum", "maximum", "minItems", "maxItems", "pattern", "const",
}


def _type_spec(value: Any) -> dict:
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, str) and value in {"string", "integer", "number", "boolean", "array", "object", "null"}:
        return {"type": value}
    return {}


def _descriptor_specs(items: list) -> dict[str, dict]:
    specs: dict[str, dict] = {}
    for item in items:
        if isinstance(item, str):
            specs[item] = {}
        elif isinstance(item, dict):
            name = next((item.get(k) for k in ("name", "key", "field", "id")
                         if isinstance(item.get(k), str) and item.get(k)), None)
            if name:
                specs[str(name)] = _type_spec(item)
    return specs


def field_specs(contract: Any) -> dict[str, dict]:
    """Extract only declared fields; never flatten schema annotations as answers."""
    if isinstance(contract, list):
        return _descriptor_specs(contract)
    if not isinstance(contract, dict):
        return {}
    if isinstance(contract.get("schema"), (dict, list)) and not any(
            k in contract for k in ("properties", "fields", "required", "keys", "columns")):
        return field_specs(contract["schema"])
    if isinstance(contract.get("properties"), dict):
        return {str(k): _type_spec(v) for k, v in contract["properties"].items()}
    for key in ("fields", "columns"):
        if isinstance(contract.get(key), list):
            return _descriptor_specs(contract[key])
    for key in ("required", "keys"):
        if isinstance(contract.get(key), list):
            return {str(k): {} for k in contract[key] if isinstance(k, str)}
    # Compact mapping form: {"answer": "string", "page": {"type":"integer"}}.
    if contract and not (set(contract) <= SCHEMA_KEYS):
        return {str(k): _type_spec(v) for k, v in contract.items() if k not in SCHEMA_KEYS}
    return {}


def find_contract(case: dict) -> tuple[list[str], dict]:
    for key in CONTRACT_KEYS:
        value = case.get(key)
        if isinstance(value, (dict, list)) and value:
            specs = field_specs(value)
            return list(specs), {"source_key": key, "raw": value, "field_specs": specs}
    return [], {}


def not_reported(field: str) -> dict:
    return {
        "value": None,
        "state": "not_reported",
        "field": field,
        "note": "可用材料中没有可核验取值；留空而非推测填写。",
    }


def default_value(field: str, spec: dict) -> Any:
    """A typed empty value; unresolved fields are separately tracked and prevent success."""
    kind = spec.get("type")
    if isinstance(kind, list):
        kind = next((k for k in kind if k != "null"), kind[0] if kind else None)
    if kind == "string":
        return ""
    if kind == "array":
        return []
    if kind == "object":
        props = spec.get("properties")
        if isinstance(props, dict):
            return {str(k): default_value(f"{field}.{k}", _type_spec(v)) for k, v in props.items()}
        return {}
    if kind in {"integer", "number", "boolean", "null"}:
        return None
    return not_reported(field)


def _placeholder(value: Any) -> bool:
    return value is None or value == "" or (
        isinstance(value, dict) and value.get("state") == "not_reported"
    )


def ensure_contract_fields(result: dict, fields: list[str], specs: dict[str, dict] | None = None) -> dict:
    """Mirror every declared field at top level and in contract_output without type corruption."""
    specs = specs or (result.get("contract_discovery") or {}).get("field_specs") or {}
    co = result.setdefault("contract_output", {})
    unresolved = set(result.get("contract_unresolved") or [])
    for field in fields:
        spec = specs.get(field, {})
        if field not in result or result.get(field) is None:
            result[field] = default_value(field, spec)
        if field in co and not _placeholder(co[field]) and _placeholder(result.get(field)):
            result[field] = co[field]
        if field not in co or co.get(field) is None or _placeholder(co[field]):
            co[field] = result[field]
        if _placeholder(result.get(field)) and _placeholder(co.get(field)):
            unresolved.add(field)
        else:
            unresolved.discard(field)
    result["contract_unresolved"] = sorted(unresolved)
    return result


def _matches_type(value: Any, kind: Any) -> bool:
    if not kind or value is None:
        return True
    if isinstance(kind, list):
        return any(_matches_type(value, k) for k in kind)
    if kind == "string":
        return isinstance(value, str)
    if kind == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "array":
        return isinstance(value, list)
    if kind == "object":
        return isinstance(value, dict)
    if kind == "null":
        return value is None
    return True


def validate_contract(result: dict) -> list[dict]:
    issues: list[dict] = []
    fields = result.get("contract_fields") or []
    specs = (result.get("contract_discovery") or {}).get("field_specs") or {}
    co = result.get("contract_output")
    if not isinstance(co, dict):
        return [{"field": "contract_output", "issue": "not_an_object"}]
    for field in fields:
        if field not in result or field not in co:
            issues.append({"field": field, "issue": "missing_top_level_or_contract_output"})
            continue
        kind = specs.get(field, {}).get("type")
        if not _matches_type(result[field], kind):
            issues.append({"field": field, "location": "top_level", "issue": "type_mismatch", "expected": kind})
        if not _matches_type(co[field], kind):
            issues.append({"field": field, "location": "contract_output", "issue": "type_mismatch", "expected": kind})
    return issues


def initial_result(case: dict, fields: list[str], specs: dict[str, dict] | None = None) -> dict:
    case_id = case.get("case_id") or case.get("id") or case.get("caseId")
    result = {
        "case_id": case_id,
        "status": "partial",
        "status_reason": "result skeleton created before parsing; awaiting evidence and task answer",
        "result": {},
        "evidence": [],
        "sources": [],
        "uncertainty": [],
        "changes": [change("init_result", "Created result skeleton from /input/case.json.")],
        "notes": [],
        "contract_fields": fields,
        "contract_discovery": {"field_specs": specs or {}},
        "contract_unresolved": list(fields),
    }
    return ensure_contract_fields(result, fields, specs)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--case", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    case = read_json(args.case, {}) or {}
    fields, raw = find_contract(case)
    result = initial_result(case, fields, raw.get("field_specs"))
    result["contract_discovery"] = raw
    result = ensure_contract_fields(result, fields, raw.get("field_specs"))
    write_json(args.out, result)
    print(json.dumps({"contract_fields": fields, "out": args.out}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
