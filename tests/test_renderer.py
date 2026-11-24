import json
from pathlib import Path

import pytest

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


def surface(*components, data=None, sid="s1"):
    return {"surfaceId": sid, "components": list(components), "dataModel": data or {}}


def T(id, text, **kw):
    return {"id": id, "component": "Text", "text": text, **kw}


def B(id, label_id, name="go", ctx=None, **kw):
    return {"id": id, "component": "Button", "child": label_id,
            "action": {"event": {"name": name, "context": ctx or {}}}, **kw}


def render(renderer, *components, **kw):
    data = kw.pop("data", None)
    return renderer.render_surface(surface(*components, data=data), **kw)


# --- golden fixtures per component ---------------------------------------------------

def test_text_body_caption_heading(renderer):
    out = render(renderer,
                 {"id": "root", "component": "Column", "children": ["h", "b", "c", "h3", "legacy"]},
                 T("h", "# Title"), T("b", "**bold** and *it* [link](https://a.b) <x>"),
                 T("c", "small", variant="caption"), T("h3", "### Sub"), T("legacy", "Big", usageHint="h1"))
    assert out.blocks == [
        {"type": "header", "text": {"type": "plain_text", "text": "Title", "emoji": True}},
        {"type": "section", "text": {"type": "mrkdwn", "text": "*bold* and _it_ <https://a.b|link> &lt;x&gt;"}},
        {"type": "context", "elements": [{"type": "mrkdwn", "text": "small"}]},
        {"type": "section", "text": {"type": "mrkdwn", "text": "*Sub*"}},
        {"type": "header", "text": {"type": "plain_text", "text": "Big", "emoji": True}},
    ]
    assert out.text.startswith("Title · bold and *it* link")


def test_column_card_divider(renderer):
    out = render(renderer,
                 {"id": "root", "component": "Column", "children": ["a", "card", "d", "b"]},
                 T("a", "A"), {"id": "card", "component": "Card", "child": "inner"}, T("inner", "In"),
                 {"id": "d", "component": "Divider"}, T("b", "B"))
    assert [b["type"] for b in out.blocks] == ["section", "divider", "section", "divider", "section"]


def test_row_of_buttons_is_one_actions_block(renderer):
    out = render(renderer,
                 {"id": "root", "component": "Row", "children": ["ok", "no"]},
                 B("ok", "okl", "approve", variant="primary"), T("okl", "Approve"),
                 B("no", "nol", "reject"), T("nol", "Reject"))
    assert out.blocks == [{"type": "actions", "block_id": "a2ui:b:act:ok", "elements": [
        {"type": "button", "action_id": "a2ui:btn:ok", "text": {"type": "plain_text", "text": "Approve", "emoji": True},
         "value": '{"c":"ok","p":""}', "style": "primary"},
        {"type": "button", "action_id": "a2ui:btn:no", "text": {"type": "plain_text", "text": "Reject", "emoji": True},
         "value": '{"c":"no","p":""}'},
    ]}]
    assert set(out.buttons) == {"a2ui:btn:ok", "a2ui:btn:no"}


def test_row_of_texts_becomes_fields_and_icon_row_context(renderer):
    out = render(renderer, {"id": "root", "component": "Column", "children": ["r1", "r2"]},
                 {"id": "r1", "component": "Row", "children": ["x", "y"]}, T("x", "*X*"), T("y", "Y"),
                 {"id": "r2", "component": "Row", "children": ["i", "c"]}, {"id": "i", "component": "Icon", "name": "mail"},
                 T("c", "cap", variant="caption"))
    assert out.blocks[0] == {"type": "section", "fields": [{"type": "mrkdwn", "text": "_X_"}, {"type": "mrkdwn", "text": "Y"}]}
    assert out.blocks[1] == {"type": "context", "elements": [{"type": "mrkdwn", "text": "✉️"}, {"type": "mrkdwn", "text": "cap"}]}


def test_image_variants_and_bad_url(renderer):
    out = render(renderer, {"id": "root", "component": "Column", "children": ["a", "b", "c"]},
                 {"id": "a", "component": "Image", "url": "https://x/y.png", "description": "pic"},
                 {"id": "b", "component": "Image", "url": "https://x/a.png", "variant": "avatar"},
                 {"id": "c", "component": "Image", "url": "javascript:1"})
    assert out.blocks[0] == {"type": "image", "image_url": "https://x/y.png", "alt_text": "pic"}
    assert out.blocks[1] == {"type": "context", "elements": [{"type": "image", "image_url": "https://x/a.png", "alt_text": "image"}]}
    assert out.blocks[2]["type"] == "context" and "🖼️" in out.blocks[2]["elements"][0]["text"]


