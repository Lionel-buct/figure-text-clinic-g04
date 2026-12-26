"""Pillow-based deterministic label surgery, OCR-assisted location, and pixel audit."""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import math
import os
import platform
import re
import shutil
import statistics
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageColor, ImageDraw, ImageFont

from . import __version__
from .common import (
    SCHEMA_VERSION, as_text, canonical_text, clamp_int, ensure_dir, first_present,
    han_count, lang_from_case, latin_count, load_json, normalize_box, normalize_language,
    save_json, sha256_bytes, sha256_file, union_box,
)
from .contract import contract_mapping, mirror_contract, path_for_key, resolve_output_path
from .fonts import Face, FontManager
from .layout import LayoutResult, TextLayoutEngine, parse_color


BOX_ALIASES = ("bbox", "box", "bounds", "region", "label_bbox", "text_bbox")
TEXT_KEYS = ("new_text", "corrected_text", "target_text", "text", "replacement", "target")
OLD_KEYS = ("old_text", "original_text", "source_text", "current_text")
ROLE_HINTS = ("style", "font_role", "role", "font_style")


def _rgb_distance(a: tuple[int, int, int], b: tuple[int, int, int]) -> float:
    return math.sqrt(sum((float(a[i]) - float(b[i])) ** 2 for i in range(3)))


def _median_rgb(values: list[tuple[int, int, int]]) -> tuple[int, int, int]:
    return tuple(int(round(statistics.median(v[i] for v in values))) for i in range(3))  # type: ignore[return-value]


