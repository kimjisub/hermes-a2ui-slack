"""A2UI v1.0 conformance cases (vendored from the A2UI repository, see conformance/README.md).

* ``functions_v1_0.json``: every ``evaluate_function`` case for protocol 1.0;
* ``expressions_v1_0.json``: every ``parse_expression_template`` case (the formatString parser).
"""
import importlib
import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent / "conformance"
FUNCTION_CASES = json.loads((HERE / "functions_v1_0.json").read_text(encoding="utf-8"))
EXPRESSION_CASES = json.loads((HERE / "expressions_v1_0.json").read_text(encoding="utf-8"))
# Catalog files named by the cases' ``catalogPaths`` that are not built into the renderer.
EXTRA_CATALOGS = {
    "conformance/test_data/catalogs/custom_catalog_v1_0.json": "custom_catalog_v1_0.json",
    "conformance/test_data/catalogs/allowed_callers_catalog_v1_0.json": "allowed_callers_catalog_v1_0.json",
}


def _catalogs(catalog, case):
    out = {catalog.BASIC_CATALOG_ID: catalog.BASIC}
    for path in case.get("catalogPaths") or ["catalogs/basic/v1/catalog.json"]:
        if path in EXTRA_CATALOGS:
            c = catalog.parse_catalog(json.loads((HERE / "catalogs" / EXTRA_CATALOGS[path]).read_text()))
            out[c.catalog_id] = c
    return out


def _merge_text(parts):
    """The suite compares templates with adjacent literal parts joined (as formatString does)."""
    out = []
    for p in parts:
        if isinstance(p, str) and out and isinstance(out[-1], str):
            out[-1] += p
        else:
            out.append(p)
    return out


def _matches(got, expect):
    if isinstance(expect, bool):
        return got == expect or (isinstance(got, dict) and got.get("valid") is expect)
    if isinstance(expect, dict) and "valid" in expect:
        return isinstance(got, dict) and all(got.get(k) == v for k, v in expect.items())
    return got == expect


@pytest.mark.parametrize("case", FUNCTION_CASES, ids=[c["name"] for c in FUNCTION_CASES])
def test_function_conformance(functions, catalog, case):
    surface = case.get("surface", {"catalogId": catalog.BASIC_CATALOG_ID})
    kwargs = dict(data_model=case.get("dataModel"), catalog_id=case.get("catalogId"),
                  surface_catalog_id=surface.get("catalogId"), catalogs=_catalogs(catalog, case))
    if "expectError" in case:
        with pytest.raises(functions.EvalError) as info:
            functions.evaluate_function(case["function"], case["args"], **kwargs)
        want = case["expectError"]
        assert info.value.category == want.get("category", "ExpressionError")
        assert want.get("message", "") in info.value.message
    else:
        got = functions.evaluate_function(case["function"], case["args"], **kwargs)
        assert _matches(got, case.get("expect")), got


@pytest.mark.parametrize("case", EXPRESSION_CASES, ids=[c["name"] for c in EXPRESSION_CASES])
def test_expression_parser_conformance(functions, case):
    parser_mod = sys.modules[functions.__name__.rsplit(".", 1)[0] + "._vendor.a2ui_expression_parser"]
    parser = parser_mod.ExpressionParser()
    if "expect_error" in case:
        with pytest.raises(Exception) as info:
            parser.parse(case["input"])
        assert case["expect_error"].get("message", "") in str(info.value)
    else:
        assert _merge_text(parser.parse(case["input"])) == case["expect"]
