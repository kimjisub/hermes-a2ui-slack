"""Bidirectional function RPC: callRendererFunction / rendererFunctionResponse and
callAgentFunction / agentFunctionResponse."""
import asyncio
import json

BASIC = "https://a2ui.org/specification/v1_0/catalogs/basic/catalog.json"
SLACK = "https://github.com/kimjisub/hermes-a2ui-slack/catalogs/slack/v1/catalog.json"


class Slack:
    def __init__(self):
        self.calls = []

    async def post(self, **kw):
        self.calls.append(("post", kw))
        return {"ts": "2.2", "channel": kw["channel"]}

    async def update(self, **kw):
        self.calls.append(("update", kw))
        return {}

    async def ephemeral(self, **kw):
        self.calls.append(("ephemeral", kw))
        return {}

    def ops(self, core):
        return core.SlackOps(post=self.post, update=self.update, ephemeral=self.ephemeral)


def env():
    return {"slack": Slack()}


def session(core):
    return core.Session("slack", "C1", "1.0", "sk", "U1", "Ada")


def run_tool(core, store, slack, messages):
    """What handle_tool does, minus Hermes: plan, commit, run renderer calls, build the reply."""
    sess = session(core)
    plan = core.plan_messages(store, sess, core.parse_messages(messages))

    async def go():
        results = await core.commit(store, sess, plan.work, slack.ops(core))
        return results, await core.run_renderer_calls(plan, sess, slack.ops(core))

    results, responses = asyncio.run(go())
    return plan, results, responses


def surface(components, data=None, sid="rpc"):
    return {"version": "1.0", "createSurface": {"surfaceId": sid, "catalogId": BASIC, "components": components,
                                                "dataModel": data or {}}}


def crf(call_id, name, catalog=SLACK, sid=None, **args):
    body = {"functionCallId": call_id, "callFunction": {"@call": name, "catalogId": catalog, "args": args}}
    if sid:
        body["surfaceId"] = sid
    return {"version": "1.0", "callRendererFunction": body}


# --- agent -> renderer ----------------------------------------------------------------

def test_call_renderer_function_executes_slack_functions(plugin, core, tmp_path):
    store, slack = core.SurfaceStore(tmp_path / "s.json"), Slack()
    msgs = [surface([{"id": "root", "component": "Text", "text": "hi"}], {"cart": {"items": 3}}),
            crf("c1", "notify", message="Saved *draft*"),
            crf("c2", "copyText", text="ssh deploy@host", label="Command"),
            crf("c3", "getDataModel", sid="rpc", path="/cart"),
            {"version": "1.0", "updateDataModel": {"surfaceId": "rpc", "path": "/cart/items", "value": 9}}]
    plan, results, responses = run_tool(core, store, slack, msgs)
    out = plugin.tool_result(plan, results, responses)
    assert out["ok"] is True
    assert out["rendererToAgent"] == [
        {"version": "1.0", "rendererFunctionResponse": {"functionCallId": "c1", "value": None}},
        {"version": "1.0", "rendererFunctionResponse": {"functionCallId": "c2", "value": None}},
        # captured before the later updateDataModel (A2UI dispatch ordering)
        {"version": "1.0", "rendererFunctionResponse": {"functionCallId": "c3", "value": {"items": 3}}}]
    kinds = [c[0] for c in slack.calls]
    assert kinds == ["post", "ephemeral", "post"]
    assert slack.calls[1][1] == {"channel": "C1", "user": "U1", "thread_ts": "1.0", "text": "Saved *draft*"}
    assert slack.calls[2][1]["blocks"][1]["text"]["text"] == "```ssh deploy@host```"


def test_call_renderer_function_boundaries(core, tmp_path):
    store, slack = core.SurfaceStore(tmp_path / "s.json"), Slack()
    msgs = [crf("a", "formatString", catalog=BASIC, value="x"),          # rendererOnly
            crf("b", "openUrl", catalog=BASIC, url="https://a2ui.org"),  # requires user activation
            crf("c", "notify", catalog="https://example.com/other"),     # unknown catalog
            crf("d", "teleport"),                                        # not registered
            crf("e", "getDataModel", sid="missing"),                     # no such surface
            crf("f", "notify"),                                          # missing argument
            {"version": "1.0", "callRendererFunction": {"functionCallId": "g", "callFunction": {"@call": "notify"}}}]
    plan, _, responses = run_tool(core, store, slack, msgs)
    by_id = {}
    for m in plan.responses + responses:
        body = m.get("rendererFunctionResponse") or m.get("error")
        by_id[body["functionCallId"]] = body
    assert by_id["a"]["error"]["message"] == "Function 'formatString' cannot be called by agent (allowedCallers is rendererOnly)."
    assert "requires user activation" in by_id["b"]["error"]["message"]
    assert by_id["c"]["error"] == {"code": "INVALID_FUNCTION_CALL", "message": "Catalog not registered: https://example.com/other"}
    assert "not registered" in by_id["d"]["error"]["message"]
    assert "No active surface missing" in by_id["e"]["error"]["message"]
    assert by_id["f"]["error"]["message"] == "Function 'notify': missing message"
    assert by_id["g"]["code"] == "INVALID_FUNCTION_CALL" and "catalogId" in by_id["g"]["message"]  # malformed
    assert slack.calls == []