def test_open_url_button_is_link(renderer):
    out = render(renderer, {"id": "root", "component": "Button", "child": "l",
                            "action": {"functionCall": {"call": "openUrl", "args": {"url": "https://a2ui.org"}}}},
                 T("l", "Docs"))
    button = out.blocks[0]["elements"][0]
    assert button["url"] == "https://a2ui.org" and button["text"]["text"] == "Docs"


def test_textfield_variants(renderer):
    out = render(renderer, {"id": "root", "component": "Column", "children": ["s", "l", "n"]},
                 {"id": "s", "component": "TextField", "label": "Name", "value": {"@path": "/f/name"}, "placeholder": "who"},
                 {"id": "l", "component": "TextField", "label": "Note", "value": {"@path": "/f/note"}, "variant": "longText"},
                 {"id": "n", "component": "TextField", "label": "Qty", "value": {"@path": "/f/qty"}, "variant": "number"},
                 data={"f": {"name": "Kim", "qty": 3}})
    s, l, n = out.blocks
    assert s == {"type": "input", "block_id": "a2ui:b:s", "optional": True,
                 "label": {"type": "plain_text", "text": "Name", "emoji": True},
                 "element": {"type": "plain_text_input", "multiline": False, "initial_value": "Kim",
                             "placeholder": {"type": "plain_text", "text": "who", "emoji": True}, "action_id": "a2ui:in:s"}}
    assert l["element"]["multiline"] is True and "initial_value" not in l["element"]
    assert n["element"] == {"type": "number_input", "is_decimal_allowed": True, "initial_value": "3", "action_id": "a2ui:in:n"}
    assert out.inputs["a2ui:b:n"] == {"action_id": "a2ui:in:n", "path": "/f/qty", "kind": "number"}


def test_checkbox(renderer):
    out = render(renderer, {"id": "root", "component": "CheckBox", "label": "Agree", "value": {"@path": "/ok"}}, data={"ok": True})
    opt = {"text": {"type": "plain_text", "text": "Agree", "emoji": True}, "value": "true"}
    assert out.blocks == [{"type": "actions", "block_id": "a2ui:b:root", "elements": [
        {"type": "checkboxes", "options": [opt], "initial_options": [opt], "action_id": "a2ui:in:root"}]}]
    assert out.inputs["a2ui:b:root"]["kind"] == "bool"


@pytest.mark.parametrize("variant,n,etype", [
    ("mutuallyExclusive", 3, "radio_buttons"), ("mutuallyExclusive", 12, "static_select"),
    ("multipleSelection", 3, "checkboxes"), ("multipleSelection", 12, "multi_static_select"),
])
def test_choice_picker_element_choice(renderer, variant, n, etype):
    opts = [{"label": f"L{i}", "value": f"v{i}"} for i in range(n)]
    out = render(renderer, {"id": "root", "component": "ChoicePicker", "label": "Pick", "variant": variant,
                            "options": opts, "value": {"@path": "/sel"}}, data={"sel": ["v1"]})
    el = out.blocks[0]["element"]
    assert el["type"] == etype and len(el["options"]) == n
    if variant == "mutuallyExclusive":
        assert el["initial_option"]["value"] == "v1"
    else:
        assert [o["value"] for o in el["initial_options"]] == ["v1"]


def test_multiple_choice_v08_alias_and_option_cap(renderer):
    opts = [{"label": f"L{i}", "value": f"v{i}"} for i in range(150)]
    out = render(renderer, {"id": "root", "component": "MultipleChoice", "options": opts,
                            "selections": {"path": "/s"}, "maxAllowedSelections": 3}, data={"s": []})
    el = out.blocks[0]["element"]
    assert el["type"] == "multi_static_select" and len(el["options"]) == 100


def test_list_template_with_relative_paths(renderer):
    out = render(renderer,
                 {"id": "root", "component": "List", "children": {"componentId": "item", "path": "/people"}},
                 {"id": "item", "component": "Row", "children": ["nm", "btn"]},
                 T("nm", {"@call": "formatString", "args": {"value": "${@index(offset: 1)}. ${name}"}}),
                 B("btn", "bl", "pick", ctx={"who": {"@path": "name"}}), T("bl", "Pick"),
                 data={"people": [{"name": "A"}, {"name": "B"}]})
    texts = [b["text"]["text"] for b in out.blocks if b["type"] == "section"]
    assert texts == ["1. A", "2. B"]
    aids = [e["action_id"] for b in out.blocks if b["type"] == "actions" for e in b["elements"]]
    assert aids == ["a2ui:btn:btn@/people/0", "a2ui:btn:btn@/people/1"]
    assert out.buttons["a2ui:btn:btn@/people/1"] == {"component": "btn", "scope": "/people/1"}


