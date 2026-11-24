"""Native Block Kit fidelity: markdown, colour attachments, video, typed inputs, overflow menus,
image galleries, choice widgets, and the conservative re-render after invalid_blocks."""
import asyncio
import json

BASIC = "https://a2ui.org/specification/v1_0/catalogs/basic/catalog.json"


def surface(*components, data=None, **extra):
    return {"surfaceId": "f", "catalogId": BASIC, "components": list(components), "dataModel": data or {}, **extra}


def col(*ids):
    return {"id": "root", "component": "Column", "children": list(ids)}


def T(id, text, **kw):
    return {"id": id, "component": "Text", "text": text, **kw}


def B(id, label, variant=None):
    btn = {"id": id, "component": "Button", "child": id + "_l", "action": {"event": {"name": id}}}
    if variant:
        btn["variant"] = variant
    return [btn, T(id + "_l", label)]


def slack_ext(**kw):
    return {"@metadata": {"extensions": {"slack": kw}}}


def test_block_markdown_uses_markdown_block(renderer):
    md = "**Plan**\n1. Build\n2. Ship\n\n```\nmake deploy\n```\n\n| a | b |\n|---|---|\n| 1 | 2 |"
    out = renderer.render_surface(surface(col("m", "one", "plain"), T("m", md), T("one", "1. single line"),
                                          T("plain", "just *text*")))
    assert out.blocks[0] == {"type": "markdown", "text": md}
    assert out.blocks[1]["type"] == "section" and out.blocks[2]["type"] == "section"
    safe = renderer.render_surface(surface(col("m"), T("m", md)), safe=True)
    assert safe.blocks[0]["type"] == "section"  # conservative mode: mrkdwn only


def test_markdown_budget_falls_back_to_sections(renderer):
    big = "- item\n" * 1800  # ~12.6k chars, over the 12k markdown budget
    out = renderer.render_surface(surface(col("a"), T("a", big)))
    assert all(b["type"] == "section" for b in out.blocks)


def test_trailing_colour_card_becomes_attachment(renderer):
    comps = [col("head", "status"), T("head", "# Deploy"),
             {"id": "status", "component": "Card", "child": "sbody", **slack_ext(color="2eb67d")},
             {"id": "sbody", "component": "Column", "children": ["ok", "rb"]}, T("ok", "All checks passed"), *B("rb", "Roll back")]
    out = renderer.render_surface(surface(*comps))
    assert [b["type"] for b in out.blocks] == ["header"]
    assert out.attachments == [{"color": "#2eb67d", "blocks": [
        {"type": "section", "text": {"type": "mrkdwn", "text": "All checks passed"}},
        {"type": "actions", "elements": [out.attachments[0]["blocks"][1]["elements"][0]], "block_id": "a2ui:b:act:rb"}]}]
    assert out.attachments[0]["blocks"][1]["elements"][0]["action_id"] == "a2ui:btn:rb"


def test_colour_card_in_the_middle_stays_inline(renderer):
    comps = [col("c", "after"), {"id": "c", "component": "Card", "child": "x", **slack_ext(color="#ff0000")},
             T("x", "inside"), T("after", "after the card")]
    out = renderer.render_surface(surface(*comps))
    assert out.attachments == [] and [b["text"]["text"] for b in out.blocks if b["type"] == "section"] == [
        "inside", "after the card"]
    assert any("colour bar" in w for w in out.warnings)


def test_video_block_only_when_embeddable(renderer):
    base = {"id": "root", "component": "Video", "url": "https://videos.example.com/embed/42",
            "posterUrl": "https://videos.example.com/42.jpg", "@accessibility": {"label": "Release demo"}}
    out = renderer.render_surface(surface({**base, **slack_ext(embed=True)}))
    assert out.blocks[0] == {"type": "video", "video_url": "https://videos.example.com/embed/42",
                             "thumbnail_url": "https://videos.example.com/42.jpg", "alt_text": "Release demo",
                             "title": {"type": "plain_text", "text": "Release demo", "emoji": True},
                             "title_url": "https://videos.example.com/embed/42"}
    link = renderer.render_surface(surface(base)).blocks[0]
    assert link["type"] == "section" and link["accessory"]["type"] == "image"
    assert link["text"]["text"] == "🎬 <https://videos.example.com/embed/42|Release demo>"


