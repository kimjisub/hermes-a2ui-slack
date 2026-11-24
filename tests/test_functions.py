"""Catalog functions inside rendered surfaces, coercion rules and @accessibility."""
import pytest


def surface(*components, data=None, **extra):
    return {"surfaceId": "s1", "components": list(components), "dataModel": data or {}, **extra}


def texts(out):
    return [b["text"]["text"] for b in out.blocks if b["type"] == "section"]


def T(id, text, **kw):
    return {"id": id, "component": "Text", "text": text, **kw}


def call(name, **args):
    return {"@call": name, "args": args}


def test_format_functions_render(renderer):
    out = renderer.render_surface(surface(
        {"id": "root", "component": "Column", "children": ["d", "n", "c", "p", "s"]},
        T("d", call("formatDate", value={"@path": "/when"}, format="EEEE, MMM d 'at' h:mm a")),
        T("n", call("formatNumber", value=1234567.891, decimals=1)),
        T("c", call("formatCurrency", value=-42.5, currency="EUR")),
        T("p", call("pluralize", value={"@path": "/n"}, one="1 seat left", other="seats left")),
        T("s", call("formatString", value="${formatDate(value: ${/when}, format: 'yyyy-MM-dd')} · ${/n} seats")),
        data={"when": "2026-11-27T19:30:00Z", "n": 3}))
    assert texts(out) == ["Friday, Nov 27 at 7:30 PM", "1,234,567.9", "-€42.50", "seats left", "2026-11-27 · 3 seats"]
    assert out.errors == []


def test_epoch_millis_and_bad_dates(functions):
    assert functions.format_date(0, "yyyy-MM-dd HH:mm") == "1970-01-01 00:00"
    assert functions.format_date("2026-02-30", "yyyy") == ""
    assert functions.format_date("09:05", "h:mm a") == "9:05 AM"


@pytest.mark.parametrize("value,expect", [
    (True, True), ({"valid": False}, False), ("TRUE", True), ("yes", False), (0, False), (2, True),
    (None, False), ([], False), ({}, False)])
def test_dynamic_boolean_coercion(functions, value, expect):
    assert functions.to_bool(value) is expect


def test_binding_errors_are_reported_not_raised(renderer):
    out = renderer.render_surface(surface(
        {"id": "root", "component": "Column", "children": ["a", "b", "c"]},
        T("a", call("formatString", value="${noSuchFn()}")),
        T("b", call("openUrl", url="https://a2ui.org")),
        T("c", {"@call": "@index"})))
    codes = {e["code"] for e in out.errors}
    assert codes == {"EXPRESSION_ERROR"}
    messages = " | ".join(e["message"] for e in out.errors)
    assert "noSuchFn" in messages and "requires a user action" in messages and "@index" in messages
    assert len(out.blocks) == 3  # the components stay mounted, with empty text


def test_unknown_catalog_is_a_catalog_error(renderer):
    out = renderer.render_surface(surface(
        {"id": "root", "component": "Text", "text": {"@call": "formatString", "catalogId": "nope", "args": {"value": "x"}}}))
    assert out.errors and "Catalog not found: nope" in out.errors[0]["message"]


def test_regex_safety_is_enforced(functions):
    with pytest.raises(functions.EvalError, match="NESTED_QUANTIFIER"):
        functions.evaluate_function("regex", {"value": "aaa", "pattern": "(a+)+$"})
    assert functions.evaluate_function("regex", {"value": "abc\n", "pattern": "^abc$"}) == {"valid": False}


def test_accessibility_attributes(renderer):
    out = renderer.render_surface(surface(
        {"id": "root", "component": "Column", "children": ["img", "go", "note", "secret"]},
        {"id": "img", "component": "Image", "url": "https://x/chart.png", "description": "chart",
         "@accessibility": {"label": "Revenue chart, Q3"}},
        {"id": "go", "component": "Button", "child": "gol", "action": {"event": {"name": "go"}},
         "@accessibility": {"label": "Send the form", "description": "Submits"}},
        T("gol", "➡️"),
        {"id": "note", "component": "TextField", "label": "Note", "value": {"@path": "/n"},
         "@accessibility": {"description": "Max 200 characters"}},
        T("secret", "internal id 42", **{"@accessibility": {"hidden": True}})))
    img, btns, note, _secret = out.blocks
    assert img["alt_text"] == "Revenue chart, Q3"
    assert btns["elements"][0]["accessibility_label"] == "Send the form"
    assert note["hint"]["text"] == "Max 200 characters"
    assert "Send the form" in out.text and "internal id 42" not in out.text


def test_icon_names_from_v1_catalog(renderer, catalog):
    names = catalog.BASIC.raw["components"]["Icon"]["properties"]["name"]["oneOf"][0]["enum"]
    for name in names:
        out = renderer.render_surface(surface({"id": "root", "component": "Icon", "name": name}))
        assert out.blocks[0]["elements"][0]["text"] != "•", name
