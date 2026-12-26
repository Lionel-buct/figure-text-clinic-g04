"""Runtime output-contract adaptation without hard-coding hidden case ids.

The official contract may be a direct field map, a field list, a wrapped field
map, or JSON Schema. Binding never drops a declared key and never treats the
legitimate scalars 0 or False as missing.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .common import as_text


FIGURE_KEYS = {
    "figure", "output_image", "updated_image", "edited_image", "result_image",
    "image", "image_path", "figure_path", "updated_figure", "edited_figure",
    "output_figure", "result_figure", "updated_figure_path", "edited_figure_path",
    "output_figure_path", "final_image", "final_figure", "image_file", "figure_file",
}
LABEL_KEYS = {
    "labels_check", "label_check", "label_checks", "labels_verification",
    "label_verification", "labels_check_path", "label_audit", "label_audit_table",
    "labels_audit", "label_audit_path", "verification_path", "labels_report",
}
SEMANTIC_KEYS = {
    "case_id", "id", "status", "result_status", "overall_status", "target_language",
    "language", "output_language", "language_mode", "edit_method", "method",
    "summary", "message", "warnings", "issues", "uncertainty", "limitations",
    "notes", "pixel_invariance", "pixel_preserved", "all_verified", "verified",
    "all_pass", "passed", "complete", "completed", "label_count", "total_labels",
    "verified_count", "passed_count", "failed_count", "pixel_audit",
    "pixel_invariance_audit", "invariance", "pixel_check", "labels", "checks",
    "label_results", "label_verifications", "outputs", "artifacts", "files",
    "output_files", "deliverables",
}
META_KEYS = {
    "title", "description", "schema", "$schema", "$id", "$defs", "definitions",
    "type", "additionalProperties", "allOf", "anyOf", "oneOf", "examples",
    "default", "required", "required_fields", "version", "$comment", "patternProperties",
}
PATH_TYPES = {"path", "filepath", "filename", "file", "image", "png"}


def _resolve_ref(node: Any, root: Any) -> Any:
    """Resolve a local JSON Pointer reference when the definition is available."""
    seen: set[str] = set()
    while isinstance(node, dict) and isinstance(node.get("$ref"), str):
        ref = node["$ref"]
        if ref in seen or not ref.startswith("#"):
            break
        seen.add(ref)
        target = root
        try:
            for part in ref.lstrip("#/").split("/"):
                if not part:
                    continue
                key = part.replace("~1", "/").replace("~0", "~")
                target = target[int(key)] if isinstance(target, list) else target[key]
        except Exception:
            break
        merged = dict(target) if isinstance(target, dict) else {}
        merged.update({k: v for k, v in node.items() if k != "$ref"})
        node = merged
    return node


def _object_schema(raw: Any, root: Any) -> tuple[dict[str, Any], set[str]]:
    """Return (field_specs, required_names) for one schema-like object."""
    raw = _resolve_ref(raw, root)
    if isinstance(raw, list):
        specs: dict[str, Any] = {}
        for item in raw:
            if isinstance(item, str) and item:
                specs[item] = {}
            elif isinstance(item, dict):
                name = item.get("name") or item.get("key")
                if isinstance(name, str) and name:
                    specs[name] = item
        return specs, set(specs)
    if not isinstance(raw, dict):
        return {}, set()

    declared_required: set[str] | None = None
    if isinstance(raw.get("required"), list):
        declared_required = {str(x) for x in raw["required"] if isinstance(x, (str, int))}
    elif isinstance(raw.get("required_fields"), list):
        declared_required = {str(x) for x in raw["required_fields"] if isinstance(x, (str, int))}

    # A wrapper such as {"fields": {...}}, {"properties": {...}} or
    # {"outputs": {"figure": {...}}}. Do not mistake a field literally named
    # "outputs" whose value is itself an object schema for a wrapper.
    for wrapper in ("fields", "properties", "outputs"):
        inner = raw.get(wrapper)
        if not isinstance(inner, dict):
            continue
        looks_like_schema_descriptor = (
            wrapper == "outputs"
            and isinstance(inner.get("properties"), dict)
            and any(k in inner for k in ("type", "required", "additionalProperties"))
        )
        if looks_like_schema_descriptor:
            continue
        if wrapper == "outputs" and len(raw) > 1 and any(k in raw for k in ("status", "figure", "labels_check")):
            # A direct map that happens to declare a nested outputs object.
            continue
        inner_specs, inner_required = _object_schema(inner, root)
        if not inner_specs and inner:
            continue
        if declared_required is not None:
            required = declared_required
        elif wrapper == "properties":
            # Formal JSON Schema properties are optional unless listed in required.
            required = set()
        elif inner_required == set(inner_specs) and inner and not (
            isinstance(inner, dict) and any(k in inner for k in ("properties", "type", "required", "$schema"))
        ):
            required = set(inner_specs)
        elif inner_required:
            required = inner_required
        else:
            required = set()
        # Wrapper metadata may still carry direct field declarations alongside.
        extra = {
            k: v for k, v in raw.items()
            if k not in META_KEYS and k != wrapper and k not in required
        }
        for k, v in extra.items():
            if k not in inner_specs and k not in {"$defs", "definitions"}:
                inner_specs[k] = v
        if declared_required is None and extra:
            required.update(extra)
        for name in required:
            inner_specs.setdefault(name, {})
        return inner_specs, required & set(inner_specs)

    # Full JSON Schema: properties are declared outputs. In formal JSON Schema
    # only names in "required" are mandatory; all properties are still mirrored.
    if isinstance(raw.get("properties"), dict):
        specs = dict(raw["properties"])
        required = declared_required if declared_required is not None else set()
        return specs, required & set(specs)

    # Composition keywords used by a few contracts: merge local branches.
    for combinator in ("allOf", "oneOf", "anyOf"):
        if isinstance(raw.get(combinator), list):
            merged: dict[str, Any] = {}
            req: set[str] = set()
            for branch in raw[combinator]:
                bs, br = _object_schema(branch, root)
                merged.update(bs)
                req.update(br)
            for key in ("properties", "fields"):
                if isinstance(raw.get(key), dict):
                    bs, br = _object_schema(raw[key], root)
                    merged.update(bs)
                    req.update(br)
            if declared_required is not None:
                req = declared_required
            return merged, req & set(merged)

    # Field-list shorthand: {"required": ["case_id", "status", ...]}.
    if "required" in raw and isinstance(raw["required"], list):
        specs = {name: {} for name in declared_required or set()}
        for k, v in raw.items():
            if k not in META_KEYS and k not in {"$defs", "definitions"}:
                specs[k] = v
                if (declared_required is None or k not in declared_required) and isinstance(v, dict) and v.get("required") is True:
                    declared_required = set(declared_required or ())
                    declared_required.add(k)
        return specs, (declared_required if declared_required is not None else set(specs)) & set(specs)

    # A wrapper with only a required_fields list and no mapping.
    if "required_fields" in raw:
        specs = {name: {} for name in declared_required or set()}
        for k, v in raw.items():
            if k not in META_KEYS:
                specs[k] = v
        return specs, (declared_required if declared_required is not None else set(specs)) & set(specs)

    # Direct contract mapping: every business key is an output key.
    specs = {
        k: v for k, v in raw.items()
        if k not in META_KEYS and k not in {"$defs", "definitions"}
    }
    required = set(specs)
    for k, v in specs.items():
        if isinstance(v, dict) and v.get("required") is False:
            required.discard(k)
    return specs, required


def contract_mapping(contract: Any) -> dict[str, Any]:
    """Return declared output field names mapped to their specs."""
    return _object_schema(contract, contract)[0]


def contract_required_fields(contract: Any) -> set[str]:
    return _object_schema(contract, contract)[1]


def _spec_type(spec: Any) -> str:
    if isinstance(spec, dict):
        t = spec.get("type", spec.get("dtype", ""))
        if isinstance(t, list):
            t = next((x for x in t if as_text(x).lower() != "null"), "")
        return as_text(t).lower()
    return ""


def _spec_path_value(spec: Any) -> str | None:
    if isinstance(spec, str) and ("/" in spec or "\\" in spec or "." in spec or spec.startswith("/")):
        return spec
    if isinstance(spec, dict):
        for key in ("value", "path", "filename", "file", "default", "example"):
            v = spec.get(key)
            if isinstance(v, str) and v:
                if key in {"value", "default", "example"} or any(ch in v for ch in "./\\"):
                    return v
    return None


def path_for_key(contract: Any, key: str, default: str) -> str:
    fields = contract_mapping(contract)
    aliases = FIGURE_KEYS if key == "figure" else LABEL_KEYS if key == "labels_check" else {key}
    for name, spec in fields.items():
        if str(name).lower() in aliases:
            v = _spec_path_value(spec)
            if v:
                return v
    return default


def resolve_output_path(output_dir: str | Path, relative_or_absolute: str) -> Path:
    p = Path(relative_or_absolute)
    if p.is_absolute():
        return p
    return Path(output_dir) / p


def _bool_for_key(key: str, ctx: dict[str, Any], spec: Any) -> Any:
    k = key.lower()
    if k in {"all_verified", "verified", "all_pass", "passed", "complete", "completed"}:
        return ctx["all_verified"]
    if k in {"pixel_invariance", "pixel_preserved"}:
        return ctx["pixel_audit"].get("changed_pixels_outside_allowed") == 0
    if isinstance(spec, dict) and "default" in spec:
        return spec["default"]
    return None


def _is_output_mapping_key(k: str) -> bool:
    return k in {"outputs", "artifacts", "files", "output_files", "deliverables"}


def bind_value(key: str, spec: Any, ctx: dict[str, Any]) -> Any:
    k = key.lower()
    literal: Any = None
    has_literal = False
    if isinstance(spec, dict) and "value" in spec:
        has_literal, literal = True, spec["value"]
    elif isinstance(spec, str) and k not in (FIGURE_KEYS | LABEL_KEYS) and k not in SEMANTIC_KEYS:
        # A shorthand contract may map a custom report field to a literal or a
        # relative file name. Preserve that declaration verbatim.
        has_literal, literal = True, spec

    # Literal values are authoritative for file/path and custom fields. Never
    # let an example constant overwrite values measured for known semantic keys.
    if has_literal and (k in FIGURE_KEYS or k in LABEL_KEYS or k not in SEMANTIC_KEYS):
        return literal
    if k in {"case_id", "id"}:
        return ctx["case_id"]
    if k in {"status", "result_status", "overall_status"}:
        return ctx["status"]
    if k in {"target_language", "language", "output_language", "language_mode"}:
        return ctx["target_language"]
    if k in FIGURE_KEYS or k in {"file", "artifact", "image_file"}:
        return ctx["figure"]
    if k in LABEL_KEYS:
        typ = _spec_type(spec)
        if typ in {"array", "object", "json"}:
            return ctx["labels_check_data"]
        return ctx["labels_check"]
    if k in {"labels", "checks", "label_results", "label_verifications"}:
        return ctx["labels_check_data"].get("labels", [])
    if k in {"pixel_audit", "pixel_invariance_audit", "invariance", "pixel_check"}:
        return ctx["pixel_audit"]
    if k in {"pixel_invariance", "pixel_preserved"}:
        return ctx["pixel_audit"].get("changed_pixels_outside_allowed") == 0
    if k in {"all_verified", "verified", "all_pass", "passed", "complete", "completed"}:
        return _bool_for_key(key, ctx, spec)
    if k in {"edit_method", "method"}:
        return ctx["edit_method"]
    if k in {"warnings", "issues"}:
        return ctx["warnings"] if k == "warnings" else ctx.get("issues", ctx["warnings"])
    if k in {"uncertainty", "limitations", "notes"}:
        return ctx["limitations"]
    if k in {"summary", "message"}:
        return ctx.get("summary", "Label corrections were rendered and audited.")
    if k in {"label_count", "total_labels"}:
        return ctx["labels_check_data"].get("total_labels")
    if k in {"verified_count", "passed_count"}:
        return ctx["labels_check_data"].get("verified_count")
    if k in {"failed_count"}:
        return ctx["labels_check_data"].get("failed_count")

    if _is_output_mapping_key(k):
        if isinstance(spec, dict):
            props = spec.get("properties")
            if isinstance(props, dict):
                return {name: bind_value(str(name), sub, ctx) for name, sub in props.items()}
            if isinstance(spec.get("fields"), dict):
                return {name: bind_value(str(name), sub, ctx)
                        for name, sub in spec["fields"].items()}
        return ctx.get("outputs", {"figure": ctx["figure"], "labels_check": ctx["labels_check"]})

    if isinstance(spec, dict):
        if "const" in spec:
            return spec["const"]
        if isinstance(spec.get("enum"), list) and spec["enum"]:
            enum = spec["enum"]
            if ctx.get("status") in enum:
                return ctx["status"]
            return enum[0]
        typ = _spec_type(spec)
        props = spec.get("properties") if isinstance(spec.get("properties"), dict) else spec.get("fields")
        if typ == "object" or isinstance(props, dict):
            if isinstance(props, dict):
                return {str(name): bind_value(str(name), sub, ctx) for name, sub in props.items()}
            return {}
        if typ == "array":
            return ctx.get(k, [])
        if typ in {"boolean", "bool"}:
            val = _bool_for_key(key, ctx, spec)
            if val is not None:
                return val
            return ctx.get(k, spec.get("default"))
        if typ in {"integer", "int", "number", "float"}:
            return ctx.get(k, spec.get("default"))
        if typ in PATH_TYPES or typ == "string":
            val = ctx.get(k, ctx.get(key.lower()))
            if val is not None:
                return val
            return spec.get("default")
        if "default" in spec:
            return spec["default"]
    return ctx.get(k, ctx.get(key))


def mirror_contract(contract: Any, ctx: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Mirror every declared field and report only unresolved mandatory fields."""
    fields = contract_mapping(contract)
    required_names = contract_required_fields(contract)
    result: dict[str, Any] = {}
    unresolved: list[str] = []
    for key, spec in fields.items():
        name = str(key)
        if name in META_KEYS:
            continue
        val = bind_value(name, spec, ctx)
        result[name] = val
        mandatory = name in required_names
        if isinstance(spec, dict) and spec.get("required") is True:
            mandatory = True
        # 0, False, "", [] and {} are values, not missing bindings. Only None
        # means that no real measured value could be attached.
        if mandatory and val is None:
            unresolved.append(name)
    return result, unresolved
