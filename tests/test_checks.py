"""@checks validation on button press (A2UI v1.0 "Component Validation & Check Rules")."""
import asyncio
import json

BASIC = "https://a2ui.org/specification/v1_0/catalogs/basic/catalog.json"


def form(button_checks=None):
    return [{"version": "1.0", "createSurface": {
        "surfaceId": "signup", "catalogId": BASIC, "dataModel": {"f": {"name": "", "email": "", "terms": False}},
        "components": [
            {"id": "root", "component": "Column", "children": ["name", "email", "terms", "go"]},
            {"id": "name", "component": "TextField", "label": "Name", "value": {"@path": "/f/name"},
             "@checks": [{"condition": {"@call": "required", "args": {"value": {"@path": "/f/name"}}},
                          "message": "Name is required"},
                         {"condition": {"@call": "length", "args": {"value": {"@path": "/f/name"}, "max": 10}},
                          "message": "Name is too long"}]},
            {"id": "email", "component": "TextField", "label": "Email", "value": {"@path": "/f/email"},
             "@checks": [{"condition": {"@call": "email", "args": {"value": {"@path": "/f/email"}}}}]},
            {"id": "terms", "component": "CheckBox", "label": "I agree", "value": {"@path": "/f/terms"}},
            {"id": "go", "component": "Button", "child": "gol", "variant": "primary",
             "action": {"event": {"name": "signup", "context": {"name": {"@path": "/f/name"}, "email": {"@path": "/f/email"}}}},
             "@checks": button_checks or [{"condition": {"@path": "/f/terms"}, "message": "Accept the terms"}]},
            {"id": "gol", "component": "Text", "text": "Sign up"},
        ]}}]


class Slack:
    def __init__(self):
        self.calls = []

    async def post(self, **kw):
        self.calls.append(("post", kw))
        return {"ts": "5.5", "channel": kw["channel"]}

    async def update(self, **kw):
        self.calls.append(("update", kw))
        return {}

    async def ephemeral(self, **kw):
        self.calls.append(("ephemeral", kw))
        return {}


def setup(core, tmp_path, messages):
    store = core.SurfaceStore(tmp_path / "s.json")
    sess = core.Session("slack", "C1", "1.0", "sk", "U1", "Ada")
    slack = Slack()
    ops = core.SlackOps(post=slack.post, update=slack.update, ephemeral=slack.ephemeral)
    plan = core.plan_messages(store, sess, core.parse_messages(messages))
    assert plan.errors == []
    asyncio.run(core.commit(store, sess, plan.work, ops))
    return store, slack, ops


def press(core, store, ops, values, injected):
    body = {"user": {"id": "U1"}, "channel": {"id": "C1"}, "message": {"ts": "5.5"}, "state": {"values": values}}
    return asyncio.run(core.handle_click(body, {"action_id": "a2ui:btn:go", "value": '{"c":"go","p":""}'},
                                         store=store, slack=ops, inject=lambda k, t: injected.append(t) or True,
                                         authorize=lambda a, u: None))


def vals(name="", email="", terms=False):
    return {"a2ui:b:name": {"a2ui:in:name": {"type": "plain_text_input", "value": name}},
            "a2ui:b:email": {"a2ui:in:email": {"type": "plain_text_input", "value": email}},
            "a2ui:b:terms": {"a2ui:in:terms": {"type": "checkboxes",
                                               "selected_options": [{"value": "true"}] if terms else []}}}


def test_failed_checks_block_the_press_and_show_inline(core, tmp_path):
    store, slack, ops = setup(core, tmp_path, form())
    injected = []
    assert press(core, store, ops, vals(name="Ada Lovelace the 1st", email="nope"), injected) == "checks_failed"
    assert injected == []
    kind, upd = slack.calls[-2]
    assert kind == "update"
    blocks = upd["blocks"]
    ids = [b.get("block_id") for b in blocks]
    # the error context sits right under the failing field, and the card stays interactive
    after_name = blocks[ids.index("a2ui:b:name") + 1]
    assert after_name["type"] == "context" and "Name is too long" in after_name["elements"][0]["text"]
    after_email = blocks[ids.index("a2ui:b:email") + 1]
    assert "valid email address" in after_email["elements"][0]["text"]
    assert any(b["type"] == "actions" and b["elements"][0].get("action_id") == "a2ui:btn:go" for b in blocks)
    assert "Accept the terms" in json.dumps(blocks)
    kind, eph = slack.calls[-1]
    assert kind == "ephemeral" and eph["text"].startswith("Please fix the form first")
    rec = store.find_by_message("C1", "5.5")[1]
    assert rec["frozen"] is False and set(rec["ui"]["checkErrors"]) == {"name", "email", "go"}
    assert rec["dataModel"]["f"]["name"] == "Ada Lovelace the 1st"  # typed values are kept


def test_passing_checks_inject_and_clear_errors(core, tmp_path):
    store, slack, ops = setup(core, tmp_path, form())
    injected = []
    press(core, store, ops, vals(), injected)
    assert press(core, store, ops, vals(name="Ada", email="ada@example.com", terms=True), injected) == "injected"
    assert len(injected) == 1 and '"email":"ada@example.com"' in injected[0]
    rec = store.find_by_message("C1", "5.5")[1]
    assert "checkErrors" not in rec["ui"] and rec["frozen"] is True


def test_button_check_combinators_and_warnings(renderer):
    surface = json.loads(json.dumps(form([
        {"condition": {"@call": "or", "args": {"values": [
            {"@call": "required", "args": {"value": {"@path": "/f/email"}}},
            {"@call": "required", "args": {"value": {"@path": "/f/phone"}}}]}},
         "message": "Give an email or a phone"},
        {"condition": {"@path": "/v"}}])[0]["createSurface"]))
    surface["dataModel"] = {"f": {"name": "Ada", "email": "", "phone": ""},
                            "v": {"valid": False, "message": "Heads up", "severity": "warning"}}
    failures = renderer.press_failures(surface, "go")
    assert set(failures) == {"email", "go"}
    msgs = [f["message"] for f in failures["go"]]
    assert msgs == ["Give an email or a phone", "Heads up"]
    surface["dataModel"]["f"].update(email="a@b.co")
    assert renderer.press_failures(surface, "go") == {}  # the remaining warning does not block


def test_template_button_checks_use_item_scope(renderer):
    surface = {"surfaceId": "s", "catalogId": BASIC, "dataModel": {"items": [{"qty": 0}, {"qty": 2}]}, "components": [
        {"id": "root", "component": "List", "children": {"componentId": "row", "path": "/items"}},
        {"id": "row", "component": "Button", "child": "l", "action": {"event": {"name": "buy"}},
         "@checks": [{"condition": {"@call": "numeric", "args": {"value": {"@path": "qty"}, "min": 1}},
                      "message": "Out of stock"}]},
        {"id": "l", "component": "Text", "text": "Buy"}]}
    assert set(renderer.press_failures(surface, "row", "/items/0")) == {"row@/items/0"}
    assert renderer.press_failures(surface, "row", "/items/1") == {}


def test_only_inputs_the_action_sends_block_it(renderer):
    surface = json.loads(json.dumps(form()[0]["createSurface"]))
    surface["components"].append({"id": "cancel", "component": "Button", "child": "gol",
                                  "action": {"event": {"name": "cancel"}}})
    assert renderer.press_failures(surface, "cancel") == {}          # sends nothing: not blocked
    assert set(renderer.press_failures(surface, "go")) == {"name", "email", "go"}
    surface["sendDataModel"] = True                                    # sends everything
    assert set(renderer.press_failures(surface, "cancel")) == {"name", "email"}