def sample_background(image: Image.Image, bbox: tuple[int, int, int, int], margin: int = 5) -> tuple[int, int, int]:
    w, h = image.size
    x0, y0, x1, y1 = bbox
    ex0, ey0, ex1, ey1 = max(0, x0 - margin), max(0, y0 - margin), min(w, x1 + margin), min(h, y1 + margin)
    pix = image.load()
    ring: list[tuple[int, int, int]] = []
    for y in range(ey0, ey1):
        for x in range(ex0, ex1):
            if x0 <= x < x1 and y0 <= y < y1:
                continue
            # Prefer a narrow ring immediately around the ink, not distant graphics.
            dx = max(x0 - x, x - (x1 - 1), 0)
            dy = max(y0 - y, y - (y1 - 1), 0)
            if max(dx, dy) <= margin:
                p = pix[x, y]
                ring.append((int(p[0]), int(p[1]), int(p[2])))
    if not ring:
        return (255, 255, 255)
    buckets: dict[tuple[int, int, int], list[tuple[int, int, int]]] = {}
    for p in ring:
        key = (p[0] // 8, p[1] // 8, p[2] // 8)
        buckets.setdefault(key, []).append(p)
    best = max(buckets.values(), key=lambda vals: (len(vals), -sum(_rgb_distance(vals[0], (128, 128, 128)) for _ in [0])))
    return _median_rgb(best)


def sample_text_color(image: Image.Image, bbox: tuple[int, int, int, int], bg: tuple[int, int, int]) -> tuple[int, int, int]:
    pix = image.load()
    colors: list[tuple[tuple[int, int, int], float]] = []
    max_dist = 0.0
    for y in range(bbox[1], bbox[3]):
        for x in range(bbox[0], bbox[2]):
            p = pix[x, y]
            rgb = (int(p[0]), int(p[1]), int(p[2]))
            d = _rgb_distance(rgb, bg)
            max_dist = max(max_dist, d)
            colors.append((rgb, d))
    threshold = max(35.0, max_dist * 0.52)
    core = [rgb for rgb, d in colors if d >= threshold]
    if not core:
        luminance = 0.2126 * bg[0] + 0.7152 * bg[1] + 0.0722 * bg[2]
        return (18, 22, 28) if luminance > 150 else (245, 247, 250)
    buckets: dict[tuple[int, int, int], list[tuple[int, int, int]]] = {}
    for rgb in core:
        key = (rgb[0] // 16, rgb[1] // 16, rgb[2] // 16)
        buckets.setdefault(key, []).append(rgb)
    best = max(buckets.values(), key=len)
    return _median_rgb(best)


def infer_draw_box(image: Image.Image, bbox: tuple[int, int, int, int], bg: tuple[int, int, int], tolerance: float) -> tuple[int, int, int, int]:
    w, h = image.size
    pix = image.load()
    x0, y0, x1, y1 = bbox

    def close(x: int, y: int) -> bool:
        p = pix[x, y]
        return _rgb_distance((int(p[0]), int(p[1]), int(p[2])), bg) <= tolerance

    left = x0
    while left > 0 and all(close(left - 1, y) for y in range(y0, y1)):
        left -= 1
    right = x1
    while right < w and all(close(right, y) for y in range(y0, y1)):
        right += 1
    top = y0
    while top > 0 and all(close(x, top - 1) for x in range(left, right)):
        top -= 1
    bottom = y1
    while bottom < h and all(close(x, bottom) for x in range(left, right)):
        bottom += 1
    return (left, top, right, bottom)


def expand_box(bbox: tuple[int, int, int, int], pad: int, w: int, h: int) -> tuple[int, int, int, int]:
    return (max(0, bbox[0] - pad), max(0, bbox[1] - pad), min(w, bbox[2] + pad), min(h, bbox[3] + pad))


def rebuild_background(image: Image.Image, erase_box: tuple[int, int, int, int], mode: str, color: tuple[int, int, int]) -> Image.Image:
    x0, y0, x1, y1 = erase_box
    bw, bh = x1 - x0, y1 - y0
    if mode == "horizontal":
        src = image.load()
        patch = Image.new("RGB", (bw, bh))
        dst = patch.load()

        def side_color(y: int, start: int, step: int) -> tuple[int, int, int]:
            vals: list[tuple[int, int, int]] = []
            for k in range(3):
                x = start + step * k
                if 0 <= x < image.width:
                    p = src[x, y]
                    vals.append((int(p[0]), int(p[1]), int(p[2])))
            if not vals:
                return color
            return _median_rgb(vals)

        for y in range(y0, y1):
            lc = side_color(y, x0 - 1, -1)
            rc = side_color(y, x1, 1)
            for i in range(bw):
                t = i / max(1, bw - 1)
                dst[i, y - y0] = tuple(int(round(lc[c] * (1.0 - t) + rc[c] * t)) for c in range(3))
        return patch
    if mode == "vertical":
        src = image.load()
        patch = Image.new("RGB", (bw, bh))
        dst = patch.load()

        def side_color(x: int, start: int, step: int) -> tuple[int, int, int]:
            vals: list[tuple[int, int, int]] = []
            for k in range(3):
                y = start + step * k
                if 0 <= y < image.height:
                    p = src[x, y]
                    vals.append((int(p[0]), int(p[1]), int(p[2])))
            if not vals:
                return color
            return _median_rgb(vals)

        for x in range(x0, x1):
            tc = side_color(x, y0 - 1, -1)
            bc = side_color(x, y1, 1)
            for j in range(bh):
                t = j / max(1, bh - 1)
                dst[x - x0, j] = tuple(int(round(tc[c] * (1.0 - t) + bc[c] * t)) for c in range(3))
        return patch
    return Image.new("RGB", (bw, bh), color)


def _find_ocr_box(work: Path, scan_id: str, original: Path) -> tuple[int, int, int, int] | None:
    candidates = [work / "ocr_scan.json"]
    for p in candidates:
        if not p.is_file():
            continue
        try:
            data = load_json(p)
        except Exception:
            continue
        for group in ("words", "lines"):
            for item in data.get(group, []) or []:
                if str(item.get("id", "")).lower() == scan_id.lower() or str(item.get("scan_id", "")).lower() == scan_id.lower():
                    b = item.get("bbox")
                    if isinstance(b, list) and len(b) == 4:
                        try:
                            return (int(b[0]), int(b[1]), int(b[2]), int(b[3]))
                        except Exception:
                            pass
    return None


def _font_files_for_edit(fm: FontManager, edit: dict[str, Any], role: str, bold: bool, italic: bool) -> tuple[Face | None, Face | None]:
    explicit = None
    explicit_cjk = None
    for key in ("font_file", "latin_font_file", "font_path"):
        if edit.get(key):
            explicit = fm.face_from_file(str(edit[key]), role, bold, italic, cjk=False)
            if explicit:
                break
    for key in ("cjk_font_file", "cjk_font_path"):
        if edit.get(key):
            explicit_cjk = fm.face_from_file(str(edit[key]), role, bold, italic, cjk=True)
            if explicit_cjk:
                break
    return explicit, explicit_cjk


def normalize_plan(plan: dict[str, Any], image: Image.Image, work: Path, fm: FontManager) -> tuple[dict[str, Any], list[str]]:
    w, h = image.size
    issues: list[str] = []
    raw_edits = first_present(plan, ["edits", "labels", "patches", "operations"], [])
    if not isinstance(raw_edits, list):
        raise ValueError("plan.edits must be a list")
    defaults = plan.get("defaults") if isinstance(plan.get("defaults"), dict) else {}
    out: list[dict[str, Any]] = []
    claimed: list[tuple[int, int, int, int, str]] = []
    for idx, raw in enumerate(raw_edits):
        if not isinstance(raw, dict):
            issues.append(f"edit[{idx}] is not an object")
            continue
        e = dict(defaults)
        e.update(raw)
        eid = as_text(first_present(e, ["id", "label_id", "name"], f"E{idx + 1:02d}"))
        action = as_text(first_present(e, ["action", "operation", "op"], "replace")).strip().lower()
        old_text = as_text(first_present(e, OLD_KEYS, ""))
        new_raw = first_present(e, TEXT_KEYS, "")
        new_text = as_text(new_raw)
        if action in {"remove", "erase", "delete", "deletion", "remove_label"}:
            action = "delete"
        if action == "replace" and new_text == "":
            action = "delete"
            action = "delete"
            new_text = ""
        if action not in {"replace", "delete", "keep"}:
            issues.append(f"{eid}: unsupported action {action!r}")
        bbox = None
        for key in BOX_ALIASES:
            bbox = normalize_box(e.get(key), w, h)
            if bbox:
                break
        if bbox is None and e.get("scan_id") is not None:
            bbox = _find_ocr_box(work, as_text(e.get("scan_id")), None)
            if bbox:
                bbox = normalize_box(bbox, w, h)
        if bbox is None:
            issues.append(f"{eid}: missing or invalid bbox/scan_id")
            continue
        bg = sample_background(image, bbox)
        tolerance = float(e.get("background_tolerance", 22) or 22)
        bg_mode = as_text(e.get("background", "auto")).strip().lower() or "auto"
        if bg_mode in {"solid", "sample", "sampled", "background"}:
            bg_mode = "auto"
        if bg_mode not in {"auto", "horizontal", "vertical"}:
            try:
                parsed_bg = parse_color(bg_mode, bg)
                bg_mode = "solid"
            except Exception:
                issues.append(f"{eid}: invalid background {bg_mode!r}; using sampled auto")
                bg_mode = "auto"
                parsed_bg = bg
        else:
            parsed_bg = bg
        draw_box = None
        for key in ("draw_box", "allowed_box", "layout_box", "available_box", "target_box"):
            draw_box = normalize_box(e.get(key), w, h)
            if draw_box:
                break
        if draw_box is None:
            draw_box = infer_draw_box(image, bbox, bg, tolerance)
        erase_pad = clamp_int(e.get("erase_pad", 0), 0, 24, 0)
        erase_box = expand_box(bbox, erase_pad, w, h)
        old_h = max(1, bbox[3] - bbox[1])
        old_w = max(1, bbox[2] - bbox[0])
        role = as_text(e.get("style", e.get("font_role", e.get("role", "sans")))).lower()
        fam_text = as_text(e.get("font_family", "")).lower()
        if role not in {"sans", "serif", "mono"}:
            role = "sans"
        if "font_family" in e and fam_text:
            if any(x in fam_text for x in ("times", "serif", "georgia", "cambria", "song", "宋")):
                role = "serif"
            elif any(x in fam_text for x in ("mono", "consolas", "courier", "code")):
                role = "mono"
            elif any(x in fam_text for x in ("sans", "arial", "helvetica", "yahei", "黑", "noto")):
                role = "sans"
        weight = as_text(e.get("weight", "")).lower()
        bold_val = first_present(e, ["bold", "is_bold"], None)
        bold = bool(bold_val) if isinstance(bold_val, bool) else weight in {"bold", "semibold", "heavy", "700", "800", "900"}
        italic_val = first_present(e, ["italic", "is_italic"], None)
        italic = bool(italic_val) if isinstance(italic_val, bool) else weight in {"italic", "oblique"} or as_text(e.get("font_style", "")).lower() in {"italic", "oblique"}
        try:
            requested = int(round(float(e.get("font_size", e.get("font_size_px", round(old_h * 1.22))))))
        except Exception:
            requested = int(round(old_h * 1.22))
        requested = max(4, requested)
        min_scale = float(e.get("min_scale", 0.62) or 0.62)
        try:
            min_px = int(round(float(e.get("min_font_size", e.get("min_font_size_px", max(8, requested * min_scale))))))
        except Exception:
            min_px = max(8, int(round(requested * min_scale)))
        min_px = max(4, min(min_px, requested))
        if "max_lines" in e:
            max_lines = clamp_int(e.get("max_lines"), 1, 8, 1)
        else:
            old_len = max(1, len(old_text.strip()))
            new_len = len(new_text.replace("\n", ""))
            max_lines = 3 if (new_len > old_len * 1.35 or "\n" in new_text) else 1
        forced_key = first_present(e, ["forced_lines", "lines"], None)
        forced = None
        if isinstance(forced_key, (list, str)):
            forced = forced_key.splitlines() if isinstance(forced_key, str) else [as_text(x) for x in forced_key]
            check_text = new_text.replace("\r\n", "\n").replace("\r", "\n")
            if forced is not None and "".join(forced) != check_text.replace("\n", ""):
                issues.append(f"{eid}: forced_lines do not preserve the exact new_text")
            max_lines = max(max_lines, len(forced or []))
        if "\n" in new_text or "\r" in new_text:
            max_lines = max(max_lines, len(new_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")))
        pad_default = max(2, int(round(old_h * 0.06)))
        padding = clamp_int(e.get("padding_px", pad_default), 0, 128, pad_default)
        avail_w = max(1, (draw_box[2] - draw_box[0]) - 2 * padding)
        avail_h = max(1, (draw_box[3] - draw_box[1]) - 2 * padding)
        if e.get("max_width") is not None:
            avail_w = min(avail_w, clamp_int(e.get("max_width"), 1, w, avail_w))
        if e.get("max_height") is not None:
            avail_h = min(avail_h, clamp_int(e.get("max_height"), 1, h, avail_h))
        line_gap_ratio = max(0.0, min(2.0, float(e.get("line_gap_ratio", 0.20) if e.get("line_gap_ratio") is not None else 0.20)))
        gap_px_val = e.get("line_gap_px")
        gap_px = clamp_int(gap_px_val, 0, 512, 0) if gap_px_val is not None else None
        align = as_text(e.get("align", "center")).lower()
        if align not in {"center", "left", "right"}:
            align = "center"
        color_mode = first_present(e, ["color", "text_color", "font_color"], "auto")
        if isinstance(color_mode, str) and color_mode.strip().lower() == "auto":
            text_color = sample_text_color(image, bbox, bg)
        else:
            try:
                text_color = parse_color(color_mode)
            except Exception:
                issues.append(f"{eid}: invalid text color {color_mode!r}; sampled from source ink")
                text_color = sample_text_color(image, bbox, bg)
        explicit, explicit_cjk = _font_files_for_edit(fm, e, role, bold, italic)
        # Detect overlap among labels that actually claim a region.
        for ox0, oy0, ox1, oy1, oid in claimed:
            if action != "keep" and max(bbox[0], ox0) < min(bbox[2], ox1) and max(bbox[1], oy0) < min(bbox[3], oy1):
                issues.append(f"{eid}: target bbox overlaps {oid}; combine or separate the label regions before apply")
        if action != "keep":
            claimed.append((bbox[0], bbox[1], bbox[2], bbox[3], eid))
        out.append({
            "id": eid, "action": action, "old_text": old_text, "new_text": new_text,
            "bbox": bbox, "draw_box": draw_box, "erase_box": erase_box,
            "background_mode": bg_mode, "background_color": parsed_bg,
            "sampled_background": bg, "color": text_color, "role": role,
            "bold": bold, "italic": italic, "explicit_face": explicit, "explicit_cjk_face": explicit_cjk,
            "requested_px": requested, "min_px": min_px, "max_lines": max_lines,
            "forced_lines": forced, "max_width": avail_w, "max_height": avail_h,
            "gap_ratio": line_gap_ratio, "gap_px": gap_px, "align": align, "padding": padding,
            "notes": as_text(e.get("notes", "")), "term_source": e.get("term_source"),
            "needs_confirmation": bool(e.get("needs_confirmation", False)),
            "_raw": e,
        })
    meta = {
        "case_id": as_text(first_present(plan, ["case_id", "id"], "")),
        "target_language": normalize_language(first_present(plan, ["target_language", "language", "language_mode"], "auto")),
        "untouched": plan.get("untouched", plan.get("untouched_labels", [])) or [],
        "untranslated": plan.get("untranslated", []) or [],
    }
    return {"meta": meta, "edits": out}, issues


def inspect_runtime(input_dir: Path, work: Path) -> dict[str, Any]:
    input_dir = input_dir.resolve()
    ensure_dir(work)
    files: list[dict[str, Any]] = []
    for p in sorted(input_dir.rglob("*")):
        if not p.is_file():
            continue
        rel = str(p.relative_to(input_dir))
        item: dict[str, Any] = {"path": str(p), "relative": rel, "bytes": p.stat().st_size, "sha256": sha256_file(p)}
        if p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".bmp"}:
            try:
                with Image.open(p) as im:
                    im.load()
                    item["image"] = {"format": im.format, "mode": im.mode, "width": im.width, "height": im.height, "frames": getattr(im, "n_frames", 1)}
            except Exception as exc:
                item["image_error"] = str(exc)
        files.append(item)
    case_path = input_dir / "case.json"
    case = load_json(case_path) if case_path.is_file() else {}
    task_name = as_text(first_present(case, ["task_file", "task_md", "task"], "task.md"))
    task_path = Path(task_name)
    if not task_path.is_absolute():
        task_path = input_dir / task_path
    if not task_path.is_file():
        task_path = input_dir / "task.md"
    task_text = task_path.read_text(encoding="utf-8-sig", errors="replace") if task_path.is_file() else ""
    resources_paths = [
        input_dir / "environment" / "resources.yaml", input_dir / "resources.yaml",
        input_dir.parent / "environment" / "resources.yaml", Path("/environment/resources.yaml"),
        Path("/app/environment/resources.yaml"),
    ]
    resources = None
    resources_file = None
    for rp in resources_paths:
        if rp.is_file():
            resources_file = str(rp.resolve())
            resources = rp.read_text(encoding="utf-8-sig", errors="replace")
            break
    contract = first_present(case, ["output_contract", "outputContract", "result_schema", "contract"], None)
    report: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION, "textclinic_version": __version__,
        "input_dir": str(input_dir), "work_dir": str(work.resolve()),
        "files": files, "case": case, "case_path": str(case_path) if case_path.is_file() else None,
        "task_path": str(task_path) if task_path.is_file() else None,
        "task_excerpt": task_text[:12000], "resources_file": resources_file, "resources_excerpt": (resources or "")[:12000],
        "output_contract": contract, "target_language_guess": lang_from_case(case, task_text),
        "python": sys.version, "platform": platform.platform(), "executable": sys.executable,
        "dependencies": {
            "Pillow": getattr(Image, "__version__", importlib.metadata.version("Pillow")),
            "numpy": None, "tesseract": shutil.which("tesseract"),
        },
        "warnings": [],
    }
    try:
        import numpy as np
        report["dependencies"]["numpy"] = np.__version__
    except Exception:
        report["warnings"].append("NumPy is unavailable; deterministic rendering works with Pillow, but pixel-count audit needs NumPy.")
    if not case_path.is_file():
        report["warnings"].append("case.json was not found in the input directory")
    if not task_path.is_file():
        report["warnings"].append("task.md (or the case-declared task file) was not found")
    save_json(work / "inspect_report.json", report)
    return report


def scan_with_tesseract(image: Path, work: Path, lang: str = "auto", psm: int = 11) -> tuple[dict[str, Any] | None, str | None]:
    exe = shutil.which("tesseract")
    if not exe:
        return None, "Tesseract is not installed; use visual inspection or a manual pixel bbox"
    ensure_dir(work)
    if lang == "auto":
        try:
            langs = subprocess.run([exe, "--list-langs"], capture_output=True, text=True, timeout=15)
            installed = {line.strip() for line in (langs.stdout + "\n" + langs.stderr).splitlines()}
            choices = []
            if "eng" in installed:
                choices.append("eng")
            if "chi_sim" in installed:
                choices.append("chi_sim")
            lang = "+".join(choices) if choices else "eng"
        except Exception:
            lang = "eng"
    cmd = [exe, str(image), "stdout", "-l", lang, "--psm", str(psm), "tsv"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    except Exception as exc:
        return None, f"Tesseract could not run: {exc}"
    if proc.returncode != 0:
        return None, f"Tesseract exited {proc.returncode}: {proc.stderr[-800:]}"
    rows = [line.split("\t") for line in proc.stdout.splitlines() if line.strip()]
    if not rows:
        return None, "Tesseract returned no TSV rows"
    header = rows[0]
    idx = {name: i for i, name in enumerate(header)}
    grouped: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    all_rows: list[dict[str, Any]] = []
    for row in rows[1:]:
        if len(row) < len(header):
            row += [""] * (len(header) - len(row))
        try:
            text = row[idx.get("text", 11)].strip()
            conf = float(row[idx.get("conf", 10)] or -1)
        except Exception:
            continue
        if not text:
            continue
        try:
            x, y, w, h = [int(float(row[idx[k]])) for k in ("left", "top", "width", "height")]
        except Exception:
            continue
        d = {"text": text, "bbox": [x, y, x + w, y + h], "conf": conf,
             "block": row[idx.get("block_num", 2)], "par": row[idx.get("par_num", 3)], "line": row[idx.get("line_num", 4)]}
        grouped.setdefault((d["block"], d["par"], d["line"]), []).append(d)
        all_rows.append(d)
    lines: list[dict[str, Any]] = []
    words: list[dict[str, Any]] = []
    wi = 0
    for li, (key, items) in enumerate(sorted(grouped.items(), key=lambda kv: (int(kv[0][0] or 0), int(kv[0][1] or 0), int(kv[0][2] or 0))), 1):
        line_id = f"L{li:03d}"
        witems = []
        for item in sorted(items, key=lambda z: z["bbox"][0]):
            wi += 1
            wid = f"W{wi:03d}"
            word = {"id": wid, "scan_id": wid, "text": item["text"], "bbox": item["bbox"], "conf": item["conf"], "line_id": line_id}
            words.append(word)
            witems.append(word)
        bbox = [min(x["bbox"][0] for x in witems), min(x["bbox"][1] for x in witems), max(x["bbox"][2] for x in witems), max(x["bbox"][3] for x in witems)]
        lines.append({"id": line_id, "scan_id": line_id, "text": " ".join(x["text"] for x in witems), "bbox": bbox,
                      "conf": sum(x["conf"] for x in witems) / max(1, len(witems)), "word_ids": [x["id"] for x in witems]})
    out = {"schema_version": "textclinic-ocr-scan/v1", "image": str(image.resolve()), "language": lang, "psm": psm, "lines": lines, "words": words}
    save_json(work / "ocr_scan.json", out)
    return out, None


def build_prompt(plan: dict[str, Any], image: Image.Image) -> str:
    tm = plan.get("meta", {})
    edits = plan.get("edits", [])
    lang = tm.get("target_language", "auto")
    w, h = image.size
    lut = {"en": "English only; keep scientific symbols and approved abbreviations", "zh": "Chinese only where confirmed by the supplied glossary; keep approved acronyms/formula tokens", "bilingual": "both approved languages for every translated label, with a clear two-line hierarchy", "auto": "the language explicitly required by the task input; never translate merely because the instruction is Chinese"}
    lines = [
        "Edit the supplied scientific figure as a precision local text surgeon.",
        f"Canvas: exactly {w} x {h} pixels. Preserve size, aspect ratio, crop, orientation, background, and every non-target pixel-level appearance as closely as possible.",
        f"Target language rule: {lut.get(lang, lut['auto'])}.",
        "Only the labels listed below are authorized. Do not alter any other text, arrow, endpoint, curve, node outline, icon, color, legend, panel or connection.",
        "Use the exact spelling, capitalization, spaces, punctuation, digits, signs, units, Greek letters, superscripts and subscripts given. Never replace Unicode math symbols with ASCII look-alikes. Never shorten or omit wording to make it fit.",
        "Re-typeset in place with matching visual hierarchy. Prefer balanced line breaks at phrase boundaries. Text must be legible, centered/aligned like the original, and must not overflow its node/band or occlude protected artwork.",
        "For deletions remove every glyph, punctuation mark and ghost; continue any background, line or texture naturally without a rectangular patch.",
        "Return one edited image only, with no caption, border, watermark, legend, or newly added mark. If editing is unsafe or unavailable, report that honestly rather than inventing an output.",
        "", "Authorized label map:",
    ]
    for i, e in enumerate(edits, 1):
        action = e["action"]
        old = e["old_text"].replace("\n", "\\n")
        new = e["new_text"].replace("\n", "\\n")
        if action == "delete":
            verb = f"DELETE the complete label {old!r} (every glyph and punctuation mark)."
        elif action == "keep":
            continue
        else:
            verb = f"Replace exactly {old!r} with {new!r}. Preserve the approved line break intentions; keep every character."
        db = e["draw_box"]
        lines.append(f"{i}. [{e['id']}] {verb} Old bbox (x0,y0,x1,y1)={list(e['bbox'])}; allowed local layout box={list(db)}; role={e['role']}, weight={'bold' if e['bold'] else 'regular'}.")
    untouched = tm.get("untouched") or []
    if untouched:
        lines.append("")
        lines.append("Protected look-alikes / labels that must remain unchanged:")
        for item in untouched[:40]:
            if isinstance(item, dict):
                lines.append(f"- {item.get('text', item.get('label', item.get('id', '')))}: {item.get('reason', 'task explicitly preserves it')}")
            else:
                lines.append(f"- {item}")
    lines.extend(["", "Before returning, read every edited label character by character from the resulting image. If any character, language, spacing, layout, or protected region is wrong, correct that localized issue. Do not redraw unaffected regions."])
    return "\n".join(lines) + "\n"


def apply_plan(plan_path: Path, original_path: Path, work: Path, out_path: Path) -> tuple[int, dict[str, Any]]:
    ensure_dir(work)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    plan_raw = load_json(plan_path)
    with Image.open(original_path) as src:
        src.load()
        original_info = dict(getattr(src, "info", {}))
        original = src.convert("RGB")
    fm = FontManager()
    engine = TextLayoutEngine(fm)
    plan, issues = normalize_plan(plan_raw, original, work, fm)
    working = original.copy()
    records: list[dict[str, Any]] = []
    for e in plan["edits"]:
        eid = e["id"]
        rec: dict[str, Any] = {
            "id": eid, "action": e["action"], "original_text": e["old_text"], "old_text": e["old_text"],
            "corrected_text": e["new_text"], "target_text": e["new_text"], "new_text": e["new_text"],
            "expected_text": e["new_text"], "target_language": plan["meta"]["target_language"],
            "bbox": list(e["bbox"]), "old_bbox": list(e["bbox"]), "erase_box": list(e["erase_box"]),
            "allowed_draw_box": list(e["draw_box"]), "allowed_box": list(union_box(e["erase_box"], e["draw_box"])),
            "notes": e.get("notes", ""), "term_source": e.get("term_source"),
            "needs_confirmation": e.get("needs_confirmation", False), "ocr_readback": None, "issues": [],
            "verified": False, "edit_method": "deterministic_font_surgery",
        }
        if e["action"] == "keep":
            rec.update({"fit": True, "verified": True, "verification_method": "declared_no_op", "erased": False,
                        "new_bbox": None, "rendered_bbox": None, "measured_ink_bbox": None, "lines": [e["old_text"]], "line_count": 1})
            records.append(rec)
            continue
        bg_mode = e["background_mode"]
        bg_color = e["background_color"]
        old_ink = count_ink_pixels(original, e["bbox"], tuple(e["sampled_background"]), float(e["_raw"].get("background_tolerance", 22) or 22))
        patch = rebuild_background(original, e["erase_box"], bg_mode, tuple(bg_color))
        if e["action"] == "delete":
            if old_ink <= 0:
                # Never call an empty region a successful deletion.
                rec.update({"old_ink_pixels": 0, "fit": False, "erased": False, "lines": [], "line_count": 0,
                            "new_text": "", "corrected_text": "", "target_text": "", "expected_text": "",
                            "new_bbox": None, "rendered_bbox": None, "measured_ink_bbox": None,
                            "verification_method": "regional_pixel_audit"})
                rec["issues"].append("deletion target contains no detectable old ink")
                records.append(rec)
                continue
            # Paint only the authorized erase rectangle.
            working.paste(patch, (e["erase_box"][0], e["erase_box"][1]))
            rec.update({
                "old_ink_pixels": old_ink, "verified": True,
                "lines": [], "line_count": 0, "new_text": "", "corrected_text": "", "target_text": "", "expected_text": "",
                "new_bbox": None, "rendered_bbox": None, "measured_ink_bbox": None, "fit": True,
                "overflowed": False, "erased": True, "text_color": None,
                "background_color": "#%02X%02X%02X" % tuple(bg_color[:3]),
                "background_mode": bg_mode, "background_patch_sha256": sha256_bytes(patch.tobytes()),
                "verification_method": "regional_pixel_audit",
            })
            records.append(rec)
            continue
        if e["action"] == "replace":
            layout: LayoutResult = engine.fit(
                text=e["new_text"], requested_px=e["requested_px"], min_px=e["min_px"],
                max_width=e["max_width"], max_height=e["max_height"], max_lines=e["max_lines"],
                color=tuple(e["color"]), role=e["role"], bold=e["bold"], italic=e["italic"],
                explicit=e["explicit_face"], explicit_cjk=e["explicit_cjk_face"],
                forced_lines=e["forced_lines"], gap_ratio=e["gap_ratio"], gap_px=e["gap_px"], align=e["align"],
            )
            rec.update({
                "old_ink_pixels": old_ink,
                "fit": layout.fit, "lines": layout.lines, "line_count": len(layout.lines) if layout.lines else 0,
                "line_gap_px": layout.line_gap_px, "overflowed": bool(layout.overflow_width or layout.overflow_height or not layout.fit),
                "overflow_width": layout.overflow_width, "overflow_height": layout.overflow_height,
                "content_equivalent": layout.content_ok, "max_lines": layout.max_lines,
                "requested_font_size_px": layout.requested_px, "accepted_font_size_px": layout.accepted_px,
                "size_px": layout.accepted_px, "font_size_px": layout.accepted_px, "tried_px": layout.tried_px,
                "font": layout.fonts[0].get("font") if layout.fonts else None, "font_family": layout.fonts[0].get("family") if layout.fonts else None,
                "fonts": layout.fonts, "font_files": layout.font_files,
                "text_color": "#%02X%02X%02X" % tuple(e["color"][:3]),
                "background_color": "#%02X%02X%02X" % tuple(bg_color[:3]), "background_mode": bg_mode,
                "align": e["align"], "role": e["role"], "bold": e["bold"], "italic": e["italic"],
                "max_width_px": e["max_width"], "max_height_px": e["max_height"],
            })
            if not layout.fit or layout.image.width < 2 or layout.image.height < 2:
                msg = "text could not be laid out within the readable size/line/box limits, or a required glyph is missing"
                rec["issues"].append(msg)
                rec["verified"] = False
            else:
                # Commit both edits only after a complete local layout exists.
                # On fit failure the original label remains intact for review.
                working.paste(patch, (e["erase_box"][0], e["erase_box"][1]))
                db = e["draw_box"]
                pad = e["padding"]
                cx = (e["bbox"][0] + e["bbox"][2]) / 2.0
                cy = (e["bbox"][1] + e["bbox"][3]) / 2.0
                tw, th = layout.image.size
                if e["align"] == "left":
                    px = db[0] + pad
                elif e["align"] == "right":
                    px = db[2] - pad - tw
                else:
                    px = int(round(cx - tw / 2.0))
                py = int(round(cy - th / 2.0))
                min_x, max_x = db[0] + pad, db[2] - pad - tw
                min_y, max_y = db[1] + pad, db[3] - pad - th
                if min_x <= max_x:
                    px = max(min_x, min(px, max_x))
                else:
                    px = max(db[0], min(px, db[2] - tw))
                if min_y <= max_y:
                    py = max(min_y, min(py, max_y))
                else:
                    py = max(db[1], min(py, db[3] - th))
                px = max(0, min(px, original.width - tw))
                py = max(0, min(py, original.height - th))
                working.paste(layout.image, (px, py), layout.image)
                bbox_new = [px, py, px + tw, py + th]
                inside_draw = px >= db[0] and py >= db[1] and px + tw <= db[2] and py + th <= db[3]
                rec.update({"new_bbox": bbox_new, "rendered_bbox": bbox_new, "measured_ink_bbox": bbox_new,
                            "layout_origin": [px, py], "within_draw_box": inside_draw, "erased": True,
                            "verification_method": "measured_ink_geometry_and_text_reconstruction"})
                rec["verified"] = bool(layout.fit and layout.content_ok and inside_draw and not rec["issues"])
                if old_ink <= 0:
                    rec["issues"].append("replacement target contains no detectable old ink; bbox may be misplaced")
                    rec["verified"] = False
            records.append(rec)
            continue
        rec["issues"].append("unsupported action")
        records.append(rec)
    # Save without changing canvas dimensions. Preserve common metadata where Pillow supports it.
    save_kwargs: dict[str, Any] = {}
    if original_info.get("dpi"):
        save_kwargs["dpi"] = original_info["dpi"]
    if original_info.get("icc_profile"):
        save_kwargs["icc_profile"] = original_info["icc_profile"]
    working.save(out_path, format="PNG", **save_kwargs)
    out_hash = sha256_file(out_path)
    all_ok = not issues and all(bool(r.get("verified")) for r in records)
    result = {
        "schema_version": "textclinic-render-record/v1", "textclinic_version": __version__,
        "case_id": plan["meta"]["case_id"], "target_language": plan["meta"]["target_language"],
        "original": str(original_path.resolve()), "original_sha256": sha256_file(original_path),
        "original_size": [original.width, original.height],
        "candidate": str(out_path.resolve()), "candidate_sha256": out_hash,
        "output_sha256": out_hash, "candidate_size": [working.width, working.height],
        "plan": str(plan_path.resolve()), "plan_sha256": sha256_file(plan_path),
        "edit_method": "deterministic_font_surgery", "all_verified": all_ok, "issues": issues,
        "untouched": plan["meta"]["untouched"], "untranslated": plan["meta"]["untranslated"],
        "edits": [{k: v for k, v in r.items() if not k.startswith("_")} for r in records],
    }
    save_json(work / "render_record.json", result)
    return (0 if all_ok else 2), result


def _background_hex(rgb: Any) -> str | None:
    if isinstance(rgb, (list, tuple)) and len(rgb) >= 3:
        return "#%02X%02X%02X" % tuple(int(max(0, min(255, rgb[i]))) for i in range(3))
    return None


def audit_render(plan_path: Path, original_path: Path, candidate_path: Path, work: Path, out_dir: Path, case_path: Path) -> tuple[int, dict[str, Any]]:
    try:
        import numpy as np
    except Exception as exc:
        raise RuntimeError("pixel audit requires NumPy; install it or keep the honest render_record without claiming pixel audit") from exc
    ensure_dir(work)
    ensure_dir(out_dir)
    plan_raw = load_json(plan_path)
    case = load_json(case_path)
    record_path = work / "render_record.json"
    if not record_path.is_file():
        raise RuntimeError("work/render_record.json is missing; run apply on this plan first")
    record = load_json(record_path)
    with Image.open(original_path) as im:
        original = im.convert("RGB")
    with Image.open(candidate_path) as im:
        candidate = im.convert("RGB")
    fm = FontManager()
    plan, plan_issues = normalize_plan(plan_raw, original, work, fm)
    case_id = as_text(first_present(case, ["case_id", "id"], plan["meta"]["case_id"]))
    target_language = plan["meta"]["target_language"]
    if target_language == "auto":
        target_language = lang_from_case(case)
    issues: list[str] = list(plan_issues)
    warnings: list[str] = []
    limitations: list[str] = []
    labels: list[dict[str, Any]] = []
    rec_by_id = {str(r.get("id")): r for r in record.get("edits", []) if isinstance(r, dict)}
    candidate_hash = sha256_file(candidate_path)
    record_hash_ok = candidate_hash == record.get("output_sha256")
    if not record_hash_ok:
        issues.append("candidate SHA-256 does not equal the latest render_record output; regenerate it from apply or audit the actual generated candidate through the generative reporting protocol")
    if original.size != candidate.size:
        issues.append(f"canvas changed from {original.size} to {candidate.size}")
    orig_arr = np.asarray(original, dtype=np.uint8)
    cand_arr = np.asarray(candidate, dtype=np.uint8)
    if orig_arr.shape == cand_arr.shape:
        changed = np.any(orig_arr != cand_arr, axis=2)
    else:
        changed = np.ones((max(orig_arr.shape[0], cand_arr.shape[0]), max(orig_arr.shape[1], cand_arr.shape[1])), dtype=bool)
    allowed_mask = np.zeros(changed.shape, dtype=bool)
    for r in records_for_audit(plan, rec_by_id):
        x0, y0, x1, y1 = r["allowed_for_mask"]
        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = min(candidate.width, x1), min(candidate.height, y1)
        if x1 > x0 and y1 > y0:
            allowed_mask[y0:y1, x0:x1] = True
    changed_total = int(changed.sum())
    changed_inside = int((changed & allowed_mask).sum())
    changed_outside = int((changed & ~allowed_mask).sum())
    if not record_hash_ok:
        # Outside-mask counts are still meaningful only against the planned allowed regions.
        pass
    if changed_outside != 0:
        issues.append(f"{changed_outside} changed pixels lie outside every authorized edit region")
    total_corrections = sum(1 for e in plan["edits"] if e["action"] in {"replace", "delete"})
    if total_corrections > 0 and changed_total == 0:
        issues.append("the candidate is pixel-identical to the original although edits were requested")
    for r_info in records_for_audit(plan, rec_by_id):
        e = r_info["normalized"]
        rr = dict(r_info["record"] or {})
        rr_issues = list(rr.get("issues", []) or [])
        rr["id"] = e["id"]
        rr["action"] = e["action"]
        rr["original_text"] = e["old_text"]
        rr["old_text"] = e["old_text"]
        rr["corrected_text"] = e["new_text"]
        rr["target_text"] = e["new_text"]
        rr["new_text"] = e["new_text"]
        rr["expected_text"] = e["new_text"]
        rr["language"] = target_language if target_language != "auto" else "auto"
        rr["target_language"] = target_language
        rr["bbox"] = list(e["bbox"])
        rr["old_bbox"] = list(e["bbox"])
        rr["erase_box"] = list(e["erase_box"])
        rr["allowed_draw_box"] = list(e["draw_box"])
        rr["allowed_box"] = list(union_box(e["erase_box"], e["draw_box"]))
        rr["notes"] = e.get("notes", rr.get("notes", ""))
        rr["term_source"] = e.get("term_source", rr.get("term_source"))
        rr["needs_confirmation"] = e.get("needs_confirmation", rr.get("needs_confirmation", False))
        box = e["bbox"]
        bx0, by0, bx1, by1 = box
        region_changed = int(changed[by0:by1, bx0:bx1].sum()) if orig_arr.shape == cand_arr.shape else 0
        rr["changed_pixels_in_edit"] = region_changed
        old_ink = count_ink_pixels(original, box, tuple(e["sampled_background"]), float(e["_raw"].get("background_tolerance", 22) or 22))
        rr["old_ink_pixels"] = old_ink
        if e["action"] == "delete":
            ex0, ey0, ex1, ey1 = e["erase_box"]
            actual_hash = sha256_bytes(candidate.crop((ex0, ey0, ex1, ey1)).tobytes())
            expected_hash = rr.get("background_patch_sha256")
            clean = bool(expected_hash and actual_hash == expected_hash)
            rr["erased"] = clean
            rr["background_matches_reconstruction"] = clean
            rr["verified"] = bool(clean and old_ink > 0 and rr.get("fit", False) and not rr_issues and record_hash_ok)
            rr["verification_method"] = "regional_pixel_audit"
            if not clean:
                rr_issues.append("deletion region does not equal the planned clean background reconstruction")
            if old_ink <= 0:
                rr_issues.append("no old ink was detected in the deletion target; an empty region is not a verified deletion")
        elif e["action"] == "keep":
            rr["fit"] = True
            rr["verified"] = bool(not rr_issues and record_hash_ok and changed_outside == 0)
            rr["verification_method"] = "declared_no_op"
        else:
            if not rr:
                rr_issues.append("no render_record entry for this label")
            if not rr.get("verified", False):
                rr_issues.append("renderer did not verify this label")
            if old_ink <= 0:
                rr_issues.append("no old ink was detected in the replacement target; bbox may be misplaced")
            if rr.get("lines") and not canonical_text(e["new_text"], rr["lines"]):
                rr_issues.append("rendered line text is not equivalent to the authorized new_text")
            nbb = rr.get("measured_ink_bbox") or rr.get("new_bbox")
            if not nbb:
                rr_issues.append("no measured ink bbox")
            else:
                inside = nbb[0] >= e["draw_box"][0] and nbb[1] >= e["draw_box"][1] and nbb[2] <= e["draw_box"][2] and nbb[3] <= e["draw_box"][3]
                if not inside:
                    rr_issues.append("measured ink bbox is outside the allowed draw box")
                if nbb[2] - nbb[0] < 1 or nbb[3] - nbb[1] < 1:
                    rr_issues.append("measured ink bbox is empty")
            if e["new_text"] != e["old_text"] and region_changed == 0:
                rr_issues.append("replacement was authorized but no pixel changed in its target bbox")
            rr["verified"] = bool(rr.get("verified", False) and not rr_issues and record_hash_ok)
            rr["verification_method"] = "measured_ink_geometry_and_text_reconstruction"
        # Language checks are independent of rendering success.
        if target_language == "en" and han_count(e["new_text"]) > 0 and e["action"] == "replace":
            rr_issues.append("target_language=en but the replacement text contains Han characters")
        if target_language == "zh" and e["action"] == "replace" and han_count(e["new_text"]) == 0 and latin_count(e["new_text"]) > 0:
            warnings.append(f"{e['id']}: target_language=zh but replacement contains no Han characters; confirm this is an approved abbreviation/formula token")
        if target_language == "bilingual" and e["action"] == "replace":
            if han_count(e["new_text"]) == 0 or latin_count(e["new_text"]) == 0:
                rr_issues.append("target_language=bilingual but the replacement does not contain both Han and Latin text")
        rr["issues"] = sorted(set(rr_issues), key=rr_issues.index)
        if rr["issues"]:
            rr["verified"] = False
            issues.extend(f"{e['id']}: {msg}" for msg in rr["issues"] if msg not in {"renderer did not verify this label"})
        rr["edit_method"] = "deterministic_font_surgery"
        labels.append(rr)
    all_verified = bool(record_hash_ok and original.size == candidate.size and changed_outside == 0 and labels and all(r.get("verified") for r in labels) and not issues)
    if not labels:
        issues.append("no labels were recorded")
        all_verified = False
    verified_count = sum(1 for r in labels if r.get("verified"))
    pixel_audit = {
        "original": str(original_path.resolve()), "candidate": str(candidate_path.resolve()),
        "original_sha256": sha256_file(original_path), "candidate_sha256": candidate_hash,
        "render_record_sha256": record.get("output_sha256"), "candidate_matches_render_record": record_hash_ok,
        "canvas_unchanged": original.size == candidate.size, "original_size": list(original.size), "candidate_size": list(candidate.size),
        "changed_pixels_total": changed_total, "changed_pixels_inside_allowed": changed_inside,
        "changed_pixels_outside_allowed": changed_outside,
        "allowed_pixels_total": int(allowed_mask.sum()), "fully_preserved_outside_allowed": changed_outside == 0,
    }
    checks_labels = labels
    labels_check_data: dict[str, Any] = {
        "schema_version": "figure-text-clinic.labels_check/v1", "case_id": case_id, "target_language": target_language,
        "language_mode": target_language, "total_labels": len(labels), "total_corrections": total_corrections,
        "verified_count": verified_count, "failed_count": len(labels) - verified_count, "all_verified": all_verified,
        "all_pass": all_verified, "edit_method": "deterministic_font_surgery",
        "summary": f"{verified_count}/{len(labels)} label operations verified; {changed_outside} changed pixels outside authorized regions.",
        "pixel_audit": pixel_audit, "pixel_invariance": changed_outside == 0,
        "labels": labels, "checks": checks_labels,
        "untouched": plan["meta"]["untouched"], "untouched_labels": plan["meta"]["untouched"],
        "untranslated": plan["meta"]["untranslated"], "warnings": warnings, "limitations": limitations, "issues": sorted(set(issues)),
    }
    # A contract may require additional custom keys in labels_check itself; keep all measured fields.
    contract = first_present(case, ["output_contract", "outputContract", "result_schema", "contract"], None)
    lc_rel = path_for_key(contract, "labels_check", "labels_check.json")
    lc_path = resolve_output_path(out_dir, lc_rel)
    lc_path.parent.mkdir(parents=True, exist_ok=True)
    save_json(lc_path, labels_check_data)
    fig_rel = path_for_key(contract, "figure", candidate_path.name)
    status = "ok" if all_verified else "needs_review"
    ctx = {
        "case_id": case_id, "status": status, "all_verified": all_verified, "target_language": target_language,
        "figure": fig_rel, "labels_check": lc_rel, "labels_check_data": labels_check_data,
        "pixel_audit": pixel_audit, "edit_method": "deterministic_font_surgery", "warnings": warnings,
        "limitations": limitations, "summary": labels_check_data["summary"],
    }
    mirrored, unresolved = mirror_contract(contract, ctx)
    if unresolved:
        all_verified = False
        status = "needs_review"
        issues.extend(f"output_contract field {name!r} could not be bound to a real artifact" for name in unresolved)
        labels_check_data["all_verified"] = False
        labels_check_data["all_pass"] = False
        labels_check_data["issues"] = sorted(set(issues))
        pixel_audit_issue = labels_check_data.setdefault("issues", [])
        save_json(lc_path, labels_check_data)
    result: dict[str, Any] = {
        "schema_version": "figure-text-clinic.result/v1", "case_id": case_id, "status": status,
        "all_verified": all_verified, "target_language": target_language,
        "edit_method": "deterministic_font_surgery", "figure": fig_rel, "labels_check": lc_rel,
        "pixel_invariance": changed_outside == 0, "pixel_audit": pixel_audit,
        "outputs": {"figure": fig_rel, "labels_check": lc_rel},
        "summary": labels_check_data["summary"], "warnings": warnings, "uncertainty": limitations,
        "limitations": limitations, "issues": sorted(set(issues)), "contract_unresolved_fields": unresolved,
    }
    for key, value in mirrored.items():
        result[key] = value
    # These invariants must remain true after contract mirroring.
    result["case_id"] = case_id
    result["status"] = status
    result["all_verified"] = all_verified
    save_json(out_dir / "result.json", result)
    # Verify JSON can be read back with strict UTF-8 and finite numbers.
    load_json(out_dir / "result.json")
    load_json(lc_path)
    return (0 if all_verified else 2), result


def records_for_audit(plan: dict[str, Any], rec_by_id: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for e in plan["edits"]:
        rr = rec_by_id.get(str(e["id"]))
        if e["action"] == "keep":
            allowed = (0, 0, 0, 0)  # a declared no-op authorizes no pixel changes
        else:
            allowed = union_box(e["erase_box"], e["draw_box"])
        rows.append({"normalized": e, "record": rr, "allowed_for_mask": allowed})
    return rows


def count_ink_pixels(image: Image.Image, bbox: tuple[int, int, int, int], background: tuple[int, int, int], tolerance: float) -> int:
    pix = image.load()
    count = 0
    for y in range(bbox[1], bbox[3]):
        for x in range(bbox[0], bbox[2]):
            p = pix[x, y]
            if _rgb_distance((int(p[0]), int(p[1]), int(p[2])), background) > tolerance:
                count += 1
    return count


def cmd_doctor(args: argparse.Namespace) -> int:
    report: dict[str, Any] = {"textclinic_version": __version__, "python": sys.version, "executable": sys.executable,
                              "platform": platform.platform(), "pillow": getattr(Image, "__version__", None), "numpy": None,
                              "tesseract": shutil.which("tesseract")}
    try:
        import numpy as np
        report["numpy"] = np.__version__
    except Exception:
        pass
    try:
        fm = FontManager()
        report["fonts"] = {"status": "ok", "count": len(fm.faces), "selected": {k: [x["font"] for x in v[:4]] for k, v in fm.describe(limit=6)["roles"].items()}}
    except Exception as exc:
        report["fonts"] = {"status": "error", "error": str(exc)}
    report["ok"] = bool(report["pillow"] and report["fonts"].get("status") == "ok")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 2


def cmd_inspect(args: argparse.Namespace) -> int:
    report = inspect_runtime(Path(args.input_dir), Path(args.work))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def cmd_scan(args: argparse.Namespace) -> int:
    out, err = scan_with_tesseract(Path(args.image), Path(args.work), args.lang, args.psm)
    if err:
        print(json.dumps({"ok": False, "error": err, "hint": "Open the image visually and copy pixel bboxes into plan.json; OCR is only a locator."}, ensure_ascii=False, indent=2))
        return 2
    for line in out["lines"]:
        print(f"{line['id']} | {line['text']} | {line['bbox']} | words=" + " ".join(line["word_ids"]))
    return 0


def cmd_prompt(args: argparse.Namespace) -> int:
    raw = load_json(args.plan)
    with Image.open(args.image) as im:
        fm = FontManager()
        plan, issues = normalize_plan(raw, im.convert("RGB"), Path(args.work), fm)
    if issues:
        print(json.dumps({"ok": False, "issues": issues}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 2
    prompt = build_prompt(plan, im)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(prompt, encoding="utf-8", newline="\n")
    print(json.dumps({"ok": True, "prompt": args.out, "labels": len(plan["edits"]), "bytes": len(prompt.encode("utf-8"))}, ensure_ascii=False, indent=2))
    return 0


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = subparsers.add_parser("doctor", help="check Pillow, NumPy, Tesseract, and discoverable fonts")
    p.set_defaults(func=cmd_doctor)
    p = subparsers.add_parser("inspect", help="read case.json/task/rules/images and write inspect_report.json")
    p.add_argument("--input-dir", default="/input")
    p.add_argument("--work", default="/app/work")
    p.set_defaults(func=cmd_inspect)
    p = subparsers.add_parser("scan", help="optional Tesseract TSV location scan; never authoritative for spelling")
    p.add_argument("--image", required=True)
    p.add_argument("--work", default="/app/work")
    p.add_argument("--lang", default="auto")
    p.add_argument("--psm", type=int, default=11)
    p.set_defaults(func=cmd_scan)
    p = subparsers.add_parser("prompt", help="build a strict localized image-edit prompt from plan.json")
    p.add_argument("--plan", required=True)
    p.add_argument("--image", required=True)
    p.add_argument("--work", default="/app/work")
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_prompt)
    p = subparsers.add_parser("apply", help="deterministically rebuild label backgrounds and render exact Unicode text")
    p.add_argument("--plan", required=True)
    p.add_argument("--original", required=True)
    p.add_argument("--work", default="/app/work")
    p.add_argument("--out", required=True)
    p.set_defaults(func=lambda a: _apply_cli(a))
    p = subparsers.add_parser("audit", help="measure pixel invariance, verify labels, and write labels_check.json + result.json")
    p.add_argument("--plan", required=True)
    p.add_argument("--original", required=True)
    p.add_argument("--candidate", required=True)
    p.add_argument("--work", default="/app/work")
    p.add_argument("--output-dir", default="/app/output")
    p.add_argument("--case", required=True)
    p.set_defaults(func=lambda a: _audit_cli(a))
    p = subparsers.add_parser("report-generative", help="record honest observations and measured pixel diff for an actual generative candidate")
    p.add_argument("--plan", required=True)
    p.add_argument("--original", required=True)
    p.add_argument("--candidate", required=True, help="the actual PNG returned by the image-edit model")
    p.add_argument("--observations", required=True, help="JSON made by reading the actual returned image")
    p.add_argument("--work", default="/app/work")
    p.add_argument("--output-dir", default="/app/output")
    p.add_argument("--case", required=True)
    p.set_defaults(func=lambda a: _report_cli(a))


def _apply_cli(args: argparse.Namespace) -> int:
    code, record = apply_plan(Path(args.plan), Path(args.original), Path(args.work), Path(args.out))
    summary = {"ok": code == 0, "candidate": record["candidate"], "sha256": record["candidate_sha256"],
               "labels": len(record["edits"]), "verified": sum(1 for e in record["edits"] if e.get("verified")),
               "issues": record.get("issues", []) + [f"{e['id']}: {x}" for e in record["edits"] for x in e.get("issues", [])]}
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return code


def _report_cli(args: argparse.Namespace) -> int:
    from .reporting import report_generative

    code, result = report_generative(Path(args.plan), Path(args.original), Path(args.candidate), Path(args.observations),
                                   Path(args.work), Path(args.output_dir), Path(args.case))
    print(json.dumps({"ok": code == 0, "status": result["status"], "all_verified": result["all_verified"],
                      "figure": result.get("figure"), "labels_check": result.get("labels_check"),
                      "edit_method": result.get("edit_method"), "pixel_audit": result.get("pixel_audit"),
                      "issues": result.get("issues", []),
                      "contract_unresolved_fields": result.get("contract_unresolved_fields", [])}, ensure_ascii=False, indent=2))
    return code


def _audit_cli(args: argparse.Namespace) -> int:
    code, result = audit_render(Path(args.plan), Path(args.original), Path(args.candidate), Path(args.work), Path(args.output_dir), Path(args.case))
    print(json.dumps({"ok": code == 0, "status": result["status"], "all_verified": result["all_verified"],
                      "figure": result.get("figure"), "labels_check": result.get("labels_check"), "result": str(Path(args.output_dir) / "result.json"),
                      "pixel_audit": result.get("pixel_audit"), "issues": result.get("issues", []), "contract_unresolved_fields": result.get("contract_unresolved_fields", [])}, ensure_ascii=False, indent=2))
    return code