# --- renderer -> agent: bindings --------------------------------------------------------

def quote_surface():
    return surface([
        {"id": "root", "component": "Column", "children": ["price", "go"]},
        {"id": "price", "component": "Text", "text": {"@call": "formatCurrency", "args": {
            "value": {"@call": "quotePrice", "args": {"sku": {"@path": "/sku"}}}, "currency": "USD"}}},
        {"id": "go", "component": "Button", "child": "gol", "action": {"event": {"name": "buy"}},
         "@checks": [{"condition": {"@call": "inStock", "args": {"sku": {"@path": "/sku"}}}, "message": "Sold out"}]},
        {"id": "gol", "component": "Text", "text": "Buy"}], {"sku": "A-1"})


def test_binding_agent_functions_are_requested_once_and_settle(plugin, core, tmp_path):
    store, slack = core.SurfaceStore(tmp_path / "s.json"), Slack()
    plan, results, responses = run_tool(core, store, slack, [quote_surface()])
    out = plugin.tool_result(plan, results, responses)
    calls = [m["callAgentFunction"] for m in out["rendererToAgent"]]
    # the binding (quotePrice) and the button's check (inStock) are both asked up front
    assert [c["callFunction"] for c in calls] == [{"@call": "quotePrice", "catalogId": BASIC, "args": {"sku": "A-1"}},
                                                  {"@call": "inStock", "catalogId": BASIC, "args": {"sku": "A-1"}}]
    assert calls[0]["surfaceId"] == "rpc" and calls[0]["functionCallId"].startswith("fc_")
    assert "hint_rpc" in out
    first = slack.calls[0][1]["blocks"][0]["text"]["text"]
    assert first != "$12.50"  # pending: placeholder
    # the agent answers through the tool: the card re-renders with the value; no duplicate request
    answer = {"version": "1.0", "agentFunctionResponse": {"functionCallId": calls[0]["functionCallId"], "value": 12.5}}
    plan2, results2, responses2 = run_tool(core, store, slack, [answer])
    out2 = plugin.tool_result(plan2, results2, responses2)
    assert out2["ok"] is True and "rendererToAgent" not in out2
    assert slack.calls[-1][0] == "update" and slack.calls[-1][1]["blocks"][0]["text"]["text"] == "$12.50"


def test_pending_agent_check_blocks_press_and_unknown_answers_error(plugin, core, tmp_path):
    store, slack = core.SurfaceStore(tmp_path / "s.json"), Slack()
    plan, results, _ = run_tool(core, store, slack, [quote_surface()])
    rec = store.find_by_message("C1", "2.2")[1]
    body = {"user": {"id": "U1"}, "channel": {"id": "C1"}, "message": {"ts": "2.2"}, "state": {"values": {}}}
    injected = []
    out = asyncio.run(core.handle_click(body, {"action_id": "a2ui:btn:go", "value": '{"c":"go"}'}, store=store,
                                        slack=slack.ops(core), inject=lambda k, t: injected.append(t) or True,
                                        authorize=lambda a, u: None))
    assert out == "checks_failed" and not any(t.startswith("[A2UI action]") for t in injected)
    assert "Waiting for the agent" in json.dumps(slack.calls[-2][1]["blocks"])
    assert injected == []  # inStock was already requested in the tool result; not asked twice
    instock = next(cid for cid, p in rec["rpc"].items() if p["name"] == "inStock")
    run_tool(core, store, slack, [{"version": "1.0", "agentFunctionResponse": {
        "functionCallId": instock, "value": {"valid": False, "message": "Sold out today"}}}])
    out = asyncio.run(core.handle_click(body, {"action_id": "a2ui:btn:go", "value": '{"c":"go"}'}, store=store,
                                        slack=slack.ops(core), inject=lambda k, t: injected.append(t) or True,
                                        authorize=lambda a, u: None))
    assert out == "checks_failed" and "Sold out today" in slack.calls[-1][1]["text"]
    bad = {"version": "1.0", "agentFunctionResponse": {"functionCallId": "fc_nope", "value": 1}}
    both = {"version": "1.0", "agentFunctionResponse": {"functionCallId": "x", "value": 1, "error": {"code": "E", "message": "m"}}}
    plan2, results2, responses2 = run_tool(core, store, slack, [bad, both])
    errs = plugin.tool_result(plan2, results2, responses2)["errors"]
    assert [e["error"]["code"] for e in errs] == ["INVALID_FUNCTION_CALL", "VALIDATION_FAILED"]


