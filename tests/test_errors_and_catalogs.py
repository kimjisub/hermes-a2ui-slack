"""Renderer -> agent error reporting, catalog mixing and capability exchange."""
import asyncio
import json

BASIC = "https://a2ui.org/specification/v1_0/catalogs/basic/catalog.json"
SLACK = "https://github.com/kimjisub/hermes-a2ui-slack/catalogs/slack/v1/catalog.json"


def errors_for(validate, comps, catalog=BASIC):
    return [(e["error"]["code"], e["error"].get("path"), e["error"]["message"])
            for e in validate.validate_components(comps, surface_id="main", surface_catalog=catalog)]


def test_validation_failed_shapes(plugin):
    import importlib
    validate = importlib.import_module(plugin.__name__ + ".validate")
    errs = errors_for(validate, [
        {"id": "root", "component": "Column", "children": ["a", "b", "c", "d", "e"]},
        {"id": "a", "component": "NonExistentWidget"},
        {"id": "b", "component": "Text", "text": 42},
        {"id": "c", "component": "Text", "text": "x", "unknownExtraProp": 1},
        {"id": "d", "component": "Button", "child": "a", "action": {"event": {"name": "x"}}, "variant": "loud"},
        {"id": "bad-id", "component": "Divider"},
        {"id": "e", "component": "TextField", "label": "x"},
        {"id": "e", "component": "Divider"},
        {"id": "s", "component": "Surface"},
    ])
    assert ("VALIDATION_FAILED", "/components/1/component", "unknown component type NonExistentWidget in catalog " + BASIC) in errs
    assert ("VALIDATION_FAILED", "/components/2/text", "'text' of Text expects DynamicString") in errs
    assert ("VALIDATION_FAILED", "/components/3/unknownExtraProp", "unknown property 'unknownExtraProp' for Text") in errs
    assert any(c == "VALIDATION_FAILED" and p == "/components/4/variant" and "default, primary, borderless" in m
               for c, p, m in errs)
    assert any(p == "/components/5/id" and "UAX #31" in m for _, p, m in errs)
    assert ("VALIDATION_FAILED", "/components/6/value", "TextField requires 'value'") in errs
    assert ("INTEGRITY_ERROR", "/components/7/id", "duplicate component id 'e' in one batch") in errs
    assert ("VALIDATION_FAILED", "/components/8/component", "'Surface' is reserved and cannot be sent") in errs


def test_checks_only_on_checkable_components(plugin):
    import importlib
    validate = importlib.import_module(plugin.__name__ + ".validate")
    errs = errors_for(validate, [
        {"id": "root", "component": "Text", "text": "x", "@checks": [{"condition": True}]},
        {"id": "f", "component": "TextField", "label": "x", "value": "", "@checks": [{"condition": True}]}])
    assert [p for _, p, _ in errs] == ["/components/0/@checks"]


def test_composition_constraints_from_catalog(plugin, catalog):
    import importlib
    validate = importlib.import_module(plugin.__name__ + ".validate")
    raw = {"catalogId": "test/restricted", "components": {
        "Box": {"type": "object", "allowedChildren": ["Leaf"], "properties": {"component": {"const": "Box"},
                                                                              "children": {"type": "array"}}},
        "Leaf": {"type": "object", "allowedParents": ["Box"], "properties": {"component": {"const": "Leaf"}}},
        "Other": {"type": "object", "properties": {"component": {"const": "Other"}, "child": {"type": "string"}}}}}
    cats = {"test/restricted": catalog.parse_catalog(raw)}
    errs = validate.validate_components([
        {"id": "root", "component": "Box", "children": ["o"]}, {"id": "o", "component": "Other", "child": "l"},
        {"id": "l", "component": "Leaf"}], surface_id="m", surface_catalog="test/restricted", catalogs=cats)
    codes = sorted(e["error"]["code"] for e in errs)
    assert codes == ["UNALLOWED_CHILD", "UNALLOWED_PARENT"]


def test_unknown_surface_catalog_reports_and_falls_back(core, renderer, tmp_path):
    store = core.SurfaceStore(tmp_path / "s.json")
    sess = core.Session("slack", "C1", "1.0", "k", "U1", "Ada")
    plan = core.plan_messages(store, sess, core.parse_messages([{"version": "1.0", "createSurface": {
        "surfaceId": "main", "catalogId": "https://example.com/unknown_catalog.json",
        "components": [{"id": "root", "component": "Column", "children": ["t", "g"]},
                       {"id": "t", "component": "Text", "text": "still here"},
                       {"id": "g", "component": "Gauge", "value": 3}]}}]))
    assert [e["error"]["code"] for e in plan.errors] == ["CATALOG_NOT_FOUND"]
    rec = next(iter(plan.work.values()))
    out = renderer.render_surface(rec)
    assert out.blocks[0]["text"]["text"] == "still here"
    assert "unsupported component: `Gauge`" in out.blocks[1]["elements"][0]["text"]


