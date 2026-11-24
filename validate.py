"""Static validation of A2UI v1.0 component lists against the registered catalogs. Pure.

Produces renderer ``error`` payloads (``renderer_to_agent.json``) without blocking rendering:
the renderer still draws what it can, and the agent gets precise errors to correct itself
(the "prompt -> generate -> validate" loop of the spec).

Checks, per component (``path`` is relative to the envelope, e.g. ``/components/3/text``):

* ``VALIDATION_FAILED``: missing ``id`` / ``component``, an ``id`` that is not a UAX #31
  identifier, the reserved ``Surface`` type, a type the resolved catalog does not define, a
  missing required property, an unknown property, a literal of the wrong type, or a literal
  outside an ``enum``;
* ``INTEGRITY_ERROR``: the same ``id`` twice in one batch;
* ``CATALOG_NOT_FOUND``: a component ``@catalogId`` the renderer does not know;
* ``UNALLOWED_PARENT`` / ``UNALLOWED_CHILD``: catalog ``allowedParents`` / ``allowedChildren``.
"""
from __future__ import annotations

from typing import Any, Iterable, Optional

from . import catalog as _catalog

ENVELOPE_KEYS = frozenset({"id", "component", "@catalogId", "@accessibility", "@metadata"})
# v0.8 / v0.9 property names the renderer still accepts for robustness; reported as unknown in
# strict v1.0 terms would only be noise, so they are tolerated silently.
LEGACY_KEYS = frozenset({"usageHint", "textFieldType", "selections", "maxAllowedSelections", "minValue",
                         "maxValue", "primary", "style", "description"})


def error(code: str, surface_id: str, message: str, path: Optional[str] = None) -> dict:
    """A ``renderer_to_agent`` error envelope."""
    body: dict[str, Any] = {"code": code, "surfaceId": surface_id, "message": message}
    if path is not None:
        body["path"] = path
    return {"version": _catalog.PROTOCOL_VERSION, "error": body}


def _is_identifier(value: str) -> bool:
    return isinstance(value, str) and value.isidentifier()


def _kind_of(schema: Any) -> str:
    if not isinstance(schema, dict):
        return "any"
    ref = str(schema.get("$ref") or "")
    for name in ("DynamicStringList", "DynamicString", "DynamicNumber", "DynamicBoolean", "DynamicValue",
                 "ChildList", "Child", "ComponentId", "Action"):
        if ref.endswith("/" + name):
            return name
    for sub in schema.get("allOf") or []:
        k = _kind_of(sub)
        if k != "any":
            return k
    return str(schema.get("type") or "any")


def _dynamic(value: Any) -> bool:
    return isinstance(value, dict) and ("@path" in value or "@call" in value)


def _type_ok(kind: str, value: Any) -> bool:
    if _dynamic(value) and kind.startswith("Dynamic"):
        return True
    if kind == "DynamicString":
        return isinstance(value, str)
    if kind == "DynamicNumber":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if kind == "DynamicBoolean":
        return isinstance(value, bool)
    if kind == "DynamicStringList":
        return isinstance(value, list) and all(isinstance(v, str) for v in value)
    if kind in ("Child", "ComponentId"):
        return isinstance(value, str)
    if kind == "ChildList":
        return (isinstance(value, list) and all(isinstance(v, str) for v in value)) or (
            isinstance(value, dict) and "componentId" in value and "path" in value)
    if kind == "Action":
        return isinstance(value, dict) and len(set(value) & {"event", "functionCall"}) == 1
    if kind == "string":
        return isinstance(value, str)
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if kind == "array":
        return isinstance(value, list)
    if kind == "object":
        return isinstance(value, dict)
    return True


def _props(cat: _catalog.Catalog, name: str) -> dict:
    schema = (cat.raw.get("components") or {}).get(name) or {}
    props: dict = {}
    for part in [schema, *[p for p in schema.get("allOf") or [] if isinstance(p, dict)]]:
        props.update(part.get("properties") or {})
    props.pop("component", None)
    return props


def _children(comp: dict) -> list[str]:
    out: list[str] = []
    kids = comp.get("children")
    if isinstance(kids, list):
        out += [k for k in kids if isinstance(k, str)]
    elif isinstance(kids, dict) and isinstance(kids.get("componentId"), str):
        out.append(kids["componentId"])
    for key in ("child", "trigger", "content"):
        if isinstance(comp.get(key), str):
            out.append(comp[key])
    for tab in comp.get("tabs") or []:
        if isinstance(tab, dict) and isinstance(tab.get("child"), str):
            out.append(tab["child"])
    return out