def test_agent_binding_error_resolves_null_and_reports(plugin, core, tmp_path):
    store, slack = core.SurfaceStore(tmp_path / "s.json"), Slack()
    plan, results, responses = run_tool(core, store, slack, [quote_surface()])
    call_id = plugin.tool_result(plan, results, responses)["rendererToAgent"][0]["callAgentFunction"]["functionCallId"]
    fail = {"version": "1.0", "agentFunctionResponse": {"functionCallId": call_id,
                                                        "error": {"code": "UNKNOWN_SKU", "message": "no such sku"}}}
    plan2, results2, responses2 = run_tool(core, store, slack, [fail])
    out = plugin.tool_result(plan2, results2, responses2)
    assert out["errors"][0]["error"] == {"code": "EXPRESSION_ERROR", "functionCallId": call_id,
                                         "message": "quotePrice: UNKNOWN_SKU: no such sku"}


# --- renderer -> agent: button actions --------------------------------------------------

def rpc_buttons():
    return surface([
        {"id": "root", "component": "Row", "children": ["verify", "hint", "copy"]},
        {"id": "verify", "component": "Button", "child": "vl",
         "action": {"functionCall": {"@call": "verifyProvider", "args": {"id": {"@path": "/provider"}}}}},
        {"id": "vl", "component": "Text", "text": "Verify"},
        {"id": "hint", "component": "Button", "child": "hl",
         "action": {"functionCall": {"@call": "notify", "catalogId": SLACK, "args": {
             "message": {"@call": "formatString", "args": {"value": "Provider ${/provider}"}}}}}},
        {"id": "hl", "component": "Text", "text": "Hint"},
        {"id": "copy", "component": "Button", "child": "cl",
         "action": {"functionCall": {"@call": "copyText", "catalogId": SLACK, "args": {"text": {"@path": "/provider"}}}}},
        {"id": "cl", "component": "Text", "text": "Copy"}], {"provider": "PRV-102"})


def press(core, store, slack, button, injected):
    body = {"user": {"id": "U1"}, "channel": {"id": "C1"}, "message": {"ts": "2.2"}, "state": {"values": {}}}
    return asyncio.run(core.handle_click(body, {"action_id": f"a2ui:btn:{button}", "value": json.dumps({"c": button})},
                                         store=store, slack=slack.ops(core),
                                         inject=lambda k, t: injected.append(t) or True, authorize=lambda a, u: None))


def test_button_call_agent_function_roundtrip(core, tmp_path):
    store, slack = core.SurfaceStore(tmp_path / "s.json"), Slack()
    run_tool(core, store, slack, [rpc_buttons()])
    injected = []
    assert press(core, store, slack, "verify", injected) == "agent_call"
    first = injected[0].split("\n")[0]
    assert first.startswith("[A2UI callAgentFunction] ")
    envelope = json.loads(first[len("[A2UI callAgentFunction] "):])
    call = envelope["callAgentFunction"]
    assert call["callFunction"] == {"@call": "verifyProvider", "catalogId": BASIC, "args": {"id": "PRV-102"}}
    assert "⏳ Waiting for the agent: `verifyProvider`" in json.dumps(slack.calls[-1][1]["blocks"], ensure_ascii=False)
    assert press(core, store, slack, "verify", injected) == "rpc_pending" and len(injected) == 1
    rec = store.find_by_message("C1", "2.2")[1]
    assert rec["frozen"] is False
    answer = {"version": "1.0", "agentFunctionResponse": {"functionCallId": call["functionCallId"],
                                                          "value": {"valid": True, "name": "Acme"}}}
    run_tool(core, store, slack, [answer])
    texts = [b["elements"][0]["text"] for b in slack.calls[-1][1]["blocks"] if b["type"] == "context"]
    assert '↩️ `verifyProvider` → {"valid":true,"name":"Acme"}' in texts


def test_button_local_slack_functions(core, tmp_path):
    store, slack = core.SurfaceStore(tmp_path / "s.json"), Slack()
    run_tool(core, store, slack, [rpc_buttons()])
    injected = []
    assert press(core, store, slack, "hint", injected) == "local_function"
    assert slack.calls[-1] == ("ephemeral", {"channel": "C1", "user": "U1", "thread_ts": None, "text": "Provider PRV-102"})
    assert press(core, store, slack, "copy", injected) == "local_function"
    assert slack.calls[-1][1]["text"] == "```PRV-102```" and injected == []


def test_parse_requires_function_call_id(core):
    import pytest
    with pytest.raises(ValueError, match="functionCallId is required"):
        core.parse_messages([{"version": "1.0", "agentFunctionResponse": {"value": 1}}])