def test_typed_text_inputs(renderer):
    email_check = [{"condition": {"@call": "email", "args": {"value": {"@path": "/e"}}}}]
    url_check = [{"condition": {"@call": "regex", "args": {"value": {"@path": "/u"}, "pattern": "^https?://"}}}]
    out = renderer.render_surface(surface(
        col("e", "u", "r", "x"),
        {"id": "e", "component": "TextField", "label": "Email", "value": {"@path": "/e"}, "@checks": email_check},
        {"id": "u", "component": "TextField", "label": "Site", "value": {"@path": "/u"}, "@checks": url_check},
        {"id": "r", "component": "TextField", "label": "Notes", "variant": "longText", "value": {"@path": "/r"},
         **slack_ext(inputType="rich_text")},
        {"id": "x", "component": "TextField", "label": "Plain", "value": {"@path": "/x"}, **slack_ext(inputType="email")},
        data={"e": "a@b.co", "r": "draft"}))
    types = [b["element"]["type"] for b in out.blocks]
    assert types == ["email_text_input", "url_text_input", "rich_text_input", "email_text_input"]
    assert out.blocks[0]["element"]["initial_value"] == "a@b.co"
    assert out.blocks[2]["element"]["initial_value"]["elements"][0]["elements"][0]["text"] == "draft"
    assert out.inputs["a2ui:b:r"]["kind"] == "rich_text"


def test_rich_text_state_is_folded_as_text(renderer):
    inputs = {"b": {"action_id": "a", "path": "/notes", "kind": "rich_text"}}
    value = {"type": "rich_text", "elements": [
        {"type": "rich_text_section", "elements": [{"type": "text", "text": "Ship "},
                                                   {"type": "text", "text": "today", "style": {"bold": True}},
                                                   {"type": "link", "url": "https://x.io", "text": "spec"}]},
        {"type": "rich_text_list", "style": "bullet", "elements": [
            {"type": "rich_text_section", "elements": [{"type": "text", "text": "one"}]},
            {"type": "rich_text_section", "elements": [{"type": "text", "text": "two"}]}]}]}
    model = renderer.apply_state_values({}, inputs, {"b": {"a": {"type": "rich_text_input", "rich_text_value": value}}})
    assert model == {"notes": "Ship **today**[spec](https://x.io)\n- one\n- two"}


def test_crowded_button_row_folds_borderless_into_overflow(renderer, core, tmp_path):
    comps = [{"id": "root", "component": "Row", "children": ["ok", "no", "later", "share", "mute"]},
             *B("ok", "Approve", "primary"), *B("no", "Reject"), *B("later", "Snooze", "borderless"),
             *B("share", "Share", "borderless"), *B("mute", "Mute", "borderless")]
    out = renderer.render_surface(surface(*comps))
    els = out.blocks[0]["elements"]
    assert [e["type"] for e in els] == ["button", "button", "overflow"]
    menu = els[2]
    assert menu["action_id"] == "a2ui:btn:ovf:later"
    assert [o["text"]["text"] for o in menu["options"]] == ["Snooze", "Share", "Mute"]
    assert all("_borderless" not in json.dumps(e) for e in els)
    # choosing an option is handled like pressing that button
    store = core.SurfaceStore(tmp_path / "s.json")
    sess = core.Session("slack", "C1", "1.0", "sk", "U1", "Ada")

    async def post(**kw):
        return {"ts": "6.6", "channel": "C1"}

    async def noop(**kw):
        return {}

    ops = core.SlackOps(post=post, update=noop, ephemeral=noop)
    plan = core.plan_messages(store, sess, core.parse_messages([{"version": "1.0", "createSurface": surface(*comps)}]))
    asyncio.run(core.commit(store, sess, plan.work, ops))
    injected = []
    body = {"user": {"id": "U1"}, "channel": {"id": "C1"}, "message": {"ts": "6.6"}, "state": {"values": {}}}
    out = asyncio.run(core.handle_click(body, {"action_id": "a2ui:btn:ovf:later", "type": "overflow",
                                               "selected_option": menu["options"][1]}, store=store, slack=ops,
                                        inject=lambda k, t: injected.append(t) or True, authorize=lambda a, u: None))
    assert out == "injected" and "action=share" in injected[0]


def test_short_rows_keep_borderless_buttons(renderer):
    comps = [{"id": "root", "component": "Row", "children": ["a", "b"]}, *B("a", "A"), *B("b", "B", "borderless")]
    els = renderer.render_surface(surface(*comps)).blocks[0]["elements"]
    assert [e["type"] for e in els] == ["button", "button"] and "_borderless" not in els[1]