def test_unsupported_and_missing_and_cycle_degrade(renderer):
    out = render(renderer, {"id": "root", "component": "Column", "children": ["x", "ghost", "loop"]},
                 {"id": "x", "component": "Carousel"}, {"id": "loop", "component": "Column", "children": ["loop"]})
    texts = [b["elements"][0]["text"] for b in out.blocks]
    assert "unsupported component: `Carousel`" in texts[0] and "missing component" in texts[1]
    assert any("cycle" in w for w in out.warnings)


def test_empty_and_garbage_never_raise(renderer):
    for bad in ({}, {"components": "nope"}, {"components": [None, 3, {"no": "id"}]}, None):
        out = renderer.render_surface(bad)
        assert out.blocks and out.text


def test_slider_datetime_tabs(renderer):
    out = render(renderer, {"id": "root", "component": "Column", "children": ["sl", "dt", "tm", "tabs"]},
                 {"id": "sl", "component": "Slider", "label": "Vol", "min": 0, "max": 10, "value": {"@path": "/v"}},
                 {"id": "dt", "component": "DateTimeInput", "label": "D", "value": "2026-01-02"},
                 {"id": "tm", "component": "DateTimeInput", "label": "T", "enableDate": False, "enableTime": True, "value": "09:30"},
                 {"id": "tabs", "component": "Tabs", "tabs": [{"title": "One", "child": "t1"}]}, T("t1", "first"),
                 data={"v": 4})
    sl, dt, tm, title, body = out.blocks
    assert sl["element"] == {"type": "number_input", "is_decimal_allowed": True, "min_value": "0", "max_value": "10",
                             "initial_value": "4", "action_id": "a2ui:in:sl"}
    assert dt["element"]["initial_date"] == "2026-01-02" and tm["element"]["initial_time"] == "09:30"
    assert title["text"]["text"] == "*One*" and body["text"]["text"] == "first"


# --- bindings -------------------------------------------------------------------------

def test_binding_resolution(renderer):
    out = render(renderer, {"id": "root", "component": "Column", "children": ["a", "b", "c", "d"]},
                 T("a", {"@path": "/user/name"}), T("b", {"@call": "formatString", "args": {"value": "Hi ${/user/name}!"}}),
                 T("c", {"literalString": "v08"}), T("d", {"@path": "/missing"}),
                 data={"user": {"name": "Ada"}})
    assert [b["text"]["text"] for b in out.blocks] == ["Ada", "Hi Ada!", "v08", " "]


def test_json_pointer_set_get(renderer):
    m = {}
    renderer.set_path(m, "/a/b", 1)
    renderer.set_path(m, "/a/list", [1])
    renderer.set_path(m, "/a/list/-", 2)
    renderer.set_path(m, "/x~1y", "slash")
    assert m == {"a": {"b": 1, "list": [1, 2]}, "x/y": "slash"}
    renderer.set_path(m, "/a/b", None)
    assert renderer.get_path(m, "/a") == {"list": [1, 2]} and renderer.get_path(m, "/a/list/1") == 2
    assert renderer.set_path(m, "/", {"z": 1}) == {"z": 1}


def test_resolve_action_context(renderer):
    s = surface({"id": "root", "component": "Button", "child": "l",
                 "action": {"event": {"name": "save", "userMessage": {"@call": "formatString", "args": {"value": "saving ${/n}"}},
                                      "context": {"n": {"@path": "/n"}, "fixed": "x"}}}}, T("l", "Save"), data={"n": 5})
    act = renderer.resolve_action(s, "root")
    assert act == {"name": "save", "surfaceId": "s1", "sourceComponentId": "root",
                   "context": {"n": 5, "fixed": "x"}, "userMessage": "saving 5"}
    assert renderer.resolve_action(s, "l") is None


def test_apply_state_values_all_kinds(renderer):
    inputs = {
        "b1": {"action_id": "a1", "path": "/f/t", "kind": "text"},
        "b2": {"action_id": "a2", "path": "/f/n", "kind": "number"},
        "b3": {"action_id": "a3", "path": "/f/ok", "kind": "bool"},
        "b4": {"action_id": "a4", "path": "/f/one", "kind": "single"},
        "b5": {"action_id": "a5", "path": "/f/many", "kind": "multi"},
        "b6": {"action_id": "a6", "path": "/f/d", "kind": "date"},
        "b7": {"action_id": "a7", "path": "/f/dt", "kind": "datetime"},
    }
    state = {
        "b1": {"a1": {"type": "plain_text_input", "value": "hello"}},
        "b2": {"a2": {"type": "number_input", "value": "2.5"}},
        "b3": {"a3": {"type": "checkboxes", "selected_options": [{"value": "true"}]}},
        "b4": {"a4": {"type": "radio_buttons", "selected_option": {"value": "x"}}},
        "b5": {"a5": {"type": "checkboxes", "selected_options": [{"value": "p"}, {"value": "q"}]}},
        "b6": {"a6": {"type": "datepicker", "selected_date": "2026-11-27"}},
        "b7": {"a7": {"type": "datetimepicker", "selected_date_time": 0}},
        "stranger": {"zz": {"type": "plain_text_input", "value": "ignored"}},
    }
    m = renderer.apply_state_values({}, inputs, state)
    assert m == {"f": {"t": "hello", "n": 2.5, "ok": True, "one": ["x"], "many": ["p", "q"], "d": "2026-11-27"}}


