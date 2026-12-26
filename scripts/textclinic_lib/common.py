"""Shared, dependency-free helpers."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sys
from pathlib import Path
from typing import Any, Iterable


SCHEMA_VERSION = "figure-text-clinic/v1"


def die(message: str, code: int = 2) -> None:
    print(f"error: {message}", file=sys.stderr)
    raise SystemExit(code)


def ensure_dir(path: str | os.PathLike[str]) -> Path:
    p = Path(path)
    p.mkdir(parents=True, exist_ok=True)
    return p


def load_json(path: str | os.PathLike[str]) -> Any:
    with open(path, "r", encoding="utf-8-sig") as f:
        return json.load(f)


def _finite(value: Any) -> Any:
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return value
    if isinstance(value, dict):
        return {str(k): _finite(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_finite(v) for v in value]
    if hasattr(value, "item"):
        try:
            return _finite(value.item())
        except Exception:
            return value
    return value


def save_json(path: str | os.PathLike[str], value: Any) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(_finite(value), f, ensure_ascii=False, indent=2, allow_nan=False)
        f.write("\n")
    os.replace(tmp, p)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str | os.PathLike[str]) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def first_present(mapping: dict[str, Any], names: Iterable[str], default: Any = None) -> Any:
    for name in names:
        if name in mapping and mapping[name] is not None:
            return mapping[name]
    return default


def as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def clamp_int(value: Any, low: int, high: int, default: int = 0) -> int:
    try:
        out = int(round(float(value)))
    except (TypeError, ValueError, OverflowError):
        out = default
    return max(low, min(high, out))


def normalize_box(value: Any, width: int, height: int) -> tuple[int, int, int, int] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    try:
        vals = [float(v) for v in value]
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(v) for v in vals):
        return None
    if max(abs(v) for v in vals) <= 1.00001 and not all(float(v).is_integer() and v in (0.0, 1.0) for v in vals):
        vals = [vals[0] * width, vals[1] * height, vals[2] * width, vals[3] * height]
    x0, y0, x1, y1 = vals
    if x1 < x0:
        x0, x1 = x1, x0
    if y1 < y0:
        y0, y1 = y1, y0
    out = (
        clamp_int(x0, 0, width - 1),
        clamp_int(y0, 0, height - 1),
        clamp_int(x1, 0, width),
        clamp_int(y1, 0, height),
    )
    if out[2] - out[0] < 1 or out[3] - out[1] < 1:
        return None
    return out


def union_box(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def han_count(text: str) -> int:
    return len(re.findall(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]", text))


def latin_count(text: str) -> int:
    return len(re.findall(r"[A-Za-z\u00c0-\u024f]", text))


def normalize_language(value: Any) -> str:
    if isinstance(value, dict):
        value = first_present(value, ["code", "value", "target", "name", "language"])
    raw = as_text(value).strip().lower().replace("_", "-")
    if raw in {"zh", "zh-cn", "zh-hans", "cn", "chinese", "中文", "汉语", "简体中文", "chinese-only"}:
        return "zh"
    if raw in {"en", "en-us", "en-gb", "english", "英文", "英语", "english-only"}:
        return "en"
    if raw in {"bilingual", "bi", "zh-en", "en-zh", "zh/en", "中英双语", "双语", "中英"} or "bilingual" in raw:
        return "bilingual"
    if raw in {"auto", "original", "preserve", "preserve-original", "keep", "keep-original", "原语言", "保持原样"}:
        return "auto"
    return raw or "auto"


def lang_from_case(case: dict[str, Any], task_text: str = "") -> str:
    candidates: list[Any] = []
    for key in ("target_language", "target_lang", "output_language", "language", "language_mode", "lang"):
        if key in case:
            candidates.append(case[key])
    for key in ("output_contract", "request", "task", "input", "settings", "requirements"):
        obj = case.get(key)
        if isinstance(obj, dict):
            for name in ("target_language", "target_lang", "output_language", "language", "language_mode", "lang"):
                if name in obj:
                    candidates.append(obj[name])
    for candidate in candidates:
        lang = normalize_language(candidate)
        if lang in {"zh", "en", "bilingual"}:
            return lang
    low = task_text.lower()
    if any(x in low for x in ("中英双语", "双语版本", "中英对照", "bilingual")):
        return "bilingual"
    if "仅输出中文" in task_text or "只输出中文" in task_text or "target language: zh" in low:
        return "zh"
    if "保持英文" in task_text or "英文图稿" in task_text or "target language: en" in low:
        return "en"
    return "auto"


def canonical_text(text: str, lines: list[str]) -> bool:
    """True when visible lines preserve every non-layout character.

    Forced newlines disappear from the comparison. Soft wraps replace one
    whitespace run only; no non-whitespace character or punctuation is ignored.
    """
    expected = text.replace("\r\n", "\n").replace("\r", "\n")
    if "\n" in expected:
        return "".join(lines) == expected.replace("\n", "")
    if not lines:
        return text == ""
    joined = "".join(lines)
    if joined == expected:
        return True
    return re.sub(r"[ \t]+", " ", " ".join(lines)).strip() == re.sub(r"[ \t]+", " ", expected).strip()


def find_case_file(root: Path, value: Any, fallback_names: Iterable[str]) -> Path | None:
    names: list[str] = []
    if isinstance(value, str) and value:
        names.append(value)
    elif isinstance(value, list):
        names.extend(str(v) for v in value if isinstance(v, str))
    names.extend(fallback_names)
    for name in names:
        p = Path(name)
        probes = [p] if p.is_absolute() else [root / p, root.parent / p]
        for q in probes:
            if q.is_file():
                return q.resolve()
    return None
