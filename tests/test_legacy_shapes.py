"""v0.8-shaped components (nested ``component``, ``explicitList``, ``literalString`` / ``path``,
v0.8 actions) are normalized once at ingestion, so a click resolves the same action the card
rendered. Regression: a v0.8 Button rendered fine but its press resolved to nothing and was
dropped silently."""
import asyncio
import json
import logging

import pytest

SESSION_KEY = "agent:main:slack:group:C1:1699.0001"


@pytest.fixture
def store(core, tmp_path):
    return core.SurfaceStore(tmp_path / "surfaces.json")


class FakeSlack:
    def __init__(self):
        self.calls = []
        self._n = 0

    async def post(self, *, channel, thread_ts, text, blocks, **_):
        self._n += 1
        self.calls.append(("post", channel, thread_ts, text, blocks))
        return {"ts": f"1700000000.00{self._n}", "channel": channel}

    async def update(self, *, channel, ts, text, blocks, **_):
        self.calls.append(("update", channel, ts, text, blocks))
        return {}

    async def ephemeral(self, *, channel, user, text, thread_ts=None):
        self.calls.append(("ephemeral", channel, user, text))
        return {}

    def ops(self, core):
        return core.SlackOps(post=self.post, update=self.update, ephemeral=self.ephemeral)


def session(core):
    return core.Session(platform="slack", chat_id="C1", thread_id="1699.0001", session_key=SESSION_KEY,
                        actor_id="UREQUESTER", actor_name="Ada", chat_type="group", team_id="T1")


def run(coro):
    return asyncio.run(coro)


def allow(authority, user):
    return None


def v08_components():
    """The payload an agent actually sent (v0.8 nested shape, v1.0 event action)."""
    return [
        {"id": "root", "component": {"Card": {"child": "col"}}},
        {"id": "col", "component": {"Column": {"children": {"explicitList": ["title", "note", "approve"]}}}},
        {"id": "title", "component": {"Text": {"text": {"literalString": "Approve the release?"}, "usageHint": "h2"}}},
        {"id": "note", "component": {"TextField": {"label": {"literalString": "Note"}, "value": {"path": "/form/note"}}}},
        {"id": "approve_t", "component": {"Text": {"text": {"literalString": "Approve"}}}},
        {"id": "approve", "component": {"Button": {"child": "approve_t", "variant": "primary", "action": {
            "event": {"name": "approve", "context": {"note": {"@path": "/form/note"}}}}}}},
    ]


def create(core, store, slack, comps):
    sess = session(core)
    plan = core.plan_messages(store, sess, core.parse_messages([{"version": "1.0", "createSurface": {
        "surfaceId": "rel", "catalogId": "https://a2ui.org/specification/v1_0/catalogs/basic/catalog.json",
        "components": comps, "dataModel": {"form": {"note": ""}}}}]))
    run(core.commit(store, sess, plan.work, slack.ops(core)))
    return plan


def note_input(rec):
    return next((bid, spec) for bid, spec in rec["inputs"].items() if spec["path"] == "/form/note")


def press(core, store, slack, component, injected, values=None, action_id=None):
    rec = store.find_by_message("C1", "1700000000.001")[1]
    action_id = action_id or next(a for a, b in rec["buttons"].items() if b["component"] == component)
    body = {"type": "block_actions", "user": {"id": "UREQUESTER"}, "channel": {"id": "C1"},
            "container": {"channel_id": "C1", "message_ts": "1700000000.001"},
            "message": {"ts": "1700000000.001", "thread_ts": "1699.0001", "blocks": []},
            "state": {"values": values or {}}}
    action = {"action_id": action_id, "value": json.dumps({"c": component, "p": ""})}
    return run(core.handle_click(body, action, store=store, slack=slack.ops(core),
                                 inject=lambda k, t: injected.append((k, t)) or True, authorize=allow))


# --- normalization ------------------------------------------------------------------

