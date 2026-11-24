"""A2UI catalogs known to this renderer: loading, lookup and the capabilities advertisement.

Pure module (reads two JSON files shipped with the plugin at import time, nothing else).

A catalog definition uses the A2UI v1.0 ``catalog_definition.json`` shape (components and
functions described as JSON Schema). This module only extracts what the renderer needs to make
decisions: per component the required and enumerated properties and whether it is ``Checkable``;
per function its ``returnType``, ``allowedCallers``, ``requiresUserActivation`` and argument names.

Two catalogs are registered:

* the A2UI v1.0 **basic catalog** (``catalogs/basic_catalog_v1_0.json``, vendored unmodified);
* this plugin's **Slack catalog** (``catalogs/slack_catalog_v1_0.json``): a ``Table`` component
  and the Slack-side functions an agent may call with ``callRendererFunction``.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

PROTOCOL_VERSION = "1.0"
BASIC_CATALOG_ID = "https://a2ui.org/specification/v1_0/catalogs/basic/catalog.json"
SLACK_CATALOG_ID = "https://github.com/kimjisub/hermes-a2ui-slack/catalogs/slack/v1/catalog.json"

_HERE = Path(__file__).resolve().parent / "catalogs"


@dataclass
class ComponentDef:
    name: str
    required: tuple[str, ...] = ()
    enums: dict[str, tuple[str, ...]] = field(default_factory=dict)
    properties: tuple[str, ...] = ()
    checkable: bool = False


@dataclass
class FunctionDef:
    name: str
    return_type: str = "any"
    allowed_callers: str = "rendererOnly"
    requires_user_activation: bool = False
    args: tuple[str, ...] = ()
    required_args: tuple[str, ...] = ()
    min_items: dict[str, int] = field(default_factory=dict)


@dataclass
class Catalog:
    catalog_id: str
    components: dict[str, ComponentDef]
    functions: dict[str, FunctionDef]
    raw: dict


def _schema_parts(schema: dict) -> list[dict]:
    parts = [schema]
    for sub in schema.get("allOf") or []:
        if isinstance(sub, dict):
            parts.append(sub)
    return parts


def _component_def(name: str, schema: dict) -> ComponentDef:
    required: list[str] = []
    props: dict[str, Any] = {}
    checkable = False
    for part in _schema_parts(schema):
        if str(part.get("$ref") or "").endswith("/Checkable"):
            checkable = True
        required += [r for r in part.get("required") or [] if isinstance(r, str)]
        props.update(part.get("properties") or {})
    enums = {k: tuple(v["enum"]) for k, v in props.items() if isinstance(v, dict) and isinstance(v.get("enum"), list)}
    return ComponentDef(name=name, required=tuple(dict.fromkeys(r for r in required if r != "component")),
                        enums=enums, properties=tuple(k for k in props if k != "component"), checkable=checkable)


def _function_def(name: str, schema: dict) -> FunctionDef:
    args_schema = ((schema.get("properties") or {}).get("args") or {})
    arg_props = args_schema.get("properties") or {}
    min_items = {k: int(v["minItems"]) for k, v in arg_props.items() if isinstance(v, dict) and "minItems" in v}
    return FunctionDef(
        name=name, return_type=str(schema.get("returnType") or "any"),
        allowed_callers=str(schema.get("allowedCallers") or "rendererOnly"),
        requires_user_activation=bool(schema.get("requiresUserActivation")),
        args=tuple(arg_props), required_args=tuple(args_schema.get("required") or ()), min_items=min_items)


def parse_catalog(raw: dict) -> Catalog:
    """Build a :class:`Catalog` from an A2UI catalog definition (``catalog_definition.json``)."""
    if not isinstance(raw, dict) or not isinstance(raw.get("catalogId"), str):
        raise ValueError("a catalog definition needs a string catalogId")
    comps = {k: _component_def(k, v) for k, v in (raw.get("components") or {}).items() if isinstance(v, dict)}
    funcs = {k: _function_def(k, v) for k, v in (raw.get("functions") or {}).items() if isinstance(v, dict)}
    return Catalog(raw["catalogId"], comps, funcs, raw)


def _load(name: str) -> Catalog:
    return parse_catalog(json.loads((_HERE / name).read_text(encoding="utf-8")))


BASIC = _load("basic_catalog_v1_0.json")
SLACK = _load("slack_catalog_v1_0.json")
DEFAULT_CATALOGS: dict[str, Catalog] = {BASIC.catalog_id: BASIC, SLACK.catalog_id: SLACK}

# Functions this renderer executes itself. Anything else that resolves to a known catalog is an
# agent-side function (A2UI v1.0 "fallback to agent RPC").
LOCAL_FUNCTIONS: dict[str, frozenset[str]] = {
    BASIC_CATALOG_ID: frozenset(BASIC.functions),
    SLACK_CATALOG_ID: frozenset(SLACK.functions),
}


def component_def(name: str, catalog_id: Optional[str], catalogs: Optional[dict[str, Catalog]] = None) -> Optional[ComponentDef]:
    cat = (catalogs or DEFAULT_CATALOGS).get(catalog_id or "")
    return cat.components.get(name) if cat else None


def renderer_capabilities() -> dict:
    """The ``a2uiRendererCapabilities`` object (``renderer_capabilities.json``) for this renderer.

    ``inlineCatalogs`` carries the Slack catalog definition so an agent that does not already know
    it can read the extra component and functions."""
    return {"1.0": {"supportedCatalogIds": [BASIC_CATALOG_ID, SLACK_CATALOG_ID],
                    "inlineCatalogs": [SLACK.raw]}}
