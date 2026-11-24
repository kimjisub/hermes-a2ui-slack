"""Modal -> a real Slack modal: views.open, submit with @checks via response_action, view actions."""
import asyncio
import json

BASIC = "https://a2ui.org/specification/v1_0/catalogs/basic/catalog.json"


def feedback_surface():
    return {"surfaceId": "fb", "catalogId": BASIC, "dataModel": {"fb": {"email": "", "rating": ["5"], "ok": False}},
            "components": [
                {"id": "root", "component": "Column", "children": ["intro", "dlg"]},
                {"id": "intro", "component": "Text", "text": "Tell us how it went."},
                {"id": "dlg", "component": "Modal", "trigger": "open", "content": "form",
                 "@accessibility": {"label": "Send feedback"}},
                {"id": "open", "component": "Button", "child": "openl", "action": {"event": {"name": "open"}}},
                {"id": "openl", "component": "Text", "text": "Give feedback"},
                {"id": "form", "component": "Column", "children": ["email", "rating", "ok", "send", "skip"]},
                {"id": "email", "component": "TextField", "label": "Email", "value": {"@path": "/fb/email"},
                 "@checks": [{"condition": {"@call": "email", "args": {"value": {"@path": "/fb/email"}}}}]},
                {"id": "rating", "component": "ChoicePicker", "label": "Rating", "value": {"@path": "/fb/rating"},
                 "options": [{"label": str(i), "value": str(i)} for i in range(1, 6)]},
                {"id": "ok", "component": "CheckBox", "label": "You may contact me", "value": {"@path": "/fb/ok"}},
                {"id": "send", "component": "Button", "child": "sendl", "variant": "primary",
                 "action": {"event": {"name": "feedback", "context": {"email": {"@path": "/fb/email"},
                                                                      "rating": {"@path": "/fb/rating"}}}}},
                {"id": "sendl", "component": "Text", "text": "Send"},
                {"id": "skip", "component": "Button", "child": "skipl", "action": {"event": {"name": "skip"}}},
                {"id": "skipl", "component": "Text", "text": "Skip"}]}


class Slack:
    def __init__(self):
        self.calls = []

    async def post(self, **kw):
        self.calls.append(("post", kw))
        return {"ts": "8.8", "channel": "C1"}

    async def update(self, **kw):
        self.calls.append(("update", kw))
        return {}

    async def ephemeral(self, **kw):
        self.calls.append(("ephemeral", kw))
        return {}

    async def open_view(self, **kw):
        self.calls.append(("open_view", kw))
        return {}

    async def update_view(self, **kw):
        self.calls.append(("update_view", kw))
        return {}

    def ops(self, core):
        return core.SlackOps(post=self.post, update=self.update, ephemeral=self.ephemeral,
                             open_view=self.open_view, update_view=self.update_view)


def setup(core, tmp_path):
    store, slack = core.SurfaceStore(tmp_path / "s.json"), Slack()
    sess = core.Session("slack", "C1", "1.0", "sk", "U1", "Ada")
    plan = core.plan_messages(store, sess, core.parse_messages([{"version": "1.0", "createSurface": feedback_surface()}]))
    assert plan.errors == []
    asyncio.run(core.commit(store, sess, plan.work, slack.ops(core)))
    return store, slack


def open_modal(core, store, slack):
    body = {"user": {"id": "U1"}, "channel": {"id": "C1"}, "message": {"ts": "8.8"}, "trigger_id": "trig.1",
            "container": {"type": "message"}, "state": {"values": {}}}
    out = asyncio.run(core.handle_click(body, {"action_id": "a2ui:modal:dlg", "value": "{}"}, store=store,
                                        slack=slack.ops(core), inject=lambda k, t: True, authorize=lambda a, u: None))
    assert out == "modal_opened"
    return slack.calls[-1][1]["view"]


def test_trigger_renders_in_card_and_content_does_not(renderer):
    out = renderer.render_surface(feedback_surface())
    assert [b["type"] for b in out.blocks] == ["section", "actions"]
    trigger = out.blocks[1]["elements"][0]
    assert trigger["action_id"] == "a2ui:modal:dlg" and trigger["text"]["text"] == "Give feedback"
    assert out.modals == {"a2ui:modal:dlg": {"modal": "dlg", "scope": "", "index": None}}


def test_open_builds_a_modal_view_with_submit(core, tmp_path):
    store, slack = setup(core, tmp_path)
    view = open_modal(core, store, slack)
    assert view["type"] == "modal" and view["callback_id"] == "a2ui:modal"
    assert view["title"]["text"] == "Send feedback" and view["submit"]["text"] == "Send"
    assert view["close"]["text"] == "Cancel"
    types = [b["type"] for b in view["blocks"]]
    assert types == ["input", "input", "actions", "actions"]  # email, rating, checkbox, the Skip button
    assert view["blocks"][3]["elements"][0]["action_id"] == "a2ui:btn:skip"
    meta = json.loads(view["private_metadata"])
    assert meta["m"] == "dlg" and meta["k"].endswith(":fb")