def test_normalize_component_v08_to_canonical(renderer):
    out = renderer.normalize_components(v08_components())
    by = {c["id"]: c for c in out}
    assert by["root"] == {"id": "root", "component": "Card", "child": "col"}
    assert by["col"]["children"] == ["title", "note", "approve"]
    assert by["title"] == {"id": "title", "component": "Text", "text": "Approve the release?", "usageHint": "h2"}
    assert by["note"]["value"] == {"@path": "/form/note"} and by["note"]["label"] == "Note"
    assert by["approve"]["action"] == {"event": {"name": "approve", "context": {"note": {"@path": "/form/note"}}}}
    # canonical input is a fixed point
    assert renderer.normalize_components(out) == out


def test_normalize_v08_action_list_context_and_template(renderer):
    comp = renderer.normalize_component({"id": "b", "weight": 1, "component": {"Button": {
        "child": "t", "action": {"name": "go", "context": [{"key": "x", "value": {"path": "/a"}},
                                                         {"key": "y", "value": {"literalNumber": 3}}]}}}})
    assert comp == {"id": "b", "component": "Button", "weight": 1, "child": "t",
                    "action": {"event": {"name": "go", "context": {"x": {"@path": "/a"}, "y": 3}}}}
    lst = renderer.normalize_component({"id": "l", "component": {"List": {"children": {
        "template": {"componentId": "row", "dataBinding": "/items"}}}}})
    assert lst["children"] == {"componentId": "row", "path": "/items"}


# --- ingestion + click (the production bug) -----------------------------------------

def test_v08_payload_click_approve_sends_action_with_typed_note(core, store):
    slack = FakeSlack()
    plan = create(core, store, slack, v08_components())
    assert plan.errors == []
    assert any("normalized to v1.0" in n for n in plan.notes)
    rec = store.find_by_message("C1", "1700000000.001")[1]
    # stored canonical: every consumer sees the v1.0 flat shape
    assert all(isinstance(c["component"], str) for c in rec["components"])
    bid, spec = note_input(rec)
    injected = []
    out = press(core, store, slack, "approve", injected,
                values={bid: {spec["action_id"]: {"type": "plain_text_input", "value": "ship it after QA"}}})
    assert out == "injected"
    (key, text), = injected
    assert key == SESSION_KEY
    first = text.split("\n")[0]
    assert "action=approve" in first and json.loads(first.split("context=", 1)[1]) == {"note": "ship it after QA"}


def test_v08_action_shape_with_list_context(core, store):
    comps = v08_components()
    comps[-1] = {"id": "approve", "component": {"Button": {"child": "approve_t", "action": {
        "name": "approve", "context": [{"key": "note", "value": {"path": "/form/note"}}]}}}}
    slack = FakeSlack()
    create(core, store, slack, comps)
    rec = store.find_by_message("C1", "1700000000.001")[1]
    bid, spec = note_input(rec)
    injected = []
    out = press(core, store, slack, "approve", injected,
                values={bid: {spec["action_id"]: {"type": "plain_text_input", "value": "lgtm"}}})
    assert out == "injected"
    assert json.loads(injected[0][1].split("\n")[0].split("context=", 1)[1]) == {"note": "lgtm"}


def test_old_format_stored_surface_still_clicks(core, store, renderer):
    """A surfaces.json written by an older version holds the raw v0.8 shape: normalize on read."""
    slack = FakeSlack()
    create(core, store, slack, v08_components())
    key, rec = store.find_by_message("C1", "1700000000.001")
    rec["components"] = v08_components()  # as the old version stored it
    store.put(key, rec)
    assert renderer.find_component(store.get(key), "approve")["component"] == "Button"
    bid, spec = note_input(rec)
    injected = []
    out = press(core, store, slack, "approve", injected,
                values={bid: {spec["action_id"]: {"type": "plain_text_input", "value": "old card"}}})
    assert out == "injected"
    assert '"note":"old card"' in injected[0][1] and "action=approve" in injected[0][1]