# --- limits -----------------------------------------------------------------------------

def test_block_limit_keeps_buttons_and_notes_drop(renderer):
    comps = [{"id": "root", "component": "Column", "children": [f"t{i}" for i in range(70)] + ["btns"]}]
    comps += [T(f"t{i}", f"line {i}") for i in range(70)]
    comps += [{"id": "btns", "component": "Row", "children": ["ok"]}, B("ok", "okl"), T("okl", "OK")]
    out = renderer.render_surface(surface(*comps))
    assert len(out.blocks) == 50
    assert any(b["type"] == "actions" for b in out.blocks)
    assert "omitted" in out.blocks[-1]["elements"][0]["text"]
    assert "a2ui:btn:ok" in out.buttons


def test_long_text_split_and_header_and_label_clip(renderer):
    long = "\n".join("x" * 100 for _ in range(70))  # ~7070 chars
    out = render(renderer, {"id": "root", "component": "Column", "children": ["l", "h", "b"]},
                 T("l", long), T("h", "# " + "H" * 300), B("b", "bl"), T("bl", "é" * 120))
    sections = [b for b in out.blocks if b["type"] == "section"]
    assert len(sections) == 3 and all(len(s["text"]["text"]) <= 3000 for s in sections)
    header = next(b for b in out.blocks if b["type"] == "header")
    assert len(header["text"]["text"]) == 150
    button = out.blocks[-1]["elements"][0]
    assert len(button["text"]["text"]) == 75


def test_actions_block_caps_at_25_elements(renderer):
    comps = [{"id": "root", "component": "Row", "children": [f"b{i}" for i in range(30)]}, T("l", "x")]
    comps += [B(f"b{i}", "l") for i in range(30)]
    out = renderer.render_surface(surface(*comps))
    sizes = [len(b["elements"]) for b in out.blocks if b["type"] == "actions"]
    assert sizes == [25, 5]
    ids = [e["action_id"] for b in out.blocks for e in b.get("elements", []) if "action_id" in e]
    assert len(ids) == len(set(ids)) == 30
    assert len({b["block_id"] for b in out.blocks}) == 2


def test_duplicate_ids_are_made_unique(renderer):
    comps = [{"id": "root", "component": "Column", "children": ["b", "b"]}, B("b", "l"), T("l", "x")]
    out = renderer.render_surface(surface(*comps))
    ids = [e["action_id"] for e in out.blocks[0]["elements"]]
    assert ids == ["a2ui:btn:b", "a2ui:btn:b~2"]


def test_frozen_render_drops_buttons_and_shows_values(renderer):
    s = json.loads((EXAMPLES / "dinner_rsvp.a2ui.json").read_text())[0]["createSurface"]
    out = renderer.render_surface(s, interactive=False, footer="✅ done")
    types = {b["type"] for b in out.blocks}
    assert "actions" not in types and "input" not in types
    assert out.blocks[-1] == {"type": "context", "elements": [{"type": "mrkdwn", "text": "✅ done"}]}


# --- examples golden -------------------------------------------------------------------

@pytest.mark.parametrize("name", ["deploy_approval", "dinner_rsvp"])
def test_examples_match_golden(renderer, name):
    s = json.loads((EXAMPLES / f"{name}.a2ui.json").read_text())[0]["createSurface"]
    out = renderer.render_surface(s)
    golden = json.loads((EXAMPLES / f"{name}.blocks.json").read_text())
    assert {"text": out.text, "blocks": out.blocks} == golden
    assert len(out.blocks) <= 50 and out.text


def test_builder_url_roundtrip(renderer):
    from urllib.parse import unquote
    blocks = [{"type": "divider"}]
    url = renderer.block_kit_builder_url(blocks)
    assert url.startswith("https://app.slack.com/block-kit-builder/#")
    assert json.loads(unquote(url.split("#", 1)[1])) == {"blocks": blocks}