def test_per_component_catalog_mixing_table(renderer):
    out = renderer.render_surface({"surfaceId": "s", "catalogId": BASIC, "dataModel": {
        "rows": [{"svc": "api", "p95": "120 ms"}, {"svc": "web", "p95": "80 ms"}]}, "components": [
        {"id": "root", "component": "Column", "children": ["h", "t"]},
        {"id": "h", "component": "Text", "text": "Latency"},
        {"id": "t", "component": "Table", "@catalogId": SLACK,
         "columns": [{"label": "Service", "key": "svc"}, {"label": "p95", "key": "p95", "align": "right"}],
         "rows": {"@path": "/rows"}}]})
    table = out.blocks[1]
    assert table["type"] == "table"
    assert table["rows"][0][0]["elements"][0]["elements"][0] == {"type": "text", "text": "Service", "style": {"bold": True}}
    assert table["rows"][1] == [{"type": "raw_text", "text": "api"}, {"type": "raw_text", "text": "120 ms"}]
    assert table["column_settings"] == [{"align": "left"}, {"align": "right"}]
    # the same component without @catalogId is not a basic component
    out2 = renderer.render_surface({"surfaceId": "s", "catalogId": BASIC, "components": [
        {"id": "root", "component": "Table", "columns": [], "rows": []}]})
    assert "unsupported component" in out2.blocks[0]["elements"][0]["text"]


def test_second_table_falls_back_to_monospace(renderer):
    t = lambda i: {"id": i, "component": "Table", "columns": [{"label": "A"}], "rows": [["1"]]}  # noqa: E731
    out = renderer.render_surface({"surfaceId": "s", "catalogId": SLACK, "components": [
        {"id": "root", "component": "Column", "@catalogId": BASIC, "children": ["t1", "t2"]}, t("t1"), t("t2")]})
    assert [b["type"] for b in out.blocks] == ["table", "section"]
    assert out.blocks[1]["text"]["text"].startswith("```")


def test_tool_result_carries_errors(plugin, core, tmp_path, monkeypatch):
    plan = core.Plan(errors=[{"version": "1.0", "error": {"code": "X", "surfaceId": "s", "message": "m"}}], notes=["n"])
    results = [{"surfaceId": "s", "op": "posted", "errors": [{"version": "1.0", "error": {
        "code": "EXPRESSION_ERROR", "surfaceId": "s", "message": "boom"}}]}]
    out = plugin.tool_result(plan, results)
    assert out["ok"] is False and [e["error"]["code"] for e in out["errors"]] == ["X", "EXPRESSION_ERROR"]
    assert out["surfaces"] == [{"surfaceId": "s", "op": "posted"}] and out["notes"] == ["n"]


def test_capabilities_tool(plugin):
    caps = json.loads(plugin.handle_capabilities({}))
    v1 = caps["a2uiRendererCapabilities"]["1.0"]
    assert v1["supportedCatalogIds"] == [BASIC, SLACK]
    assert v1["inlineCatalogs"][0]["catalogId"] == SLACK and "Table" in v1["inlineCatalogs"][0]["components"]


def test_action_expression_error_is_injected_not_dispatched(core, tmp_path):
    store = core.SurfaceStore(tmp_path / "s.json")
    sess = core.Session("slack", "C1", "1.0", "sk", "U1", "Ada")
    plan = core.plan_messages(store, sess, core.parse_messages([{"version": "1.0", "createSurface": {
        "surfaceId": "main", "catalogId": BASIC, "components": [
            {"id": "root", "component": "Button", "child": "l",
             "action": {"event": {"name": "go", "context": {"x": {"@call": "formatString", "args": {"value": "${nope()}"}}}}}},
            {"id": "l", "component": "Text", "text": "Go"}]}}]))
    calls, injected = [], []

    async def post(**kw):
        return {"ts": "9.1", "channel": "C1"}

    async def rec(**kw):
        calls.append(kw)
        return {}

    slack = core.SlackOps(post=post, update=rec, ephemeral=rec)
    asyncio.run(core.commit(store, sess, plan.work, slack))
    body = {"user": {"id": "U1"}, "channel": {"id": "C1"}, "message": {"ts": "9.1"}, "state": {"values": {}}}
    out = asyncio.run(core.handle_click(body, {"action_id": "a2ui:btn:root", "value": '{"c":"root","p":""}'},
                                        store=store, slack=slack, inject=lambda k, t: injected.append(t) or True,
                                        authorize=lambda a, u: None))
    assert out == "action_error"
    assert injected and injected[0].startswith('[A2UI error] {"version":"1.0","error":{"code":"EXPRESSION_ERROR"')
    assert "could not run" in calls[-1]["text"]