def test_update_components_in_v08_shape(core, store):
    slack = FakeSlack()
    create(core, store, slack, v08_components())
    sess = session(core)
    plan = core.plan_messages(store, sess, core.parse_messages([{"version": "1.0", "updateComponents": {
        "surfaceId": "rel", "components": [
            {"id": "col", "component": {"Column": {"children": {"explicitList": ["title", "note", "approve", "hold"]}}}},
            {"id": "hold_t", "component": {"Text": {"text": {"literalString": "Hold"}}}},
            {"id": "hold", "component": {"Button": {"child": "hold_t", "action": {
                "name": "hold", "context": [{"key": "why", "value": {"path": "/form/note"}}]}}}}]}}]))
    assert plan.errors == [] and any("normalized to v1.0" in n for n in plan.notes)
    run(core.commit(store, sess, plan.work, slack.ops(core)))
    rec = store.find_by_message("C1", "1700000000.001")[1]
    assert all(isinstance(c["component"], str) for c in rec["components"])
    assert {b["component"] for b in rec["buttons"].values()} == {"approve", "hold"}
    bid, spec = note_input(rec)
    injected = []
    out = press(core, store, slack, "hold", injected,
                values={bid: {spec["action_id"]: {"type": "plain_text_input", "value": "wait"}}})
    assert out == "injected"
    assert "action=hold" in injected[0][1] and '"why":"wait"' in injected[0][1]


def test_update_components_upgrades_old_stored_record(core, store):
    slack = FakeSlack()
    create(core, store, slack, v08_components())
    key, rec = store.find_by_message("C1", "1700000000.001")
    rec["components"] = v08_components()
    store.put(key, rec)
    sess = session(core)
    plan = core.plan_messages(store, sess, core.parse_messages([{"version": "1.0", "updateComponents": {
        "surfaceId": "rel", "components": [{"id": "title", "component": "Text", "text": "New title"}]}}]))
    assert plan.errors == []
    stored = plan.work[key]["components"]
    assert all(isinstance(c["component"], str) for c in stored)


# --- never fail silently ------------------------------------------------------------

def test_actionless_button_tells_presser_and_reports_error(core, store, caplog):
    comps = v08_components()
    comps[-1] = {"id": "approve", "component": {"Button": {"child": "approve_t"}}}  # no action
    slack = FakeSlack()
    create(core, store, slack, comps)
    injected = []
    with caplog.at_level(logging.WARNING):
        out = press(core, store, slack, "approve", injected)
    assert out == "no_action"
    assert slack.calls[-1] == ("ephemeral", "C1", "UREQUESTER",
                               "This button has no action attached; nothing was sent to the agent.")
    assert not any("[A2UI action]" in t for _, t in injected)  # no action turn
    (key, text), = injected
    assert key == SESSION_KEY and text.startswith("[A2UI error] ")
    err = json.loads(text[len("[A2UI error] "):])["error"]
    assert err["code"] == "VALIDATION_FAILED" and err["surfaceId"] == "rel" and "'approve'" in err["message"]
    assert any("surfaceId=rel" in r.getMessage() and "component=approve" in r.getMessage()
               for r in caplog.records if r.levelno == logging.WARNING)
    assert store.find_by_message("C1", "1700000000.001")[1]["frozen"] is False


def test_link_button_stays_quiet(core, store):
    comps = v08_components()
    comps[-1] = {"id": "approve", "component": {"Button": {"child": "approve_t", "action": {
        "functionCall": {"call": "openUrl", "args": {"url": "https://example.com"}}}}}}
    slack = FakeSlack()
    create(core, store, slack, comps)
    injected = []
    before = len(slack.calls)
    out = press(core, store, slack, "approve", injected)
    assert out in ("no_event", "local_function")
    assert injected == [] and len(slack.calls) == before
