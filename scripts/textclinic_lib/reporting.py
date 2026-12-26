"""Honest reporting path for candidates returned by a generative image editor.

This module never invents font names, new bounding boxes, OCR readings, or a
clean-background claim. The caller must record what it actually saw on each
returned image. Pixel changes are then measured independently with Pillow.
"""

from __future__ import annotations

from pathlib import Path
import shutil
from typing import Any

from PIL import Image, ImageChops, ImageDraw

from .common import (
    as_text, canonical_text, ensure_dir, first_present, han_count, lang_from_case,
    latin_count, load_json, save_json, sha256_file, union_box,
)
from .contract import mirror_contract, path_for_key, resolve_output_path
from .fonts import FontManager
from .raster import normalize_plan


GENERATIVE_METHOD = "localized_image_edit_model"
OBSERVATION_METHODS = {
    "visual_readback", "visual_inspection", "vision_readback", "vlm",
    "manual_visual", "ocr", "tesseract", "pixel_exact",
}


def _string_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [as_text(x) for x in value if x is not None and as_text(x)]
    text = as_text(value)
    return [text] if text else []


def _observed_language(actual: str) -> str:
    if not actual.strip():
        return "none/deleted"
    has_han, has_latin = han_count(actual) > 0, latin_count(actual) > 0
    if has_han and has_latin:
        return "bilingual/mixed"
    if has_han:
        return "zh"
    if has_latin:
        return "en"
    return "formula/symbol"


