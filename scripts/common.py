"""Shared deterministic, offline helpers for paper-evidence-deck."""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import re
import unicodedata
from pathlib import Path
from typing import Any, Iterable

LIGATURES = {
    "\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi",
    "\ufb04": "ffl", "\ufb05": "st", "\ufb06": "st",
}
PLACEHOLDER_PATTERNS = [
    "lorem", "ipsum", "todo", "xxx", "待补充", "此处", "占位", "{{", "}}", "[insert",
]
BANNED_PHRASES = [
    "一句话总结", "值得注意的是", "综上所述", "极大地", "显著提升",
    "具有重要意义", "众所周知",
]
GENERIC_TITLES = {
    "研究背景", "背景", "方法", "结果", "结论", "讨论", "引言", "摘要",
    "introduction", "methods", "results", "discussion", "conclusion", "background",
}


def utc_now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def change(action: str, detail: str) -> dict:
    return {"at": utc_now(), "action": action, "detail": detail}


def ensure_dir(path: str | Path) -> Path:
    p = Path(path)
    p.mkdir(parents=True, exist_ok=True)
    return p


def read_json(path: str | Path, default: Any = None) -> Any:
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, UnicodeError, json.JSONDecodeError):
        return default


def _atomic_text(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    return path


def write_json(path: str | Path, obj: Any) -> Path:
    return _atomic_text(Path(path), json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


def read_jsonl(path: str | Path) -> list[dict]:
    out: list[dict] = []
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        value = json.loads(line)
                        if isinstance(value, dict):
                            out.append(value)
                    except json.JSONDecodeError:
                        continue
    except FileNotFoundError:
        pass
    return out


def write_jsonl(path: str | Path, rows: Iterable[dict]) -> Path:
    text = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
    return _atomic_text(Path(path), text)


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _expand_ligatures(text: str) -> str:
    for key, value in LIGATURES.items():
        text = text.replace(key, value)
    return text


def normalise_text(text: str) -> str:
    """Safe quote matching: NFC, ligature expansion and whitespace removal only.

    Decimal points, range dashes, signs and every other semantic character remain.
    """
    text = unicodedata.normalize("NFC", text or "")
    return re.sub(r"\s+", "", _expand_ligatures(text))


def normalise_with_map(text: str) -> tuple[str, list[int]]:
    """Return safe normalised text and a normalized-index to original-index map.

    Combining marks are grouped with their base character so NFC composition does
    not shift later offsets. Ligature expansions map to their original character.
    """
    chars: list[str] = []
    index_map: list[int] = []
    text = text or ""
    idx = 0
    while idx < len(text):
        end = idx + 1
        while end < len(text) and unicodedata.combining(text[end]):
            end += 1
        cluster = unicodedata.normalize("NFC", text[idx:end])
        if not cluster.isspace():
            for char in cluster:
                expanded = LIGATURES.get(char, char)
                chars.append(expanded)
                index_map.extend([idx] * len(expanded))
        idx = end
    return "".join(chars), index_map


def clean_extraction(text: str) -> str:
    """Expand ligatures at extraction time; keep replacement chars untouched."""
    return _expand_ligatures(text)


def bbox_valid(bbox: Any) -> bool:
    return (
        isinstance(bbox, (list, tuple))
        and len(bbox) == 4
        and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in bbox)
        and bbox[2] >= bbox[0]
        and bbox[3] >= bbox[1]
    )


def is_placeholder(text: str) -> bool:
    low = (text or "").lower()
    return any(p.lower() in low for p in PLACEHOLDER_PATTERNS)


def is_generic_title(text: str) -> bool:
    t = re.sub(r"\s+", "", (text or "").lower())
    return len(t) < 10 or t in GENERIC_TITLES


def is_banned_phrase(text: str) -> bool:
    return any(p in (text or "") for p in BANNED_PHRASES)
