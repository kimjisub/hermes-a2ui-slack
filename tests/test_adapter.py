"""The Hermes glue: tool registration, session handling, Slack wiring, injection and reload safety.

Rendering and click semantics are tested in a2ui-blockkit; here a fake Slack app on a real event
loop checks that the adapter hands everything to the library correctly."""
import asyncio
import json
import sys
import threading

import pytest

SESSION_KEY = "agent:main:slack:group:C1:1699.0001"
APPROVAL = [{"version": "1.0", "createSurface": {
    "surfaceId": "deploy", "catalogId": "https://a2ui.org/specification/v1_0/catalogs/basic/catalog.json",
    "dataModel": {"release": "rel_42"},
    "components": [
        {"id": "root", "component": "Column", "children": ["title", "row"]},
        {"id": "title", "component": "Text", "text": "# Deploy v2.14?"},
        {"id": "row", "component": "Row", "children": ["approve", "hold"]},
        {"id": "approve", "component": "Button", "child": "approve_l", "variant": "primary",
         "action": {"event": {"name": "approve", "context": {"releaseId": {"@path": "/release"}}}}},
        {"id": "approve_l", "component": "Text", "text": "Approve"},
        {"id": "hold", "component": "Button", "child": "hold_l", "action": {"event": {"name": "hold"}}},
        {"id": "hold_l", "component": "Text", "text": "Hold"}]}}]


def session(lib, **kw):
    base = dict(platform="slack", chat_id="C1", thread_id="1699.0001", session_key=SESSION_KEY,
                actor_id="UREQUESTER", actor_name="Ada", chat_type="group", team_id="T1")
    base.update(kw)
    return lib.Session(**base)


def click_body(ts, action_id, user="UREQUESTER"):
    return {"type": "block_actions", "user": {"id": user}, "team": {"id": "T1"}, "channel": {"id": "C1"},
            "container": {"channel_id": "C1", "message_ts": ts},
            "message": {"ts": ts, "thread_ts": "1699.0001", "blocks": []}, "state": {"values": {}}}


class FakeClient:
    def __init__(self):
        self.calls = []

    async def chat_postMessage(self, **kw):
        self.calls.append(("chat_postMessage", kw))
        return {"ok": True, "ts": "1700000001.000100", "channel": kw["channel"]}

    async def chat_update(self, **kw):
        self.calls.append(("chat_update", kw))
        return {"ok": True}

    async def chat_postEphemeral(self, **kw):
        self.calls.append(("chat_postEphemeral", kw))
        return {"ok": True}


class FakeApp:
    def __init__(self):
        self.client = FakeClient()
        self.views = []

    def view(self, constraint):
        def deco(fn):
            self.views.append((constraint, fn))
            return fn
        return deco

    def options(self, constraint):
        def deco(fn):
            self.options_handlers = getattr(self, "options_handlers", []) + [(constraint, fn)]
            return fn
        return deco


class FakeCtx:
    def __init__(self, ok=True):
        self.ok, self.calls = ok, []
        self.tools, self.actions, self.platform, self.hooks = [], [], [], []

    def inject_message(self, content, role="user", *, session_key=None, origin=None):
        self.calls.append((content, session_key))
        return self.ok

    def register_tool(self, **kw):
        self.tools.append(kw)

    def register_slack_action_handler(self, action_id, cb):
        self.actions.append((action_id, cb))

    def register_platform_handler(self, platform, factory):
        self.platform.append((platform, factory))

    def register_hook(self, name, cb):
        self.hooks.append((name, cb))

    def get_config(self, key, default=None):
        return self.settings.get(key, default) if hasattr(self, "settings") else default

    def register_system_prompt_section(self, id, content, *, position="after_memory", max_chars=4000):
        self.sections = getattr(self, "sections", []) + [(id, content, position, max_chars)]


