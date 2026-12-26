#!/usr/bin/env python3
"""End-to-end self-test for Figure Text Clinic on synthetic, self-owned cases.

Run: python tests/selftest.py
Artifacts are written outside the submission package to ../g04-validation/.
These are synthetic verification examples, not hidden benchmark cases.
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import sys
import traceback

from PIL import Image, ImageChops, ImageDraw

HERE = Path(__file__).resolve()
SUBMISSION = HERE.parents[1]
WORKSPACE = HERE.parents[2]
sys.path.insert(0, str(SUBMISSION / "scripts"))

from textclinic_lib.common import canonical_text, load_json, save_json, sha256_file  # noqa: E402
from textclinic_lib.contract import contract_mapping, contract_required_fields, mirror_contract  # noqa: E402
from textclinic_lib.fonts import FontManager  # noqa: E402
from textclinic_lib.layout import TextLayoutEngine  # noqa: E402
from textclinic_lib.raster import apply_plan, audit_render, build_prompt, normalize_plan  # noqa: E402
from textclinic_lib.reporting import report_generative  # noqa: E402

for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = WORKSPACE / "g04-validation"
FM = FontManager()
ENGINE = TextLayoutEngine(FM)
STANDARD_CONTRACT = {
    "figure": {"type": "path", "required": True, "value": "figure.png"},
    "labels_check": {"type": "path", "required": True, "value": "labels_check.json"},
}
PASSED: list[str] = []


def stamp(image: Image.Image, text: str, xy: tuple[int, int], size: int, color: tuple[int, int, int],
          role: str = "sans", bold: bool = False, italic: bool = False) -> list[int]:
    """Draw an original label with a real installed font and return its ink bbox."""
    first = next(ch for ch in text if not ch.isspace())
    face = FM.choose(first, role, bold, italic)
    font = FM.font(face, size)
    probe = Image.new("RGBA", (int(font.getlength(text)) + 100, size * 3 + 100), (0, 0, 0, 0))
    ImageDraw.Draw(probe).text((30, 30), text, font=font, fill=(color[0], color[1], color[2], 255))
    box = probe.getbbox()
    assert box is not None
    piece = probe.crop(box)
    x, y = xy
    image.paste((color[0], color[1], color[2]), (x, y, x + piece.width, y + piece.height), piece)
    return [x, y, x + piece.width, y + piece.height]


def prepare(name: str, image: Image.Image, plan: dict, contract: dict | None = None, case_id: str | None = None) -> dict:
    case_dir = ROOT / name
    inp = case_dir / "input"
    work = case_dir / "work"
    out = case_dir / "out"
    for d in (inp, work, out):
        d.mkdir(parents=True, exist_ok=True)
    original = inp / "original.png"
    image.convert("RGB").save(original, format="PNG")
    plan = dict(plan)
    plan.setdefault("case_id", case_id or f"SYNTH-{name}")
    (inp / "task.md").write_text("Synthetic self-test. Use only the exact supplied replacement text.\n", encoding="utf-8")
    save_json(work / "plan.json", plan)
    case = {
        "case_id": plan["case_id"],
        "output_contract": contract or STANDARD_CONTRACT,
        "target_language": plan.get("target_language"),
    }
    save_json(inp / "case.json", case)
    return {"dir": case_dir, "input": inp, "work": work, "out": out, "original": original,
            "plan": work / "plan.json", "case": inp / "case.json", "contract": contract or STANDARD_CONTRACT}


def run_deterministic(ctx: dict, out_name: str = "out", candidate_name: str = "figure.png") -> tuple[int, dict, int, dict, Path]:
    candidate = ctx["dir"] / out_name / candidate_name
    code_apply, record = apply_plan(ctx["plan"], ctx["original"], ctx["work"], candidate)
    out_dir = ctx["dir"] / out_name
    code_audit, result = audit_render(ctx["plan"], ctx["original"], candidate, ctx["work"], out_dir, ctx["case"])
    return code_apply, record, code_audit, result, candidate


def case_map_spelling() -> dict:
    image = Image.new("RGB", (760, 420), "white")
    draw = ImageDraw.Draw(image)
    # Protected protein nodes and connectors surround, but do not intersect, the target.
    draw.rounded_rectangle((455, 36, 680, 130), radius=16, fill=(238, 245, 255), outline=(75, 108, 155), width=2)
    draw.rounded_rectangle((455, 158, 680, 252), radius=16, fill=(238, 248, 241), outline=(75, 135, 100), width=2)
    draw.line((250, 96, 455, 96), fill=(90, 100, 115), width=3)
    draw.line((567, 130, 567, 158), fill=(90, 100, 115), width=3)
    box = stamp(image, "MAPs", (105, 79), 46, (185, 42, 42), bold=True)
    stamp(image, "MAPKs", (490, 64), 40, (42, 88, 158), bold=True)
    stamp(image, "MMPs", (500, 186), 40, (38, 130, 82), bold=True)
    plan = {
        "case_id": "SYNTH-MAPS", "target_language": "en",
        "untouched": [{"text": "MAPKs", "reason": "correct kinase label"}, {"text": "MMPs", "reason": "already correct"}],
        "edits": [{
            "id": "L01", "action": "replace", "old_text": "MAPs", "new_text": "MMPs",
            "bbox": box, "draw_box": [60, 46, 400, 146], "font_size": 46, "role": "sans", "bold": True,
            "color": [185, 42, 42], "max_lines": 1,
        }],
    }
    ctx = prepare("01_maps_spelling", image, plan)
    code_apply, record, code_audit, result, candidate = run_deterministic(ctx)
    assert code_apply == 0 and code_audit == 0 and result["all_verified"] is True, result.get("issues")
    assert result["status"] == "ok" and result["figure"] == "figure.png" and result["labels_check"] == "labels_check.json"
    label = result["labels_check_data"] if "labels_check_data" in result else load_json(ctx["out"] / "labels_check.json")["labels"][0]
    assert label["lines"] == ["MMPs"] and label["verified"] is True and label["old_ink_pixels"] > 0
    assert record["edits"][0]["font"].startswith("Arial") and label["bold"] is True
    assert result["pixel_audit"]["changed_pixels_outside_allowed"] == 0 and result["pixel_audit"]["changed_pixels_total"] > 0
    # Similar labels and every other pixel are identical.
    after = Image.open(candidate).convert("RGB")
    for rect in ((455, 36, 680, 130), (455, 158, 680, 252)):
        assert ImageChops.difference(image.crop(rect), after.crop(rect)).getbbox() is None
    # A single tampered non-target pixel must fail closed.
    polluted = ctx["dir"] / "polluted.png"
    bad = after.copy()
    bad.putpixel((12, 398), (0, 0, 0))
    bad.save(polluted, format="PNG")
    bad_code, bad_result = audit_render(ctx["plan"], ctx["original"], polluted, ctx["work"], ctx["dir"] / "polluted_out", ctx["case"])
    assert bad_code == 2 and bad_result["all_verified"] is False and bad_result["status"] == "needs_review"
    assert bad_result["pixel_audit"]["changed_pixels_outside_allowed"] == 1
    assert load_json(ctx["dir"] / "polluted_out" / "labels_check.json")["all_verified"] is False
    # Prompt is a strict localized edit instruction carrying exact strings.
    norm, issues = normalize_plan(plan, image, ctx["work"], FM)
    assert not issues
    prompt = build_prompt(norm, image)
    assert "MAPs" in prompt and "MMPs" in prompt and "760 x 420" in prompt and "Only the labels listed" in prompt
    PASSED.append("MAPs->MMPs deterministic edit; MAPKs/existing MMPs protected; target font recorded; 1-px pollution rejected; prompt localized")
    return ctx


def case_glossary_chinese() -> None:
    image = Image.new("RGB", (1080, 520), (246, 248, 250))
    draw = ImageDraw.Draw(image)
    nodes = [((28, 48, 338, 162), (255, 236, 220), (150, 90, 60)),
             ((390, 48, 700, 162), (226, 243, 249), (55, 105, 125)),
             ((690, 305, 1038, 438), (233, 246, 230), (65, 120, 70))]
    for rect, fill, outline in nodes:
        draw.rounded_rectangle(rect, radius=24, fill=fill, outline=outline, width=3)
    draw.line((338, 104, 390, 104), fill=(80, 90, 100), width=4)
    draw.line((700, 104, 790, 104), fill=(80, 90, 100), width=4)
    draw.line((790, 104, 790, 305), fill=(80, 90, 100), width=4)
    draw.polygon([(784, 292), (796, 292), (790, 305)], fill=(80, 90, 100))
    b1 = stamp(image, "Macrophage", (62, 93), 30, (78, 46, 30), bold=True)
    b2 = stamp(image, "Apoptosis", (433, 93), 30, (38, 83, 100), bold=True)
    b3 = stamp(image, "ROS", (770, 354), 30, (48, 98, 52), bold=True)
    plan = {
        "case_id": "SYNTH-GLOSSARY-ZH", "target_language": "zh",
        "untouched": [{"text": "arrows and node colors", "reason": "not a text label"}],
        "edits": [
            {"id": "N1", "old_text": "Macrophage", "new_text": "巨噬细胞极化", "bbox": b1, "draw_box": [44, 58, 322, 152], "font_size": 30, "role": "sans", "bold": True, "color": [78, 46, 30]},
            {"id": "N2", "old_text": "Apoptosis", "new_text": "细胞凋亡", "bbox": b2, "draw_box": [408, 58, 682, 152], "font_size": 30, "role": "sans", "bold": True, "color": [38, 83, 100]},
            {"id": "N3", "old_text": "ROS", "new_text": "活性氧（ROS）", "bbox": b3, "draw_box": [708, 320, 1020, 424], "font_size": 30, "role": "sans", "bold": True, "color": [48, 98, 52]},
        ],
    }
    ctx = prepare("02_confirmed_glossary_zh", image, plan)
    ca, rec, ck, result, candidate = run_deterministic(ctx)
    assert ca == 0 and ck == 0 and result["all_verified"], result.get("issues")
    lc = load_json(ctx["out"] / "labels_check.json")
    assert lc["target_language"] == "zh" and lc["verified_count"] == 3
    assert [x["lines"][0] for x in lc["labels"]] == ["巨噬细胞极化", "细胞凋亡", "活性氧（ROS）"]
    assert all(any("YaHei" in f["family"] for f in x["fonts"] if f["family"]) for x in lc["labels"])
    assert result["pixel_audit"]["changed_pixels_outside_allowed"] == 0
    PASSED.append("glossary-driven zh replacement on three colored nodes; mixed CJK/Latin parens rendered; interactions protected")


def case_bilingual() -> None:
    image = Image.new("RGB", (820, 480), (240, 244, 248))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((70, 75, 750, 405), radius=30, fill=(255, 250, 240), outline=(56, 84, 118), width=4)
    # One small membrane receptor icon unrelated to the label.
    draw.ellipse((110, 125, 150, 165), fill=(66, 133, 170), outline=(35, 75, 105), width=2)
    draw.line((130, 165, 130, 225), fill=(66, 100, 130), width=5)
    b = stamp(image, "CD8+ T cell", (275, 210), 34, (27, 48, 80), bold=True)
    plan = {
        "case_id": "SYNTH-BILINGUAL-CD8", "target_language": "bilingual",
        "edits": [{
            "id": "B01", "action": "replace", "old_text": "CD8+ T cell",
            "new_text": "CD8⁺ T cell\nCD8⁺ T 细胞", "bbox": b, "draw_box": [100, 110, 720, 360],
            "font_size": 34, "role": "sans", "bold": True, "color": [27, 48, 80], "max_lines": 2,
            "line_gap_px": 8, "align": "center",
        }],
    }
    ctx = prepare("03_bilingual", image, plan)
    ca, rec, ck, result, candidate = run_deterministic(ctx)
    assert ca == 0 and ck == 0 and result["all_verified"], result.get("issues")
    lc = load_json(ctx["out"] / "labels_check.json")
    x = lc["labels"][0]
    assert x["lines"] == ["CD8⁺ T cell", "CD8⁺ T 细胞"], x["lines"]
    assert x["line_count"] == 2 and x["fonts"] and any("YaHei" in f["family"] for f in x["fonts"])
    assert any(("Arial" in f["family"] or "Segoe UI" in f["family"]) for f in x["fonts"])
    assert x["content_equivalent"] and x["fit"] and x["verified"]
    assert lc["target_language"] == "bilingual" and result["pixel_audit"]["changed_pixels_outside_allowed"] == 0
    # Geometry really occupies two lines and stays inside the node.
    ny0, ny1 = x["measured_ink_bbox"][1], x["measured_ink_bbox"][3]
    assert ny1 - ny0 > x["line_gap_px"] * 2 and ny0 > 110 and ny1 < 360
    PASSED.append("bilingual English-above-Chinese two-line label; Latin and CJK fonts both measured; superscript plus rendered")


def case_scientific_symbols() -> None:
    image = Image.new("RGB", (1560, 640), (251, 252, 247))
    draw = ImageDraw.Draw(image)
    for y in (65, 345):
        draw.line((55, y + 170, 1500, y + 170), fill=(215, 221, 215), width=2)
    specs = [
        ("G1", "a-SMA", "α-SMA", (90, 86), [50, 46, 455, 150]),
        ("G2", "R2 >= 0.95", "R² ≥ 0.95", (570, 86), [515, 46, 1010, 150]),
        ("G3", "10 um", "10 μm", (1100, 86), [1040, 46, 1500, 150]),
        ("G4", "10-6 m2·s-1", "10⁻⁶ m²·s⁻¹", (90, 366), [50, 326, 535, 450]),
        ("G5", "CO2/H2O", "CO₂/H₂O", (680, 366), [610, 326, 1120, 450]),
        ("G6", "37 C", "37 °C", (1240, 366), [1190, 326, 1520, 450]),
    ]
    edits = []
    for ident, old, new, xy, allowed in specs:
        b = stamp(image, old, xy, 36, (24, 38, 57), bold=False)
        edits.append({"id": ident, "old_text": old, "new_text": new, "bbox": b, "draw_box": allowed,
                      "font_size": 36, "role": "sans", "bold": False, "color": [24, 38, 57], "max_lines": 1})
    plan = {"case_id": "SYNTH-UNICODE-SCIENCE", "target_language": "en", "edits": edits}
    ctx = prepare("04_scientific_symbols", image, plan)
    ca, rec, ck, result, candidate = run_deterministic(ctx)
    assert ca == 0 and ck == 0 and result["all_verified"], result.get("issues")
    lc = load_json(ctx["out"] / "labels_check.json")
    got = [x["lines"][0] for x in lc["labels"]]
    assert got == [s[2] for s in specs], got
    assert all(x["verified"] and x["content_equivalent"] and x["fit"] for x in lc["labels"])
    assert result["pixel_audit"]["changed_pixels_outside_allowed"] == 0
    # At least one glyph required per-character font fallback beyond the first face.
    assert any(len(x["fonts"]) >= 2 for x in lc["labels"])
    assert any(any("Arial Unicode" in f["family"] or "Segoe UI" in f["family"] for f in x["fonts"]) for x in lc["labels"])
    PASSED.append("scientific symbols exact: α-SMA, R² ≥ 0.95, μm, 10⁻⁶ m²·s⁻¹, CO₂/H₂O, °C; Unicode fallback measured")


def case_long_title() -> None:
    image = Image.new("RGB", (900, 480), (247, 248, 246))
    draw = ImageDraw.Draw(image)
    draw.line((60, 285, 810, 285), fill=(140, 150, 155), width=3)
    draw.line((60, 285, 60, 65), fill=(140, 150, 155), width=3)
    for i in range(7):
        x = 150 + i * 92
        draw.rectangle((x, 300, x + 50, 390 - i * 9), fill=(73, 144, 170))
    b = stamp(image, "图A：短标题", (110, 96), 38, (29, 37, 44), bold=True)
    long_text = "图A：不同浓度药物处理后细胞存活率变化曲线"
    plan = {
        "case_id": "SYNTH-LONG-TITLE", "target_language": "zh",
        "edits": [{"id": "T01", "old_text": "图A：短标题", "new_text": long_text, "bbox": b,
                   "draw_box": [100, 68, 550, 235], "font_size": 40, "role": "sans", "bold": True,
                   "color": [29, 37, 44], "max_lines": 3, "padding_px": 3}],
    }
    ctx = prepare("05_long_title_wrap", image, plan)
    ca, rec, ck, result, candidate = run_deterministic(ctx)
    assert ca == 0 and ck == 0 and result["all_verified"], result.get("issues")
    lc = load_json(ctx["out"] / "labels_check.json")
    x = lc["labels"][0]
    assert 2 <= len(x["lines"]) <= 3 and "".join(x["lines"]) == long_text
    assert x["content_equivalent"] and x["fit"] and x["within_draw_box"]
    lengths = [len(line) for line in x["lines"]]
    assert max(lengths) / min(lengths) <= 2.2, (x["lines"], lengths)
    # The chosen break follows a natural function-character boundary and prefers legibility over a split word.
    assert x["lines"][0].endswith("后") and x["lines"][1].startswith("细"), x["lines"]
    assert x["size_px"] < 40 and x["size_px"] >= 33
    assert result["pixel_audit"]["changed_pixels_outside_allowed"] == 0
    PASSED.append(f"long Chinese title balanced across {len(x['lines'])} lines at {x['size_px']}px, all characters preserved; chart geometry untouched")


def case_delete_and_failures() -> None:
    image = Image.new("RGB", (1000, 500), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((690, 42, 920, 112), outline=(135, 145, 155), width=2)
    draw.line((75, 425, 610, 425), fill=(90, 100, 112), width=3)
    draw.line((75, 425, 75, 290), fill=(90, 100, 112), width=3)
    for i, h in enumerate((68, 100, 82, 122)):
        draw.rectangle((110 + i * 120, 425 - h, 180 + i * 120, 425), fill=(78, 139, 171))
    b = stamp(image, "p < 0.05", (744, 65), 30, (42, 48, 55), bold=False)
    plan = {"case_id": "SYNTH-DELETE", "target_language": "en",
            "edits": [{"id": "DEL1", "action": "delete", "old_text": "p < 0.05", "new_text": "",
                       "bbox": b, "draw_box": [705, 48, 905, 106], "background": "auto"}]}
    ctx = prepare("06_deletion", image, plan)
    ca, rec, ck, result, candidate = run_deterministic(ctx)
    assert ca == 0 and ck == 0 and result["all_verified"], result.get("issues")
    lc = load_json(ctx["out"] / "labels_check.json")
    x = lc["labels"][0]
    assert x["action"] == "delete" and x["new_text"] == "" and x["lines"] == [] and x["erased"] is True
    assert x["old_ink_pixels"] > 0 and x["verified"] and x["background_matches_reconstruction"]
    after = Image.open(candidate).convert("RGB")
    ex0, ey0, ex1, ey1 = x["erase_box"]
    assert after.crop((ex0, ey0, ex1, ey1)).getextrema() == ((255, 255), (255, 255), (255, 255))
    for strip in ((690, 42, 922, 61), (690, 42, 730, 114), (882, 42, 922, 114), (690, 100, 922, 114)):
        assert ImageChops.difference(image.crop(strip), after.crop(strip)).getbbox() is None, strip
    assert result["pixel_audit"]["changed_pixels_outside_allowed"] == 0
    PASSED.append(f"label deletion removed {x['old_ink_pixels']} old ink pixels to reconstructed background; outline and chart unchanged")

    # Failure 1: target bbox is deliberately blank; deletion must not be certified.
    blank = {"case_id": "SYNTH-EMPTY-DELETE", "target_language": "en",
             "edits": [{"id": "E", "action": "delete", "old_text": "ghost", "new_text": "", "bbox": [500, 230, 620, 270]}]}
    ctx_empty = prepare("07_empty_delete", Image.new("RGB", (800, 360), "white"), blank)
    ce, re, ke, res_e, _ = run_deterministic(ctx_empty)
    assert ce == 2 and ke == 2 and res_e["all_verified"] is False
    xe = load_json(ctx_empty["out"] / "labels_check.json")["labels"][0]
    assert xe["old_ink_pixels"] == 0 and xe["verified"] is False and xe["erased"] is False
    assert any("no old ink" in issue or "no detectable old ink" in issue for issue in xe["issues"] + res_e["issues"])
    PASSED.append("blank-region deletion rejected with old_ink_pixels=0 and verified=false")

    # Failure 2: impossible layout/readable-size constraints must keep the original label.
    small = Image.new("RGB", (640, 320), "white")
    sb = stamp(small, "X", (95, 104), 36, (25, 30, 35), bold=False)
    impossible = {"case_id": "SYNTH-IMPOSSIBLE", "target_language": "zh",
                  "edits": [{"id": "FIT", "old_text": "X", "new_text": "图A：不同浓度药物处理后细胞存活率变化曲线",
                             "bbox": sb, "draw_box": [80, 86, 240, 158], "font_size": 40, "min_font_size": 30, "max_lines": 3}]}
    ctx_fit = prepare("08_impossible_fit", small, impossible)
    cf, rf, kf, res_f, cand_f = run_deterministic(ctx_fit)
    assert cf == 2 and kf == 2 and rf["edits"][0]["fit"] is False and rf["edits"][0]["verified"] is False
    assert rf["edits"][0]["issues"] and res_f["all_verified"] is False
    assert ImageChops.difference(Image.open(ctx_fit["original"]).convert("RGB"), Image.open(cand_f).convert("RGB")).getbbox() is None
    PASSED.append("over-constrained long text fails closed; candidate retains original pixels instead of erasing the label")

    # Failure 3: target language en conflicts with a Chinese replacement. Apply renders it, audit must reject it.
    langimg = Image.new("RGB", (560, 280), "white")
    lb = stamp(langimg, "Cell", (120, 112), 34, (28, 36, 48), bold=True)
    wronglang = {"case_id": "SYNTH-WRONG-LANG", "target_language": "en",
                 "edits": [{"id": "LANG", "old_text": "Cell", "new_text": "细胞", "bbox": lb,
                            "draw_box": [70, 70, 390, 190], "font_size": 34, "bold": True}]}
    ctx_lang = prepare("09_language_conflict", langimg, wronglang)
    cl, rl, kl, res_l, _ = run_deterministic(ctx_lang)
    assert cl == 0 and kl == 2 and res_l["all_verified"] is False and res_l["status"] == "needs_review"
    xl = load_json(ctx_lang["out"] / "labels_check.json")["labels"][0]
    assert xl["verified"] is False and any("target_language=en" in issue for issue in xl["issues"])
    PASSED.append("language gate rejects Han replacement when target_language=en; artifacts remain honest needs_review")


def case_contracts() -> None:
    ctx = {"case_id": "C42", "status": "ok", "all_verified": True, "target_language": "bilingual",
           "figure": "custom/edited.png", "labels_check": "checks/labels.json",
           "labels_check_data": {"labels": [{"id": "a"}], "total_labels": 0, "verified_count": False, "failed_count": 0},
           "pixel_audit": {"changed_pixels_outside_allowed": 0}, "edit_method": "test", "warnings": [], "limitations": [], "issues": [], "summary": "s",
           "zero": 0, "flag": False}
    direct = {"figure": {"type": "path", "required": True, "value": "figure.png"},
              "labels_check": {"type": "path", "required": True, "value": "labels_check.json"}}
    m, u = mirror_contract(direct, ctx)
    assert m == {"figure": "figure.png", "labels_check": "labels_check.json"} and not u
    reqs = {"required": ["case_id", "status", "output_image", "labels_check"]}
    assert set(contract_mapping(reqs)) == {"case_id", "status", "output_image", "labels_check"}
    m, u = mirror_contract(reqs, ctx)
    assert m["case_id"] == "C42" and m["output_image"] == "custom/edited.png" and not u
    wrapped = {"fields": {"case_id": {"type": "string"}, "updated_figure": {"type": "path", "value": "edited.png"},
                          "label_audit": {"type": "path", "value": "audit.json"}}}
    m, u = mirror_contract(wrapped, ctx)
    assert m == {"case_id": "C42", "updated_figure": "edited.png", "label_audit": "audit.json"} and not u
    schema = {"type": "object", "properties": {"case_id": {"type": "string"}, "status": {"type": "string"},
                                                "output_image": {"type": "string"}, "optional_note": {"type": "string"}},
              "required": ["case_id", "status", "output_image", "labels_check"]}
    # Required names absent from properties are still declared output fields.
    assert contract_required_fields(schema) == {"case_id", "status", "output_image", "labels_check"}
    m, u = mirror_contract(schema, ctx)
    assert not u and m["output_image"] == "custom/edited.png" and m["labels_check"] == "checks/labels.json"
    assert m["optional_note"] is None  # optional declared property mirrored without failing completeness
    assert "required" not in m and "properties" not in m and "type" not in m
    scalars = {"fields": {"zero": {"type": "integer"}, "flag": {"type": "boolean"}, "note": {"type": "string", "required": False}}}
    m, u = mirror_contract(scalars, ctx)
    assert m == {"zero": 0, "flag": False, "note": None} and not u, (m, u)
    nested = {"fields": {"case_id": {"type": "string"},
                         "outputs": {"type": "object", "properties": {"figure": {"type": "path"}, "labels_check": {"type": "path"}}}}}
    m, u = mirror_contract(nested, ctx)
    assert m["outputs"] == {"figure": "custom/edited.png", "labels_check": "checks/labels.json"} and not u
    # An unknown mandatory custom field is visible as null and cannot silently pass.
    unknown = {"fields": {"case_id": {"type": "string"}, "experimental_metric": {"type": "number"}}}
    m, u = mirror_contract(unknown, ctx)
    assert m["experimental_metric"] is None and u == ["experimental_metric"]
    PASSED.append("output_contract forms: direct paths, required list, fields wrapper, JSON Schema, nested outputs, optional props; 0/False preserved")


def case_generative() -> None:
    ctx = ROOT / "01_maps_spelling"
    orig = ctx / "input" / "original.png"
    cand = ctx / "out" / "figure.png"
    plan = ctx / "work" / "plan.json"
    case = ctx / "input" / "case.json"
    good_obs = {"model": "synthetic-readback-test", "attempts": 1, "labels": [{
        "id": "L01", "actual_observed": "MMPs", "method": "visual_readback",
        "evidence": "Read central red label at 200% zoom; letters M-M-P-s are clear.", "layout_ok": True,
    }]}
    obs_path = ROOT / "generative_good_obs.json"
    save_json(obs_path, good_obs)
    out_good = ROOT / "10_generative_good"
    code, result = report_generative(plan, orig, cand, obs_path, out_good / "work", out_good, case)
    assert code == 0 and result["all_verified"] is True and result["edit_method"] == "localized_image_edit_model", result.get("issues")
    lc = load_json(out_good / "labels_check.json")
    x = lc["labels"][0]
    assert x["actual_observed"] == "MMPs" and x["verified"] is True and x["status"] == "pass"
    assert x["font"] is None and x["measured_ink_bbox"] is None and x["ocr_readback"] is None
    assert (out_good / "figure.png").is_file() and sha256_file(out_good / "figure.png") == sha256_file(cand)
    assert result["pixel_audit"]["measurement_method"] == "pillow_rgba_difference"
    assert result["pixel_audit"]["changed_pixels_outside_allowed"] == 0

    bad_obs = {"labels": [{"id": "L01", "actual_observed": "MAPs", "method": "visual_readback",
                            "evidence": "Central label still reads MAPs.", "layout_ok": True}]}
    bad_path = ROOT / "generative_bad_obs.json"
    save_json(bad_path, bad_obs)
    out_bad = ROOT / "11_generative_mismatch"
    code_b, result_b = report_generative(plan, orig, cand, bad_path, out_bad / "work", out_bad, case)
    assert code_b == 2 and result_b["all_verified"] is False and result_b["status"] == "needs_review"
    xb = load_json(out_bad / "labels_check.json")["labels"][0]
    assert xb["actual_observed"] == "MAPs" and xb["verified"] is False and xb["status"] == "fail"

    unknown_obs = {"labels": [{"id": "L01", "actual_observed": None, "method": "visual_readback", "evidence": "blurred, unreadable"}]}
    unk_path = ROOT / "generative_unknown_obs.json"
    save_json(unk_path, unknown_obs)
    out_unk = ROOT / "12_generative_unknown"
    code_u, result_u = report_generative(plan, orig, cand, unk_path, out_unk / "work", out_unk, case)
    assert code_u == 2 and result_u["all_verified"] is False
    xu = load_json(out_unk / "labels_check.json")["labels"][0]
    assert xu["actual_observed"] is None and xu["verified"] is False and xu["status"] == "unknown" and xu["layout_ok"] is None
    PASSED.append("generative reporting: actual candidate copy + independent pixel diff; verified readback accepted; mismatched and unknown readbacks fail honestly without fabricated font/bbox")


def main() -> int:
    if ROOT.exists():
        shutil.rmtree(ROOT)
    ROOT.mkdir(parents=True)
    cases = [case_map_spelling, case_glossary_chinese, case_bilingual, case_scientific_symbols,
             case_long_title, case_delete_and_failures, case_contracts, case_generative]
    failed = 0
    for fn in cases:
        try:
            fn()
        except Exception:
            failed += 1
            print(f"FAIL {fn.__name__}", file=sys.stderr)
            traceback.print_exc()
    print(f"SELFTEST {len(cases) - failed}/{len(cases)} groups passed; {len(PASSED)} checks reported")
    for line in PASSED:
        print(f"PASS {line}")
    print(f"Artifacts: {ROOT}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
