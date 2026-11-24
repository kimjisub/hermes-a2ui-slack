"""Tabs: a real tab bar, local switching without an agent turn."""
import asyncio

BASIC = "https://a2ui.org/specification/v1_0/catalogs/basic/catalog.json"


def tabs_surface(n=3):
    """A tabbed card whose first tab holds a text field (to check typed input survives switching)."""
    comps = [{"id": "root", "component": "Column", "children": ["title", "tabs"]},
             {"id": "title", "component": "Text", "text": "# Release notes"},
             {"id": "tabs", "component": "Tabs", "tabs": [{"title": f"Tab {i}", "child": f"body{i}"} for i in range(n)]},
             {"id": "body0", "component": "Column", "children": ["note"]},
             {"id": "note", "component": "TextField", "label": "Note", "value": {"@path": "/note"}}]
    comps += [{"id": f"body{i}", "component": "Text", "text": f"content {i}"} for i in range(1, n)]
    return {"surfaceId": "rn", "catalogId": BASIC, "components": comps, "dataModel": {"note": ""}}


def test_tab_bar_buttons_and_active_content(renderer):
    out = renderer.render_surface(tabs_surface())
    bar = out.blocks[1]
    assert bar["type"] == "actions" and bar["block_id"] == "a2ui:b:tabs:tabs"
    assert [e["text"]["text"] for e in bar["elements"]] == ["● Tab 0", "Tab 1", "Tab 2"]
    assert bar["elements"][0]["style"] == "primary" and "style" not in bar["elements"][1]
    assert out.tabs["a2ui:tab:tabs:1"] == {"inst": "tabs", "index": 1}
    assert out.blocks[2]["type"] == "input"  # only tab 0's content
    surface = dict(tabs_surface(), ui={"tabs": {"tabs": 2}})
    out = renderer.render_surface(surface)
    assert out.blocks[2]["text"]["text"] == "content 2" and len(out.blocks) == 3


def test_many_tabs_use_a_select_and_frozen_cards_show_a_static_bar(renderer):
    out = renderer.render_surface(dict(tabs_surface(7), ui={"tabs": {"tabs": 4}}))
    sel = out.blocks[1]["elements"][0]
    assert sel["type"] == "static_select" and sel["initial_option"]["value"] == "4" and len(sel["options"]) == 7
    frozen = renderer.render_surface(dict(tabs_surface(), ui={"tabs": {"tabs": 1}}), interactive=False)
    assert frozen.blocks[1]["type"] == "context" and frozen.blocks[1]["elements"][0]["text"] == "Tab 0 · *Tab 1* · Tab 2"


def test_switching_tabs_rerenders_locally_and_keeps_typed_input(core, tmp_path):
    store = core.SurfaceStore(tmp_path / "s.json")
    sess = core.Session("slack", "C1", "1.0", "sk", "U1", "Ada")
    calls = []

    async def post(**kw):
        return {"ts": "7.7", "channel": "C1"}

    async def update(**kw):
        calls.append(kw)
        return {}

    ops = core.SlackOps(post=post, update=update, ephemeral=update)
    plan = core.plan_messages(store, sess, core.parse_messages([{"version": "1.0", "createSurface": tabs_surface()}]))
    asyncio.run(core.commit(store, sess, plan.work, ops))
    body = {"user": {"id": "U2"}, "channel": {"id": "C1"}, "message": {"ts": "7.7"},
            "state": {"values": {"a2ui:b:note": {"a2ui:in:note": {"type": "plain_text_input", "value": "draft"}}}}}
    injected = []
    out = asyncio.run(core.handle_click(body, {"action_id": "a2ui:tab:tabs:2", "value": "2"}, store=store, slack=ops,
                                        inject=lambda k, t: injected.append(t) or True, authorize=lambda a, u: "no"))
    assert out == "tab_switched" and injected == []
    assert calls[-1]["blocks"][2]["text"]["text"] == "content 2"
    rec = store.find_by_message("C1", "7.7")[1]
    assert rec["ui"]["tabs"] == {"tabs": 2} and rec["dataModel"]["note"] == "draft"
    back = dict(body, state={"values": {}})
    asyncio.run(core.handle_click(back, {"action_id": "a2ui:tab:tabs:0", "value": "0"}, store=store, slack=ops,
                                  inject=lambda k, t: True, authorize=lambda a, u: None))
    note = calls[-1]["blocks"][2]
    assert note["type"] == "input" and note["element"]["initial_value"] == "draft"
