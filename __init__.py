"""a2ui-slack — render A2UI v1.0 surfaces as Slack Block Kit cards in the current thread.

The model calls ``a2ui_render(messages=[...])`` with A2UI agent->renderer envelopes
(createSurface / updateComponents / updateDataModel / deleteSurface, plus the function RPC
envelopes callRendererFunction / agentFunctionResponse). The plugin renders the surface
(``renderer.py``, pure), posts it into THIS session's Slack thread — never another chat — and
keeps ``{surface -> channel, thread, message ts, components, dataModel, UI state}`` in
``<HERMES_HOME>/cache/a2ui-slack/surfaces.json`` so later updates edit the same message.

A click on a card button (action ids under ``a2ui:``) is acked, checked against the user whose
turn created the card (see ``_compat.may_answer``: the requester, plus chat admins when Hermes
exposes its approval policy), folded
with the card's current input state into the data model, and handed back to the same session as
the next user turn through ``ctx.inject_message(session_key=...)``:

    [A2UI action] surface=<id> action=<name> context=<json>

That host API is off by default; it needs ``plugins.entries.a2ui-slack.allow_gateway_injection:
true`` in config.yaml. Without it a click shows the clicker an ephemeral error and the card stays
answerable.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import sys
import types
from pathlib import Path
from typing import Any, Optional

from . import _compat, catalog, core
from .renderer import ACTION_PREFIX, MODAL_CALLBACK

logger = logging.getLogger(__name__)

TOOL_NAME = "a2ui_render"
CAPS_TOOL_NAME = "a2ui_capabilities"
TOOLSET = "a2ui"
SLACK_TIMEOUT_S = 30

# Wiring survives a plugin hot reload: the Slack factory is keyed by qualname and is not re-run
# on re-wire, so module globals of a reloaded copy would never see the app again.
_RT_NAME = "_hermes_a2ui_slack_runtime"
_rt: Any = sys.modules.get(_RT_NAME)
if _rt is None:
    _rt = types.ModuleType(_RT_NAME)
    _rt.app = _rt.adapter = _rt.loop = _rt.ctx = None
    sys.modules[_RT_NAME] = _rt

TOOL_DESCRIPTION = """Show an interactive card (A2UI v1.0) in the CURRENT Slack thread, update it, and exchange function calls with it.
`messages`: A2UI envelopes, each {"version":"1.0", <one of>}:
- createSurface {surfaceId, catalogId, components[], dataModel{}, sendDataModel?}: posts a card. An existing surfaceId is an INTEGRITY_ERROR; deleteSurface + createSurface in one call rebuilds it in place.
- updateComponents {surfaceId, components[]} (merge by id) / updateDataModel {surfaceId, path (default "/"), value (null deletes)}: edit the same message.
- deleteSurface {surfaceId}: strikes the card through.
- callRendererFunction {functionCallId, callFunction{@call, catalogId, args}}: Slack catalog notify / copyText / getDataModel; the answer is a rendererFunctionResponse in the result.
- agentFunctionResponse {functionCallId, value | error{code,message}}: answer a callAgentFunction.
Components: FLAT list, each {id, component}; one id is "root"; children are ids. Values: literals, {"@path":"/x"} (relative in list templates), {"@call":fn,"args":{}}: formatString ("Hi ${/name}"), formatNumber, formatCurrency, formatDate (TR35), pluralize, and/or/not.
Basic catalog: Text (markdown; "# x" header; caption), Column, Row, List (template {componentId,path}), Card, Divider, Image, Icon, Video, AudioPlayer, Button {child, variant primary|default|borderless, action {event{name,context}} | {functionCall}}, TextField (shortText|longText|number|obscured), CheckBox, ChoicePicker, Slider, DateTimeInput, Tabs (real tab bar, local switching), Modal {trigger, content} (a Slack modal; its primary button is Submit). Slack catalog (a2ui_capabilities): Table {columns, rows}.
@checks on inputs/buttons (required, regex, length, numeric, email...) block the press with inline errors. @accessibility maps to Slack labels and alt text. Optional @metadata.extensions.slack: color (Card colour bar), embed (Video block), inputType email|url|rich_text.
A function no catalog implements (e.g. {"@call":"verifyProvider"}) is yours: bindings and checks using it, or a Button functionCall, produce callAgentFunction (in this result, or injected later as "[A2UI callAgentFunction] {...}"); answer with agentFunctionResponse.
A press arrives as a user message "[A2UI action] surface=<id> action=<name> context=<json>" (plus dataModel if sendDataModel); bind inputs into event.context to receive them. The card then freezes until you update or delete it. Inputs that other components read re-render locally on change.
Errors come back as A2UI error messages (VALIDATION_FAILED with a JSON pointer, INTEGRITY_ERROR, CATALOG_NOT_FOUND, EXPRESSION_ERROR); invalid envelopes are skipped, the rest apply.
Slack limits: 50 blocks, 75-char button labels, one table per message. Only the current Slack conversation."""

TOOL_SCHEMA = {
    "name": TOOL_NAME,
    "description": TOOL_DESCRIPTION,
    "parameters": {
        "type": "object",
        "properties": {
            "messages": {
                "type": "array",
                "description": "A2UI v1.0 agent->renderer envelopes, applied in order.",
                "items": {"type": "object"},
            },
            "progressive": {
                "type": "boolean",
                "description": "Render after each envelope (throttled to one card edit per second) so the card "
                               "builds up visibly, like a streamed A2UI surface. Default false: all envelopes "
                               "are coalesced into one post/edit.",
            },
        },
        "required": ["messages"],
    },
}


CAPS_TOOL_SCHEMA = {
    "name": CAPS_TOOL_NAME,
    "description": ("Return this Slack renderer's A2UI v1.0 capabilities: supported catalog ids, the Slack catalog "
                    "definition (Table component; notify / copyText / getDataModel functions) and Slack limits. "
                    "Call once before building complex cards."),
    "parameters": {"type": "object", "properties": {}},
}

CAPABILITY_NOTES = {
    "components": "basic catalog: all 18 components; Slack catalog: Table",
    "functions": "basic catalog: all 14 (rendererOnly); Slack catalog: notify, copyText (rendererOrAgent), "
                 "getDataModel (agentOnly); any other function is an agent function (callAgentFunction)",
    "extensions": "@metadata.extensions.slack: color (Card), embed (Video), inputType email|url|rich_text (TextField)",
    "limits": "50 blocks per card (100 in modals), 75-char button labels, 3000-char text sections, "
              "12,000 markdown chars, 100 select options, one table per message (100 rows x 20 columns)",
    "inputs": "input values reach the agent with a button press (in the action context or sendDataModel); "
              "inputs that other components read re-render the card locally on change",
}


def _state_path() -> Path:
    try:
        from hermes_constants import get_hermes_home
        home = Path(get_hermes_home())
    except Exception:
        home = Path.home() / ".hermes"
    return home / "cache" / "a2ui-slack" / "surfaces.json"


STORE = core.SurfaceStore(_state_path())
# One chat.update per second per card (Slack's message-update rate); live re-renders coalesce.
THROTTLE = core.Throttle(interval=1.0)


# --- Slack I/O ------------------------------------------------------------------------

def _client(channel: str, team_id: str = "") -> Any:
    return _compat.workspace_client(_rt.adapter, _rt.app, channel, team_id)


def _slack_ops(team_id: str = "") -> core.SlackOps:
    async def post(*, channel, thread_ts, text, blocks, attachments=None):
        resp = await _client(channel, team_id).chat_postMessage(
            channel=channel, thread_ts=thread_ts, text=text, blocks=blocks, unfurl_links=False, unfurl_media=False,
            **({"attachments": attachments} if attachments else {}))
        return {"ts": resp["ts"], "channel": resp.get("channel") or channel}

    async def update(*, channel, ts, text, blocks, attachments=None):
        # Always send attachments: an edit without them would keep a colour Card's old attachment.
        await _client(channel, team_id).chat_update(channel=channel, ts=ts, text=text, blocks=blocks,
                                                    attachments=attachments or [])
        return {}

    async def ephemeral(*, channel, user, text, thread_ts=None):
        try:
            await _client(channel, team_id).chat_postEphemeral(channel=channel, user=user, text=text, thread_ts=thread_ts)
        except Exception:
            logger.warning("a2ui-slack: ephemeral notice failed", exc_info=True)
        return {}

    async def open_view(*, trigger_id, view):
        return await _client("", team_id).views_open(trigger_id=trigger_id, view=view)

    async def update_view(*, view_id, view):
        return await _client("", team_id).views_update(view_id=view_id, view=view)

    return core.SlackOps(post=post, update=update, ephemeral=ephemeral, open_view=open_view, update_view=update_view)


def _slack_error(exc: Exception) -> str:
    resp = getattr(exc, "response", None)
    try:
        data = resp.data if hasattr(resp, "data") else dict(resp or {})
        detail = data.get("error") or str(exc)
        extra = (data.get("response_metadata") or {}).get("messages")
        return f"{detail}: {'; '.join(extra)}" if extra else str(detail)
    except Exception:
        return str(exc)


# --- session --------------------------------------------------------------------------

def _session() -> core.Session:
    from gateway.session_context import get_session_env as env
    return core.Session(
        platform=env("HERMES_SESSION_PLATFORM", ""), chat_id=env("HERMES_SESSION_CHAT_ID", ""),
        thread_id=env("HERMES_SESSION_THREAD_ID", ""), session_key=env("HERMES_SESSION_KEY", ""),
        actor_id=env("HERMES_SESSION_ACTOR_ID", ""), actor_name=env("HERMES_SESSION_ACTOR_NAME", ""),
        chat_type=env("HERMES_SESSION_CHAT_TYPE", ""), team_id=env("HERMES_SESSION_SCOPE_ID", ""))


def _err(message: str, **extra: Any) -> str:
    return json.dumps({"ok": False, "error": message, **extra}, ensure_ascii=False)


def handle_tool(args: dict, **_kw: Any) -> str:
    try:
        session = _session()
    except Exception as exc:
        return _err(f"no session context: {exc}")
    if session.platform != "slack" or not session.chat_id or not session.session_key:
        return _err("a2ui_render only works inside a Slack conversation (this session is "
                    f"{session.platform or 'not a chat'}). Answer in text instead.")
    loop, app = _rt.loop, _rt.app
    if app is None or loop is None or loop.is_closed():
        return _err("Slack is not connected in this process")
    try:
        if asyncio.get_running_loop() is loop:
            return _err("a2ui_render was called on the gateway event loop; cannot block it")
    except RuntimeError:
        pass
    try:
        messages = core.parse_messages(args.get("messages"))
        progressive = bool(args.get("progressive"))
        plan = core.plan_messages(STORE, session, messages, frames=progressive)
    except (ValueError, TypeError) as exc:
        return _err(f"invalid A2UI payload: {exc}")
    frames = plan.frames if progressive and plan.frames else [plan.work]

    async def run() -> tuple[list[dict], list[dict]]:
        results: list[dict] = []
        ops = _slack_ops(session.team_id)
        for i, frame in enumerate(frames):
            results = await core.commit(STORE, session, frame, ops, throttle=THROTTLE, continuing=i > 0)
        return results, await core.run_renderer_calls(plan, session, ops)

    future = asyncio.run_coroutine_threadsafe(run(), loop)
    try:
        results, responses = future.result(timeout=SLACK_TIMEOUT_S + len(frames) * THROTTLE.interval)
    except Exception as exc:
        future.cancel()
        return _err(f"Slack rejected the card: {_slack_error(exc)}",
                    hint="fix the components (Block Kit limits) and call again; nothing else changed")
    return json.dumps(tool_result(plan, results, responses), ensure_ascii=False)


def tool_result(plan: "core.Plan", results: list[dict], responses: Optional[list[dict]] = None) -> dict:
    """The tool's JSON reply: applied surfaces, renderer -> agent ``error`` messages, and the other
    renderer -> agent messages (``rendererFunctionResponse``, ``callAgentFunction``)."""
    errors = list(plan.errors)
    to_agent: list[dict] = []
    for msg in list(plan.responses) + list(responses or []):
        (errors if "error" in msg else to_agent).append(msg)
    for item in results:
        errors += item.pop("errors", [])
        to_agent += item.pop("agentCalls", [])
    out: dict[str, Any] = {"ok": not errors, "surfaces": results}
    if to_agent:
        out["rendererToAgent"] = to_agent
        if any("callAgentFunction" in m for m in to_agent):
            out["hint_rpc"] = ("The card needs agent functions: answer each callAgentFunction with an "
                               "agentFunctionResponse envelope in a2ui_render (value or error).")
    if errors:
        out["errors"] = errors
        out["hint"] = "Envelopes with errors were skipped or rendered best-effort; fix them and send again."
    if plan.notes:
        out["notes"] = plan.notes
    return out


def handle_capabilities(_args: dict, **_kw: Any) -> str:
    """``a2ui_capabilities``: what this renderer supports (A2UI ``a2uiRendererCapabilities``)."""
    return json.dumps({"a2uiRendererCapabilities": catalog.renderer_capabilities(),
                       "surface": "slack-block-kit",
                       "notes": CAPABILITY_NOTES}, ensure_ascii=False)


# --- clicks ---------------------------------------------------------------------------

def _authorize(authority: dict, user_id: str) -> Optional[str]:
    if _compat.may_answer(authority, user_id, _rt.adapter):
        return None
    who = authority.get("requester_id")
    return f"Only <@{who}> can answer this card." if who else "Only an admin can answer this card."


def _inject(session_key: str, text: str) -> bool:
    ctx = _rt.ctx
    if ctx is None or not session_key:
        return False
    try:
        return bool(ctx.inject_message(text, session_key=session_key))
    except Exception:
        logger.warning("a2ui-slack: inject_message failed", exc_info=True)
        return False


async def _handle_action(ack: Any, body: dict, action: dict) -> None:
    await ack()
    team_id = (body.get("team") or {}).get("id") or ""
    # ctx.inject_message only schedules the turn (it returns once the gateway accepted it), so
    # calling it from the loop thread inside handle_click does not block the loop on the turn.
    outcome = await core.handle_click(body, action, store=STORE, slack=_slack_ops(team_id),
                                      inject=_inject, authorize=_authorize, throttle=THROTTLE)
    logger.info("a2ui-slack: click %s -> %s", action.get("action_id"), outcome)


async def _on_action(ack: Any, body: dict, action: dict) -> None:
    """Trampoline: the live Slack app keeps this function object across plugin reloads, so
    dispatch to the newest loaded copy of the module (edits apply without a restart)."""
    mod = sys.modules.get(__name__)
    handler = getattr(mod, "_handle_action", None) if mod is not None else None
    if handler is None:
        await ack()
        return
    await handler(ack, body, action)


async def _handle_view(ack: Any, body: dict) -> None:
    team_id = (body.get("team") or {}).get("id") or ""
    payload, follow = await core.handle_view_submission(body, store=STORE, slack=_slack_ops(team_id),
                                                        inject=_inject, authorize=_authorize)
    await (ack(**payload) if payload else ack())
    if follow is not None:
        logger.info("a2ui-slack: modal submit -> %s", await follow())


async def _on_view(ack: Any, body: dict) -> None:
    """``view_submission`` trampoline for A2UI modals (callback_id ``a2ui:modal``), reload-safe like
    :func:`_on_action`."""
    mod = sys.modules.get(__name__)
    handler = getattr(mod, "_handle_view", None) if mod is not None else None
    if handler is None:
        await ack()
        return
    await handler(ack, body)


def _wire(app: Any, adapter: Any) -> None:
    _rt.app, _rt.adapter = app, adapter
    try:
        # The documented native slack_bolt AsyncApp: register the modal submit listener.
        app.view(MODAL_CALLBACK)(_on_view)
    except Exception:
        logger.warning("a2ui-slack: could not register the modal submit handler", exc_info=True)
    try:
        _rt.loop = asyncio.get_running_loop()
    except RuntimeError:
        _rt.loop = asyncio.get_event_loop()
    logger.info("a2ui-slack: wired to Slack app")


def register(ctx: Any) -> None:
    _rt.ctx = ctx
    ctx.register_tool(name=TOOL_NAME, toolset=TOOLSET, schema=TOOL_SCHEMA, handler=handle_tool,
                      check_fn=lambda: _rt.app is not None, description="Render an A2UI card in this Slack thread",
                      emoji="🧩")
    ctx.register_tool(name=CAPS_TOOL_NAME, toolset=TOOLSET, schema=CAPS_TOOL_SCHEMA, handler=handle_capabilities,
                      check_fn=lambda: _rt.app is not None,
                      description="Describe the A2UI catalogs and Slack limits of this renderer", emoji="🧩")
    ctx.register_slack_action_handler(re.compile("^" + re.escape(ACTION_PREFIX)), _on_action)
    ctx.register_platform_handler("slack", _wire)
