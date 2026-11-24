"""Renderer-local live bindings: dispatch_action inputs re-render dependent components."""
import asyncio

BASIC = "https://a2ui.org/specification/v1_0/catalogs/basic/catalog.json"


def order_surface():
    return {"surfaceId": "order", "catalogId": BASIC, "dataModel": {"qty": 1, "size": ["m"], "gift": False, "note": ""},
            "components": [
                {"id": "root", "component": "Column", "children": ["qty", "size", "gift", "note", "total", "go"]},
                {"id": "qty", "component": "Slider", "label": "Quantity", "min": 1, "max": 9, "value": {"@path": "/qty"}},
                {"id": "size", "component": "ChoicePicker", "label": "Size", "value": {"@path": "/size"},
                 "options": [{"label": "S", "value": "s"}, {"label": "M", "value": "m"}]},
                {"id": "gift", "component": "CheckBox", "label": "Gift wrap", "value": {"@path": "/gift"}},
                {"id": "note", "component": "TextField", "label": "Note", "value": {"@path": "/note"}},
                {"id": "total", "component": "Text", "text": {"@call": "formatString", "args": {
                    "value": "${/qty} × size ${/size} · gift: ${/gift}"}}},
                {"id": "go", "component": "Button", "child": "gol", "action": {"event": {"name": "order"}}},
                {"id": "gol", "component": "Text", "text": "Order"}]}


def test_only_inputs_with_dependents_dispatch(renderer):
    out = renderer.render_surface(order_surface())
    by_id = {b.get("block_id"): b for b in out.blocks}
    assert by_id["a2ui:b:qty"]["dispatch_action"] is True
    assert by_id["a2ui:b:qty"]["element"]["dispatch_action_config"] == {"trigger_actions_on": ["on_enter_pressed"]}
    assert by_id["a2ui:b:size"]["dispatch_action"] is True
    assert "dispatch_action" not in by_id["a2ui:b:note"]  # nothing reads /note
    assert sorted(out.live) == ["a2ui:b:gift", "a2ui:b:qty", "a2ui:b:size"]


def test_input_change_rerenders_without_agent_turn(core, tmp_path):
    store = core.SurfaceStore(tmp_path / "s.json")
    sess = core.Session("slack", "C1", "1.0", "sk", "U1", "Ada")
    updates = []

    async def post(**kw):
        return {"ts": "3.3", "channel": "C1"}

    async def update(**kw):
        updates.append(kw)
        return {}

    ops = core.SlackOps(post=post, update=update, ephemeral=update)
    plan = core.plan_messages(store, sess, core.parse_messages([{"version": "1.0", "createSurface": order_surface()}]))
    asyncio.run(core.commit(store, sess, plan.work, ops))
    body = {"user": {"id": "U1"}, "channel": {"id": "C1"}, "message": {"ts": "3.3"}, "state": {"values": {
        "a2ui:b:qty": {"a2ui:in:qty": {"type": "number_input", "value": "3"}},
        "a2ui:b:size": {"a2ui:in:size": {"type": "radio_buttons", "selected_option": {"value": "s"}}},
        "a2ui:b:gift": {"a2ui:in:gift": {"type": "checkboxes", "selected_options": [{"value": "true"}]}}}}}
    out = asyncio.run(core.handle_click(body, {"action_id": "a2ui:in:qty", "block_id": "a2ui:b:qty"}, store=store,
                                        slack=ops, inject=lambda k, t: 1 / 0, authorize=lambda a, u: None))
    assert out == "live_update"
    total = next(b for b in updates[-1]["blocks"] if b["type"] == "section")
    assert total["text"]["text"] == '3 × size ["s"] · gift: true'
    # an input nothing depends on folds nothing and re-renders nothing
    n = len(updates)
    assert asyncio.run(core.handle_click(body, {"action_id": "a2ui:in:note", "block_id": "a2ui:b:note"}, store=store,
                                         slack=ops, inject=lambda k, t: 1 / 0, authorize=lambda a, u: None)) == "ignored"
    assert len(updates) == n


def test_throttle_spaces_and_coalesces_updates(core):
    now = [100.0]
    slept = []

    async def sleep(d):
        slept.append(round(d, 3))
        now[0] += d

    th = core.Throttle(interval=1.0, clock=lambda: now[0], sleep=sleep)
    runs = []

    async def scenario():
        await th.wait("k")
        now[0] += 0.25
        await th.wait("k")          # 0.75 s left in the window
        t1 = th.schedule("k", lambda: _record(runs, "a"))
        t2 = th.schedule("k", lambda: _record(runs, "b"))  # coalesced into t1
        await t1
        assert t2 is None
        t3 = th.schedule("other", lambda: _record(runs, "c"))
        await t3

    asyncio.run(scenario())
    assert slept == [0.75, 1.0] and runs == ["a", "c"]


async def _record(runs, name):
    runs.append(name)


def test_live_revalidation_clears_fixed_errors(core, tmp_path):
    surface = order_surface()
    surface["components"][4]["@checks"] = [{"condition": {"@call": "required", "args": {"value": {"@path": "/note"}}},
                                            "message": "Add a note"}]
    surface["components"][6]["action"]["event"]["context"] = {"note": {"@path": "/note"}}
    store = core.SurfaceStore(tmp_path / "s.json")
    sess = core.Session("slack", "C1", "1.0", "sk", "U1", "Ada")
    updates = []

    async def post(**kw):
        return {"ts": "4.4", "channel": "C1"}

    async def update(**kw):
        updates.append(kw)
        return {}

    ops = core.SlackOps(post=post, update=update, ephemeral=update)
    plan = core.plan_messages(store, sess, core.parse_messages([{"version": "1.0", "createSurface": surface}]))
    asyncio.run(core.commit(store, sess, plan.work, ops))
    base = {"user": {"id": "U1"}, "channel": {"id": "C1"}, "message": {"ts": "4.4"}}
    asyncio.run(core.handle_click(dict(base, state={"values": {}}), {"action_id": "a2ui:btn:go", "value": '{"c":"go"}'},
                                  store=store, slack=ops, inject=lambda k, t: True, authorize=lambda a, u: None))
    blocks = updates[-2]["blocks"]  # [-1] is the ephemeral
    note = next(b for b in blocks if b.get("block_id") == "a2ui:b:note")
    assert note["dispatch_action"] is True  # flagged field becomes live
    fixed = dict(base, state={"values": {"a2ui:b:note": {"a2ui:in:note": {"type": "plain_text_input", "value": "hi"}}}})
    assert asyncio.run(core.handle_click(fixed, {"action_id": "a2ui:in:note", "block_id": "a2ui:b:note"}, store=store,
                                         slack=ops, inject=lambda k, t: True, authorize=lambda a, u: None)) == "live_update"
    assert "Add a note" not in str(updates[-1]["blocks"])
    assert "checkErrors" not in store.find_by_message("C1", "4.4")[1]["ui"]