@pytest.fixture
def live(plugin, lib, tmp_path, monkeypatch):
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    app, ctx = FakeApp(), FakeCtx()
    plugin.register(ctx)

    async def call_factory():
        ctx.platform[0][1](app, None)

    asyncio.run_coroutine_threadsafe(call_factory(), loop).result(5)
    monkeypatch.setattr(plugin.MANAGER, "store", lib.JsonFileStore(tmp_path / "s.json"))
    monkeypatch.setattr(plugin.MANAGER, "throttle", lib.core.Throttle(interval=0.0))
    monkeypatch.setattr(plugin, "_session", lambda: session(lib))
    yield plugin, app, ctx, loop
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)
    plugin._rt.app = plugin._rt.loop = plugin._rt.adapter = None


def test_register_declares_tools_action_and_factory(live):
    plugin, app, ctx, loop = live
    tool = ctx.tools[0]
    assert tool["name"] == "a2ui_render" and tool["toolset"] == "a2ui" and tool["check_fn"]() is True
    assert ctx.tools[1]["name"] == "a2ui_capabilities"
    pattern = ctx.actions[0][0]
    assert pattern.match("a2ui:btn:x") and not pattern.match("hermes_clarify_choice_1")
    assert ctx.platform[0][0] == "slack"
    desc = tool["schema"]["description"]
    assert "createSurface" in desc and "THIS session's Slack thread" in desc and len(desc) < 4000
    assert app.views and app.views[0][0] == "a2ui:modal" and app.views[0][1] is plugin._on_view


def test_tool_posts_via_gateway_loop_and_click_roundtrip(live, lib):
    plugin, app, ctx, loop = live
    out = json.loads(plugin.handle_tool({"messages": APPROVAL}))
    assert out["ok"] is True and out["surfaces"][0]["op"] == "posted"
    method, kw = app.client.calls[0]
    assert method == "chat_postMessage" and kw["channel"] == "C1" and kw["thread_ts"] == "1699.0001"

    acked = []

    async def ack():
        acked.append(True)

    on_action = ctx.actions[0][1]
    action = {"action_id": "a2ui:btn:approve", "value": '{"c":"approve","p":""}'}
    asyncio.run_coroutine_threadsafe(on_action(ack, click_body("1700000001.000100", "a2ui:btn:approve"), action),
                                     loop).result(5)
    assert acked == [True]
    content, key = ctx.calls[0]
    assert key == SESSION_KEY and content.startswith('[A2UI action] surface=deploy action=approve context={"releaseId":"rel_42"}')
    assert app.client.calls[-1][0] == "chat_update"

    # a different user is refused (requester-only fallback: Hermes is not importable here)
    store = plugin.MANAGER.store
    k, rec = store.find_by_message("C1", "1700000001.000100")
    store.put(k, dict(rec, frozen=False))
    asyncio.run_coroutine_threadsafe(on_action(ack, click_body("1700000001.000100", "a2ui:btn:hold", user="UOTHER"),
                                               {"action_id": "a2ui:btn:hold", "value": '{"c":"hold"}'}), loop).result(5)
    assert len(ctx.calls) == 1
    method, kw = app.client.calls[-1]
    assert method == "chat_postEphemeral" and kw["user"] == "UOTHER" and "UREQUESTER" in kw["text"]


def test_injection_off_tells_the_presser_how_to_enable_it(live):
    plugin, app, ctx, loop = live
    ctx.ok = False
    json.loads(plugin.handle_tool({"messages": APPROVAL}))

    async def ack():
        pass

    asyncio.run_coroutine_threadsafe(ctx.actions[0][1](ack, click_body("1700000001.000100", "a2ui:btn:approve"),
                                                       {"action_id": "a2ui:btn:approve", "value": '{"c":"approve"}'}),
                                     loop).result(5)
    method, kw = app.client.calls[-1]
    assert method == "chat_postEphemeral" and "allow_gateway_injection" in kw["text"]


def test_tool_refuses_outside_slack(live, lib, monkeypatch):
    plugin, app, ctx, loop = live
    monkeypatch.setattr(plugin, "_session", lambda: session(lib, platform="telegram"))
    out = json.loads(plugin.handle_tool({"messages": APPROVAL}))
    assert out["ok"] is False and "only works inside a Slack conversation" in out["error"]
    assert app.client.calls == []