def _compare_images_for_report(original_path: Path, candidate_path: Path, plan: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Pillow-only pixel audit against authorized erase/draw rectangles."""
    issues: list[str] = []
    with Image.open(original_path) as a:
        original = a.convert("RGBA")
    with Image.open(candidate_path) as b:
        b.load()
        candidate_format, candidate_mode = b.format, b.mode
        candidate = b.convert("RGBA")
    same_size = original.size == candidate.size
    if not same_size:
        issues.append(f"canvas changed from {original.size} to {candidate.size}")
        return ({
            "original": str(original_path.resolve()), "candidate": str(candidate_path.resolve()),
            "original_sha256": sha256_file(original_path), "candidate_sha256": sha256_file(candidate_path),
            "canvas_unchanged": False, "original_size": list(original.size), "candidate_size": list(candidate.size),
            "changed_pixels_total": None, "changed_pixels_inside_allowed": None,
            "changed_pixels_outside_allowed": None, "allowed_pixels_total": None,
            "fully_preserved_outside_allowed": False, "measurement_method": "pillow_rgba_difference",
        }, issues)
    # Maximum absolute channel difference, including alpha, gives one mask.
    bands = ImageChops.difference(original, candidate).split()
    max_diff = bands[0]
    for band in bands[1:]:
        max_diff = ImageChops.lighter(max_diff, band)
    changed_total = int(sum(max_diff.histogram()[1:]))
    allowed_mask = Image.new("L", original.size, 0)
    draw = ImageDraw.Draw(allowed_mask)
    for item in plan["edits"]:
        if item["action"] == "keep":
            continue
        x0, y0, x1, y1 = union_box(item["erase_box"], item["draw_box"])
        draw.rectangle((x0, y0, x1 - 1, y1 - 1), fill=255)
    allowed_total = int(allowed_mask.histogram()[255])
    inside_diff = ImageChops.multiply(max_diff, allowed_mask)
    changed_inside = int(sum(inside_diff.histogram()[1:]))
    changed_outside = max(0, changed_total - changed_inside)
    if changed_outside:
        issues.append(f"{changed_outside} changed pixels lie outside every authorized edit region")
    return ({
        "original": str(original_path.resolve()), "candidate": str(candidate_path.resolve()),
        "original_sha256": sha256_file(original_path), "candidate_sha256": sha256_file(candidate_path),
        "candidate_format": candidate_format, "candidate_mode": candidate_mode,
        "canvas_unchanged": True, "original_size": list(original.size), "candidate_size": list(candidate.size),
        "changed_pixels_total": changed_total, "changed_pixels_inside_allowed": changed_inside,
        "changed_pixels_outside_allowed": changed_outside, "allowed_pixels_total": allowed_total,
        "fully_preserved_outside_allowed": changed_outside == 0,
        "measurement_method": "pillow_rgba_difference",
    }, issues)


def report_generative(plan_path: Path, original_path: Path, candidate_path: Path, observations_path: Path,
                      work: Path, out_dir: Path, case_path: Path) -> tuple[int, dict[str, Any]]:
    """Write honest artifacts for an actual candidate produced by an image editor."""
    ensure_dir(work)
    ensure_dir(out_dir)
    plan_raw = load_json(plan_path)
    case = load_json(case_path)
    obs = load_json(observations_path)
    if not isinstance(obs, dict):
        raise ValueError("observations file must be a JSON object")
    with Image.open(original_path) as im:
        original = im.convert("RGB")
    with Image.open(candidate_path) as im:
        im.load()
        if im.format != "PNG":
            raise ValueError("the submitted candidate must be an actual PNG returned by the edit")
    fm = FontManager()
    plan, plan_issues = normalize_plan(plan_raw, original, work, fm)
    if not plan["edits"]:
        plan_issues.append("no usable label operations were found in plan.json")
    issues: list[str] = list(plan_issues)
    limitations: list[str] = _string_list(obs.get("limitations"))
    warnings: list[str] = _string_list(obs.get("warnings"))
    issues.extend(_string_list(obs.get("issues")))
    if obs.get("verified") is False or obs.get("all_verified") is False or str(obs.get("status", "")).lower() in {"fail", "failed", "needs_review", "partial"}:
        issues.append("the caller's recorded self-assessment is not fully verified")
    case_id = as_text(first_present(case, ["case_id", "id"], plan["meta"]["case_id"]))
    target_language = plan["meta"]["target_language"]
    if target_language == "auto":
        target_language = lang_from_case(case)
    contract = first_present(case, ["output_contract", "outputContract", "result_schema", "contract"], None)
    fig_rel = path_for_key(contract, "figure", "figure.png")
    fig_path = resolve_output_path(out_dir, fig_rel)
    export_note = None
    if candidate_path.resolve() != fig_path.resolve():
        fig_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(candidate_path, fig_path)
        export_note = f"actual candidate copied unchanged from {candidate_path.resolve()} to {fig_path.resolve()}"
    final_candidate = fig_path
    pixel_audit, pixel_issues = _compare_images_for_report(original_path, final_candidate, plan)
    issues.extend(pixel_issues)
    pixel_invariance = pixel_audit.get("changed_pixels_outside_allowed") == 0
    raw_labels = first_present(obs, ["labels", "checks", "observations"], [])
    if not isinstance(raw_labels, list):
        raw_labels = []
        issues.append("observations.labels must be a list")
    obs_by_id: dict[str, dict[str, Any]] = {}
    for item in raw_labels:
        if not isinstance(item, dict):
            continue
        ident = as_text(first_present(item, ["id", "label_id", "labelId", "name"], ""))
        if ident:
            if ident in obs_by_id:
                warnings.append(f"duplicate observation for {ident}; using the last entry")
            obs_by_id[ident] = item
    plan_ids = {e["id"] for e in plan["edits"]}
    for extra in sorted(set(obs_by_id) - plan_ids):
        warnings.append(f"observation for {extra} has no matching planned label and was ignored")
    labels: list[dict[str, Any]] = []
    for e in plan["edits"]:
        item = obs_by_id.get(e["id"])
        label_issues: list[str] = []
        if item is None:
            item = {}
            label_issues.append("no observation recorded for this actual final image")
        actual_raw = first_present(item, ["actual_observed", "actual_text", "observed_text", "observed"], None)
        actual: str | None = actual_raw if isinstance(actual_raw, str) else None
        expected = e["new_text"]
        method = as_text(first_present(item, ["method", "observation_method", "readback_method"], "")).strip()
        evidence = first_present(item, ["evidence", "observation", "readback_evidence"], None)
        if method.lower() not in OBSERVATION_METHODS:
            label_issues.append("missing or unsupported actual observation method")
        if evidence is None or evidence == "" or evidence == [] or evidence == {}:
            label_issues.append("missing observation evidence from the final candidate")
        if actual is None:
            label_issues.append("actual text is unknown (null)")
            actual_lines: list[str] | None = None
        else:
            actual_lines = actual.replace("\r\n", "\n").replace("\r", "\n").split("\n")
            if e["action"] == "delete":
                if actual.strip() != "":
                    label_issues.append("authorized deletion still shows visible text")
            elif not canonical_text(expected, actual_lines):
                label_issues.append("observed text does not preserve the authorized text character-for-character")
        if item.get("layout_ok") is not True:
            label_issues.append("clear, non-overlapping layout was not affirmatively observed")
        if item.get("overlap_free") is False or item.get("clipped") is True or item.get("garbled") is True:
            label_issues.append("observed layout defect (overlap, clipping, or garbled glyph)")
        claimed_ok = first_present(item, ["verified", "passed", "pass"], None)
        if claimed_ok is False or str(item.get("status", "")).lower() in {"fail", "failed", "unknown", "needs_review", "partial"}:
            label_issues.append("caller recorded this label as unverified or failed")
        if actual is not None:
            if target_language == "en" and han_count(actual) > 0:
                label_issues.append("target_language=en but observed text contains Han characters")
            if target_language == "bilingual" and actual.strip() and (han_count(actual) == 0 or latin_count(actual) == 0):
                label_issues.append("target_language=bilingual but observed text lacks one of the two scripts")
            if target_language == "zh" and actual.strip() and han_count(actual) == 0 and latin_count(actual) > 0:
                warnings.append(f"{e['id']}: observed zh label has only Latin characters; confirm approved abbreviation/formula")
        label_issues.extend(_string_list(item.get("issues")))
        verified = bool(actual is not None and not label_issues and not plan_issues)
        status = "pass" if verified else ("unknown" if actual is None else "fail")
        rec = {
            "id": e["id"], "label_id": e["id"], "action": e["action"],
            "original_text": e["old_text"], "old_text": e["old_text"], "source_text": e["old_text"],
            "corrected_text": expected, "target_text": expected, "new_text": expected, "expected_text": expected,
            "actual_observed": actual, "actual_text": actual, "observed_text": actual,
            "status": status, "verified": verified,
            "verification_method": method or None, "evidence": evidence,
            "observed_language": _observed_language(actual) if actual is not None else "unknown",
            "language": target_language, "target_language": target_language,
            "bbox": list(e["bbox"]), "old_bbox": list(e["bbox"]), "erase_box": list(e["erase_box"]),
            "allowed_draw_box": list(e["draw_box"]), "allowed_box": list(union_box(e["erase_box"], e["draw_box"])),
            "rendered_bbox": item.get("observed_bbox"), "measured_ink_bbox": None,
            "lines": actual_lines, "line_count": len(actual_lines) if actual_lines is not None else None,
            "font": item.get("font_observed") or item.get("font_estimate"),
            "ocr_readback": actual if "ocr" in method.lower() or "tesseract" in method.lower() else None,
            "layout_ok": item.get("layout_ok"), "notes": as_text(item.get("notes", e.get("notes", ""))),
            "issues": sorted(set(label_issues), key=label_issues.index),
            "edit_method": GENERATIVE_METHOD,
        }
        labels.append(rec)
        issues.extend(f"{e['id']}: {msg}" for msg in rec["issues"])
    verified_count = sum(1 for r in labels if r.get("verified"))
    if not labels:
        issues.append("no labels were recorded")
    all_verified = bool(labels and all(r.get("verified") for r in labels) and pixel_invariance and not issues)
    if pixel_audit.get("canvas_unchanged") is False or pixel_audit.get("changed_pixels_outside_allowed") is None:
        all_verified = False
    limitations.append("The generative path reports actual viewed text and measured canvas pixel differences; font identity, exact new ink bounds, and clean-background reconstruction are not claimed unless explicitly observed.")
    if export_note:
        warnings.append(export_note)
    issues = sorted(set(issues), key=issues.index)
    total_corrections = sum(1 for e in plan["edits"] if e["action"] in {"replace", "delete"})
    summary = f"{verified_count}/{len(labels)} labels verified by recorded final-image observations; {pixel_audit.get('changed_pixels_outside_allowed')} changed pixels outside authorized regions."
    generation_meta = {k: obs.get(k) for k in ("model", "model_name", "provider", "attempts", "generation_attempts", "rounds", "prompt_path", "candidate_history") if k in obs}
    labels_check_data: dict[str, Any] = {
        "schema_version": "figure-text-clinic.labels_check/v1", "case_id": case_id, "target_language": target_language,
        "language_mode": target_language, "total_labels": len(labels), "total_corrections": total_corrections,
        "verified_count": verified_count, "failed_count": len(labels) - verified_count,
        "all_verified": all_verified, "all_pass": all_verified, "edit_method": GENERATIVE_METHOD,
        "summary": summary, "pixel_audit": pixel_audit, "pixel_invariance": pixel_invariance,
        "labels": labels, "checks": labels, "generation": generation_meta,
        "untouched": plan["meta"]["untouched"], "untouched_labels": plan["meta"]["untouched"],
        "untranslated": plan["meta"]["untranslated"], "warnings": warnings, "limitations": limitations,
        "issues": issues, "source_candidate": str(candidate_path.resolve()), "final_candidate": str(final_candidate.resolve()),
    }
    lc_rel = path_for_key(contract, "labels_check", "labels_check.json")
    lc_path = resolve_output_path(out_dir, lc_rel)
    lc_path.parent.mkdir(parents=True, exist_ok=True)
    save_json(lc_path, labels_check_data)
    ctx = {
        "case_id": case_id, "status": "ok" if all_verified else "needs_review", "all_verified": all_verified,
        "target_language": target_language, "figure": fig_rel, "labels_check": lc_rel,
        "labels_check_data": labels_check_data, "pixel_audit": pixel_audit, "edit_method": GENERATIVE_METHOD,
        "warnings": warnings, "limitations": limitations, "issues": issues, "summary": summary,
    }
    mirrored, unresolved = mirror_contract(contract, ctx)
    if unresolved:
        all_verified = False
        issues.extend(f"output_contract field {name!r} could not be bound to a real artifact" for name in unresolved)
        labels_check_data["all_verified"] = False
        labels_check_data["all_pass"] = False
        labels_check_data["issues"] = sorted(set(issues), key=issues.index)
        save_json(lc_path, labels_check_data)
    result: dict[str, Any] = {
        "schema_version": "figure-text-clinic.result/v1", "case_id": case_id,
        "status": "ok" if all_verified else "needs_review", "all_verified": all_verified,
        "target_language": target_language, "edit_method": GENERATIVE_METHOD,
        "figure": fig_rel, "labels_check": lc_rel, "pixel_invariance": pixel_invariance,
        "pixel_audit": pixel_audit, "outputs": {"figure": fig_rel, "labels_check": lc_rel},
        "summary": summary, "warnings": warnings, "uncertainty": limitations, "limitations": limitations,
        "issues": sorted(set(issues), key=issues.index), "contract_unresolved_fields": unresolved,
    }
    result.update(mirrored)
    result["case_id"] = case_id
    result["status"] = "ok" if all_verified else "needs_review"
    result["all_verified"] = all_verified
    save_json(out_dir / "result.json", result)
    load_json(out_dir / "result.json")
    load_json(lc_path)
    return (0 if all_verified else 2), result