def validate_components(components: Any, *, surface_id: str, surface_catalog: str,
                        catalogs: Optional[dict] = None, existing: Iterable[dict] = ()) -> list[dict]:
    """Errors for one ``components`` list (``existing`` = the surface's other components)."""
    catalogs = catalogs or _catalog.DEFAULT_CATALOGS
    errs: list[dict] = []
    if not isinstance(components, list):
        return [error("VALIDATION_FAILED", surface_id, "components must be a list", "/components")]
    seen: dict[str, int] = {}
    by_id: dict[str, dict] = {str(c.get("id")): c for c in existing if isinstance(c, dict)}
    for i, comp in enumerate(components):
        base = f"/components/{i}"
        if not isinstance(comp, dict):
            errs.append(error("VALIDATION_FAILED", surface_id, "component must be an object", base))
            continue
        cid = comp.get("id")
        if cid in (None, ""):
            errs.append(error("VALIDATION_FAILED", surface_id, "component is missing its id", base + "/id"))
            continue
        if str(cid) in seen:
            errs.append(error("INTEGRITY_ERROR", surface_id, f"duplicate component id {cid!r} in one batch", base + "/id"))
        seen[str(cid)] = i
        by_id[str(cid)] = comp
        if not _is_identifier(str(cid)):
            errs.append(error("VALIDATION_FAILED", surface_id,
                              f"id {cid!r} is not a UAX #31 identifier (use letters, digits and _)", base + "/id"))
        kind = comp.get("component")
        if not isinstance(kind, str) or not kind:
            errs.append(error("VALIDATION_FAILED", surface_id, "component is missing its type", base + "/component"))
            continue
        if kind == "Surface":
            errs.append(error("VALIDATION_FAILED", surface_id, "'Surface' is reserved and cannot be sent", base + "/component"))
            continue
        cat_id = str(comp.get("@catalogId") or surface_catalog)
        cat = catalogs.get(cat_id)
        if cat is None:
            if comp.get("@catalogId"):
                errs.append(error("CATALOG_NOT_FOUND", surface_id, f"unknown catalog {cat_id}", base + "/@catalogId"))
            continue  # the surface-level CATALOG_NOT_FOUND is reported once by the caller
        cdef = cat.components.get(kind)
        if cdef is None:
            errs.append(error("VALIDATION_FAILED", surface_id, f"unknown component type {kind} in catalog {cat_id}",
                              base + "/component"))
            continue
        props = _props(cat, kind)
        for req in cdef.required:
            if req not in comp:
                errs.append(error("VALIDATION_FAILED", surface_id, f"{kind} requires '{req}'", f"{base}/{req}"))
        for key, value in comp.items():
            if key in ENVELOPE_KEYS or key in LEGACY_KEYS:
                continue
            if key == "@checks":
                if not cdef.checkable:
                    errs.append(error("VALIDATION_FAILED", surface_id, f"{kind} does not support @checks", f"{base}/@checks"))
                continue
            if key not in props:
                errs.append(error("VALIDATION_FAILED", surface_id, f"unknown property '{key}' for {kind}", f"{base}/{key}"))
                continue
            pkind = _kind_of(props[key])
            if not _type_ok(pkind, value):
                errs.append(error("VALIDATION_FAILED", surface_id, f"'{key}' of {kind} expects {pkind}", f"{base}/{key}"))
            elif key in cdef.enums and isinstance(value, str) and value not in cdef.enums[key]:
                errs.append(error("VALIDATION_FAILED", surface_id,
                                  f"'{key}' of {kind} must be one of {', '.join(cdef.enums[key])}", f"{base}/{key}"))
    # composition constraints declared by catalogs (allowedParents / allowedChildren)
    for i, comp in enumerate(components):
        if not isinstance(comp, dict) or not isinstance(comp.get("component"), str):
            continue
        parent_cat = catalogs.get(str(comp.get("@catalogId") or surface_catalog))
        schema = ((parent_cat.raw.get("components") or {}).get(comp["component"]) if parent_cat else None) or {}
        allowed_children = schema.get("allowedChildren")
        for child_id in _children(comp):
            child = by_id.get(child_id)
            if not child:
                continue
            ckind = child.get("component")
            child_cat = catalogs.get(str(child.get("@catalogId") or surface_catalog))
            cschema = ((child_cat.raw.get("components") or {}).get(ckind) if child_cat else None) or {}
            allowed_parents = cschema.get("allowedParents")
            if isinstance(allowed_parents, list) and comp["component"] not in allowed_parents:
                errs.append(error("UNALLOWED_PARENT", surface_id, f"{ckind} cannot be placed inside {comp['component']}",
                                  f"/components/{i}"))
            if isinstance(allowed_children, list) and ckind not in allowed_children:
                errs.append(error("UNALLOWED_CHILD", surface_id, f"{comp['component']} cannot contain {ckind}",
                                  f"/components/{i}"))
    return errs