def test_tool_reports_invalid_payload(live):
    plugin, app, ctx, loop = live
    out = json.loads(plugin.handle_tool({"messages": [{"version": "1.0", "nope": {}}]}))
    assert out["ok"] is False and "invalid A2UI payload" in out["error"]
    out = json.loads(plugin.handle_tool({"messages": [{"version": "1.0", "updateComponents": {"surfaceId": "x", "components": []}}]}))
    assert out["ok"] is False and out["surfaces"] == [] and out["errors"][0]["error"]["code"] == "INTEGRITY_ERROR"
    assert app.client.calls == []


def test_tool_surfaces_slack_rejection(live, monkeypatch):
    plugin, app, ctx, loop = live

    class Err(Exception):
        response = {"error": "channel_not_found", "response_metadata": {"messages": ["[ERROR] no such channel"]}}

    async def boom(**kw):
        raise Err("channel_not_found")

    monkeypatch.setattr(app.client, "chat_postMessage", boom)
    out = json.loads(plugin.handle_tool({"messages": APPROVAL}))
    assert out["ok"] is False and "channel_not_found: [ERROR] no such channel" in out["error"]


def test_capabilities_tool(live, lib):
    plugin, *_ = live
    caps = json.loads(plugin.handle_capabilities({}))
    assert lib.SLACK_CATALOG_ID in caps["a2uiRendererCapabilities"]["1.0"]["supportedCatalogIds"]


def test_guidance_section_registered_for_slack_sessions(plugin, lib):
    ctx = FakeCtx()
    plugin.register(ctx)
    (sid, content, position, max_chars), = ctx.sections
    assert sid == "a2ui-slack.cards" and position == "after_memory" and max_chars == 4000
    text = content({"platform": "slack", "session_id": "s"})
    assert "a2ui_render" in text and "tool_call" in text and "plain text" in text and len(text) <= 4000
    assert text.startswith(lib.tools.agent_guidance(compact=True).strip()[:40])
    assert content({"platform": "telegram"}) == ""
    patterns = [p for p, _ in ctx.actions]
    assert any(p.match("auth_provider_connect") for p in patterns)


def test_guidance_setting_off_skips_the_section(plugin):
    ctx = FakeCtx()
    ctx.settings = {"agent_guidance": False}
    plugin.register(ctx)
    assert not getattr(ctx, "sections", [])


def test_external_select_options_route_to_the_library(live, lib):
    plugin, app, ctx, loop = live
    acks = []

    async def ack(**kw):
        acks.append(kw)

    asyncio.run(plugin._on_options(ack, {"type": "block_suggestion", "action_id": "a2ui:in:x", "value": "a"}))
    assert acks == [{"options": []}]
    assert app.options_handlers and app.options_handlers[0][1] is plugin._on_options


def test_inject_uses_session_key_only(plugin):
    ctx = FakeCtx()
    plugin._rt.ctx = ctx
    assert plugin._inject("agent:main:slack:x", "hi") is True
    assert ctx.calls == [("hi", "agent:main:slack:x")]
    assert plugin._inject("", "hi") is False


def test_trampoline_dispatches_to_latest_module(plugin, monkeypatch):
    seen = []

    async def fake(ack, body, action):
        seen.append(action["action_id"])

    monkeypatch.setattr(plugin, "_handle_action", fake)

    async def ack():
        pass

    asyncio.run(plugin._on_action(ack, {}, {"action_id": "a2ui:btn:z"}))
    assert seen == ["a2ui:btn:z"]
    assert sys.modules[plugin.__name__] is plugin


def test_missing_library_degrades_to_an_install_hint(monkeypatch):
    from conftest import load
    monkeypatch.setitem(sys.modules, "a2ui_blockkit", None)  # import fails
    mod = load("a2ui_slack_without_lib")
    try:
        ctx = FakeCtx()
        mod.register(ctx)
        assert [t["name"] for t in ctx.tools] == ["a2ui_render", "a2ui_capabilities"]
        out = json.loads(mod.handle_tool({"messages": []}))
        assert out["ok"] is False and "a2ui-blockkit is not installed" in out["error"]
    finally:
        sys.modules.pop("a2ui_slack_without_lib", None)