def submission(view, email, rating="4"):
    return {"user": {"id": "U1"}, "view": {"id": "V1", "private_metadata": view["private_metadata"], "state": {"values": {
        "a2ui:b:email": {"a2ui:in:email": {"type": "plain_text_input", "value": email}},
        "a2ui:b:rating": {"a2ui:in:rating": {"type": "radio_buttons", "selected_option": {"value": rating}}}}}}}


def test_submit_with_failing_checks_answers_response_action_errors(core, tmp_path):
    store, slack = setup(core, tmp_path)
    view = open_modal(core, store, slack)
    injected = []
    payload, follow = asyncio.run(core.handle_view_submission(
        submission(view, "not-an-email"), store=store, slack=slack.ops(core),
        inject=lambda k, t: injected.append(t) or True, authorize=lambda a, u: None))
    assert payload == {"response_action": "errors",
                       "errors": {"a2ui:b:email": "Please enter a valid email address (e.g. user@example.com)."}}
    assert follow is None and injected == []


def test_submit_fires_the_primary_button_action(core, tmp_path):
    store, slack = setup(core, tmp_path)
    view = open_modal(core, store, slack)
    injected = []
    payload, follow = asyncio.run(core.handle_view_submission(
        submission(view, "ada@example.com"), store=store, slack=slack.ops(core),
        inject=lambda k, t: injected.append(t) or True, authorize=lambda a, u: None))
    assert payload is None  # plain ack closes the modal
    assert asyncio.run(follow()) == "injected"
    assert injected[0].startswith('[A2UI action] surface=fb action=feedback context={"email":"ada@example.com","rating":["4"]}')
    card = slack.calls[-1][1]["blocks"]
    assert "✅ <@U1> → *Send* · sent to the agent" in json.dumps(card, ensure_ascii=False)


def test_button_inside_modal_and_non_input_failures(core, tmp_path):
    store, slack = setup(core, tmp_path)
    view = open_modal(core, store, slack)
    injected = []
    body = {"user": {"id": "U1"}, "container": {"type": "view"},
            "view": {"id": "V1", "private_metadata": view["private_metadata"], "state": {"values": {}}}}
    out = asyncio.run(core.handle_click(body, {"action_id": "a2ui:btn:skip", "value": '{"c":"skip","p":""}'},
                                        store=store, slack=slack.ops(core),
                                        inject=lambda k, t: injected.append(t) or True, authorize=lambda a, u: None))
    assert out == "injected" and "action=skip" in injected[0]
    kind, kw = slack.calls[-1]
    assert kind == "update_view" and kw["view_id"] == "V1" and "Sent to the agent" in json.dumps(kw["view"])
    # the submit button's own check cannot use response_action=errors: the view is re-rendered instead
    surface = feedback_surface()
    surface["surfaceId"] = "fb2"
    send = next(c for c in surface["components"] if c["id"] == "send")
    send["@checks"] = [{"condition": {"@path": "/fb/ok"}, "message": "Please allow contact"}]
    sess = core.Session("slack", "C1", "1.0", "sk", "U1", "Ada")
    slack.post = lambda **kw: _ts("9.9")
    plan = core.plan_messages(store, sess, core.parse_messages([{"version": "1.0", "createSurface": surface}]))
    asyncio.run(core.commit(store, sess, plan.work, slack.ops(core)))
    meta = json.dumps({"k": core.surface_key("sk", "fb2"), "m": "dlg", "p": "", "i": None})
    payload, _ = asyncio.run(core.handle_view_submission(
        submission({"private_metadata": meta}, "ada@example.com"), store=store, slack=slack.ops(core),
        inject=lambda k, t: True, authorize=lambda a, u: None))
    assert payload["response_action"] == "update" and "Please allow contact" in json.dumps(payload["view"])


async def _ts(ts):
    return {"ts": ts, "channel": "C1"}


def test_modal_wires_view_submission_listener(plugin):
    registered = []

    class App:
        client = None

        def view(self, constraint):
            def deco(fn):
                registered.append((constraint, fn))
                return fn
            return deco

    async def factory():
        plugin._wire(App(), None)

    asyncio.run(factory())
    assert registered and registered[0][0] == "a2ui:modal" and registered[0][1] is plugin._on_view
    plugin._rt.app = plugin._rt.loop = plugin._rt.adapter = None