def test_image_gallery(renderer):
    out = renderer.render_surface(surface(
        {"id": "root", "component": "Row", "children": ["a", "b", "c"]},
        {"id": "a", "component": "Image", "url": "https://x/1.png", "description": "Front"},
        {"id": "b", "component": "Image", "url": "https://x/2.png", "description": "Back"},
        {"id": "c", "component": "Image", "url": "https://x/3.png"}))
    assert [b["type"] for b in out.blocks] == ["image", "image", "image"]
    assert out.blocks[0]["title"]["text"] == "Front" and "title" not in out.blocks[2]
    avatars = renderer.render_surface(surface(
        {"id": "root", "component": "Row", "children": ["a", "b"]},
        {"id": "a", "component": "Image", "url": "https://x/1.png", "variant": "avatar"},
        {"id": "b", "component": "Image", "url": "https://x/2.png", "variant": "avatar"}))
    assert avatars.blocks[0]["type"] == "context"  # a row of avatars stays compact


def test_choice_picker_widget_by_option_count(renderer):
    def picker(n, **kw):
        return renderer.render_surface(surface({"id": "root", "component": "ChoicePicker", "label": "Pick",
                                                "options": [{"label": f"o{i}", "value": f"v{i}"} for i in range(n)],
                                                "value": {"@path": "/s"}, **kw})).blocks[0]["element"]["type"]
    assert picker(5) == "radio_buttons" and picker(6) == "static_select"
    assert picker(3, filterable=True) == "static_select"
    assert picker(4, variant="multipleSelection") == "checkboxes"
    assert picker(8, variant="multipleSelection") == "multi_static_select"


class Rejecting:
    """Rejects the first post with invalid_blocks, like Slack does for an unsupported block."""

    def __init__(self):
        self.calls = []

    async def post(self, **kw):
        self.calls.append(kw)
        if len(self.calls) == 1:
            err = Exception("invalid_blocks")
            err.response = {"ok": False, "error": "invalid_blocks"}
            raise err
        return {"ts": "7.1", "channel": kw["channel"]}

    async def update(self, **kw):
        self.calls.append(kw)
        return {}


def test_invalid_blocks_triggers_one_conservative_rerender(core, tmp_path):
    store, slack = core.SurfaceStore(tmp_path / "s.json"), Rejecting()
    sess = core.Session("slack", "C1", "1.0", "sk", "U1", "Ada")
    comps = [col("m", "c"), T("m", "- a\n- b"), {"id": "c", "component": "Card", "child": "x", **slack_ext(color="#000000")},
             T("x", "colour")]
    plan = core.plan_messages(store, sess, core.parse_messages([{"version": "1.0", "createSurface": surface(*comps)}]))
    results = asyncio.run(core.commit(store, sess, plan.work, core.SlackOps(post=slack.post, update=slack.update,
                                                                            ephemeral=slack.update)))
    first, second = slack.calls
    assert first["blocks"][0]["type"] == "markdown" and "attachments" in first
    assert second["blocks"][0]["type"] == "section" and "attachments" not in second
    assert results[0]["op"] == "posted" and any("conservative" in w for w in results[0]["warnings"])
    rec = store.find_by_message("C1", "7.1")[1]
    assert rec["safe"] is True
    # later edits stay conservative
    asyncio.run(core.refresh(store, core.surface_key("sk", "f"), rec, core.SlackOps(
        post=slack.post, update=slack.update, ephemeral=slack.update)))
    assert slack.calls[-1]["blocks"][0]["type"] == "section"


def test_other_slack_errors_are_not_retried(core, tmp_path):
    store = core.SurfaceStore(tmp_path / "s.json")
    sess = core.Session("slack", "C1", "1.0", "sk", "U1", "Ada")
    calls = []

    async def post(**kw):
        calls.append(kw)
        err = Exception("channel_not_found")
        err.response = {"ok": False, "error": "channel_not_found"}
        raise err

    plan = core.plan_messages(store, sess, core.parse_messages([{"version": "1.0", "createSurface": surface(
        col("t"), T("t", "x"))}]))
    import pytest
    with pytest.raises(Exception, match="channel_not_found"):
        asyncio.run(core.commit(store, sess, plan.work, core.SlackOps(post=post, update=post, ephemeral=post)))
    assert len(calls) == 1
