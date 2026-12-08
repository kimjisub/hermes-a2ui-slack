"""a2ui-slack — Hermes Agent adapter for a2ui-blockkit: A2UI v1.0 cards in the current Slack thread.

The rendering, surface state, click / modal / RPC handling live in the framework-agnostic
`a2ui-blockkit <https://github.com/kimjisub/a2ui-blockkit>`_ library. This module only wires it to
Hermes:

* the ``a2ui_render`` / ``a2ui_capabilities`` tools (session from ``gateway.session_context``);
* Slack I/O through the native ``slack_bolt`` app Hermes hands to a ``register_platform_handler``
  factory (per-workspace client via ``_compat.workspace_client``);
* clicks via ``ctx.register_slack_action_handler`` and the modal ``view_submission`` listener;
* agent events via ``ctx.inject_message(session_key=...)`` — off by default in Hermes; needs
  ``plugins.entries.a2ui-slack.allow_gateway_injection: true``;
* who may press: ``_compat.may_answer`` (requester, plus chat admins when Hermes exposes its
  approval policy);
* agent guidance: a cache-safe system prompt section (``ctx.register_system_prompt_section``) for
  Slack sessions telling the model when a card beats text and how to reach the tool when Hermes'
  tool search defers it (setting ``plugins.entries.a2ui-slack.settings.agent_guidance``, default on).

Surface records: ``<HERMES_HOME>/cache/a2ui-slack/surfaces.json``.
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

from . import _compat

logger = logging.getLogger(__name__)

try:  # the library is a declared dependency; degrade to an explanatory error if it is missing
    import a2ui_blockkit as _lib
    from a2ui_blockkit import tools as _tools
    from a2ui_blockkit.slack import SlackSdkClient
except ImportError:  # pragma: no cover - exercised by test_missing_library
    _lib = None
    _tools = None
    SlackSdkClient = None  # type: ignore[assignment]

TOOL_NAME = "a2ui_render"
CAPS_TOOL_NAME = "a2ui_capabilities"
TOOLSET = "a2ui"
INSTALL_HINT = ("a2ui-blockkit is not installed in Hermes' Python environment. Install it with "
                "`uv pip install --python <hermes venv python> \"a2ui-blockkit @ git+https://github.com/kimjisub/"
                "a2ui-blockkit\"` (see the a2ui-slack README) and reload the plugin.")
UNDELIVERED_HINT = "(check plugins.entries.a2ui-slack.allow_gateway_injection and the gateway log)"

# Wiring survives a plugin hot reload: the Slack factory is keyed by qualname and is not re-run
# on re-wire, so module globals of a reloaded copy would never see the app again.
_RT_NAME = "_hermes_a2ui_slack_runtime"
_rt: Any = sys.modules.get(_RT_NAME)
if _rt is None:
    _rt = types.ModuleType(_RT_NAME)
    _rt.app = _rt.adapter = _rt.loop = _rt.ctx = None
    sys.modules[_RT_NAME] = _rt

_HERMES_NOTE = "\nHermes: cards go to THIS session's Slack thread only; a press arrives as your next user turn."
GUIDANCE_SECTION_ID = "a2ui-slack.cards"
GUIDANCE_SETTING = "agent_guidance"
GUIDANCE_MAX_CHARS = 4000   # Hermes caps one plugin system prompt section at 4,000 chars
# Hermes' tool search defers every plugin tool when it is active (tools/deferral.py
# is_deferrable_tool_name: a plugin toolset is never "direct"), and there is no per-plugin opt-out.
# The section therefore names the tools and the bridge call that reaches them.
_DEFERRED_NOTE = ("\nIf `a2ui_render` is not in your tool list, Hermes' tool search has deferred it: call it with "
                  "`tool_call` (name `a2ui_render`, arguments `{\"messages\": [...]}`), or find it with "
                  "`tool_search` (\"slack card\"). Same for `a2ui_capabilities`.")

if _tools is not None:
    TOOL_SCHEMA = dict(_tools.RENDER_SCHEMA, description=_tools.RENDER_SCHEMA["description"] + _HERMES_NOTE)
    CAPS_TOOL_SCHEMA = dict(_tools.CAPABILITIES_SCHEMA)
else:  # minimal schemas so the tools still register and explain the missing dependency
    TOOL_SCHEMA = {"name": TOOL_NAME, "description": "Show an interactive A2UI card in this Slack thread. "
                   "(Unavailable: " + INSTALL_HINT + ")",
                   "parameters": {"type": "object", "properties": {"messages": {"type": "array", "items": {"type": "object"}}},
                                  "required": ["messages"]}}
    CAPS_TOOL_SCHEMA = {"name": CAPS_TOOL_NAME, "description": "Describe the A2UI renderer (unavailable: "
                        "a2ui-blockkit missing).", "parameters": {"type": "object", "properties": {}}}


def _state_path() -> Path:
    try:
        from hermes_constants import get_hermes_home
        home = Path(get_hermes_home())
    except Exception:
        home = Path.home() / ".hermes"
    return home / "cache" / "a2ui-slack" / "surfaces.json"


# --- the library, wired to Hermes ------------------------------------------------------

def _client(team_id: str = "", channel: str = "") -> Any:
    return SlackSdkClient(_compat.workspace_client(_rt.adapter, _rt.app, channel, team_id))


def _authorize(authority: dict, user_id: str) -> Optional[str]:
    if _compat.may_answer(authority, user_id, _rt.adapter):
        return None
    who = authority.get("requester_id")
    return f"Only <@{who}> can answer this card." if who else "Only an admin can answer this card."


class HermesSink:
    """Renderer -> agent events become the session's next user turn (``ctx.inject_message``)."""

    undelivered_hint = UNDELIVERED_HINT

    def deliver(self, event: Any) -> bool:
        return _inject(event.session_key, event.text)


def _inject(session_key: str, text: str) -> bool:
    ctx = _rt.ctx
    if ctx is None or not session_key:
        return False
    try:
        return bool(ctx.inject_message(text, session_key=session_key))
    except Exception:
        logger.warning("a2ui-slack: inject_message failed", exc_info=True)
        return False


MANAGER: Any = (_lib.SurfaceManager(_client, store=_lib.JsonFileStore(_state_path()), sink=HermesSink(),
                                    authorizer=_authorize, throttle_interval=1.0)
                if _lib is not None else None)


# --- tools -------------------------------------------------------------------------------

def _session() -> Any:
    from gateway.session_context import get_session_env as env
    return _lib.Session(
        platform=env("HERMES_SESSION_PLATFORM", ""), chat_id=env("HERMES_SESSION_CHAT_ID", ""),
        thread_id=env("HERMES_SESSION_THREAD_ID", ""), session_key=env("HERMES_SESSION_KEY", ""),
        actor_id=env("HERMES_SESSION_ACTOR_ID", ""), actor_name=env("HERMES_SESSION_ACTOR_NAME", ""),
        chat_type=env("HERMES_SESSION_CHAT_TYPE", ""), team_id=env("HERMES_SESSION_SCOPE_ID", ""))


def _err(message: str, **extra: Any) -> str:
    return json.dumps({"ok": False, "error": message, **extra}, ensure_ascii=False)


def handle_tool(args: dict, **_kw: Any) -> str:
    if MANAGER is None:
        return _err(INSTALL_HINT)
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
    out = MANAGER.render_threadsafe(loop, session, args.get("messages"), progressive=bool(args.get("progressive")))
    return json.dumps(out, ensure_ascii=False)


def guidance_section(session_info: Any = None) -> str:
    """System prompt section for a new session: the library's compact authoring guide plus the
    tool-search note, for Slack sessions only (other platforms get nothing, which Hermes skips)."""
    if _tools is None:
        return ""
    platform = ""
    try:
        platform = str((session_info or {}).get("platform") or "")
    except Exception:
        platform = ""
    if platform and platform != "slack":
        return ""
    text = _tools.agent_guidance(compact=True).strip() + _DEFERRED_NOTE
    return text[:GUIDANCE_MAX_CHARS]


def handle_capabilities(_args: dict, **_kw: Any) -> str:
    """``a2ui_capabilities``: what this renderer supports (A2UI ``a2uiRendererCapabilities``)."""
    if MANAGER is None:
        return _err(INSTALL_HINT)
    return json.dumps(MANAGER.capabilities(), ensure_ascii=False)


# --- clicks ------------------------------------------------------------------------------

async def _handle_action(ack: Any, body: dict, action: dict) -> None:
    await ack()
    if MANAGER is None:
        return
    # ctx.inject_message only schedules the turn (it returns once the gateway accepted it), so
    # calling it from the loop thread does not block the loop on the turn.
    outcome = await MANAGER.handle_action(body, action)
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
    if MANAGER is None:
        await ack()
        return
    payload, follow = await MANAGER.handle_view_submission(body)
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


async def _handle_options(ack: Any, body: dict) -> None:
    data = await MANAGER.handle_options(body) if MANAGER is not None else {"options": []}
    await ack(**data)


async def _on_options(ack: Any, body: dict) -> None:
    """``block_suggestion`` trampoline (external selects; reload-safe like :func:`_on_action`)."""
    mod = sys.modules.get(__name__)
    handler = getattr(mod, "_handle_options", None) if mod is not None else None
    if handler is None:
        await ack(options=[])
        return
    await handler(ack, body)


def _wire(app: Any, adapter: Any) -> None:
    _rt.app, _rt.adapter = app, adapter
    try:
        # The documented native slack_bolt AsyncApp: register the modal submit listener.
        app.view("a2ui:modal")(_on_view)
    except Exception:
        logger.warning("a2ui-slack: could not register the modal submit handler", exc_info=True)
    try:
        if hasattr(app, "options"):  # external select typeahead (block_suggestion)
            app.options(re.compile("^" + re.escape("a2ui:")))(_on_options)
    except Exception:
        logger.warning("a2ui-slack: could not register the select options handler", exc_info=True)
    try:
        _rt.loop = asyncio.get_running_loop()
    except RuntimeError:
        _rt.loop = asyncio.get_event_loop()
    logger.info("a2ui-slack: wired to Slack app")


def register(ctx: Any) -> None:
    _rt.ctx = ctx
    if _lib is None:
        logger.error("a2ui-slack: %s", INSTALL_HINT)
    ctx.register_tool(name=TOOL_NAME, toolset=TOOLSET, schema=TOOL_SCHEMA, handler=handle_tool,
                      check_fn=lambda: _rt.app is not None, description="Render an A2UI card in this Slack thread",
                      emoji="🧩")
    ctx.register_tool(name=CAPS_TOOL_NAME, toolset=TOOLSET, schema=CAPS_TOOL_SCHEMA, handler=handle_capabilities,
                      check_fn=lambda: _rt.app is not None,
                      description="Describe the A2UI catalogs and Slack limits of this renderer", emoji="🧩")
    ctx.register_slack_action_handler(re.compile("^" + re.escape("a2ui:")), _on_action)
    # Auth provider blocks send fixed action ids (blocks/auth-provider-block).
    ctx.register_slack_action_handler(re.compile("^auth_provider_(connect|disconnect)$"), _on_action)
    ctx.register_platform_handler("slack", _wire)
    _register_guidance(ctx)


def _register_guidance(ctx: Any) -> None:
    """Agent guidance as a system prompt section, behind the ``agent_guidance`` setting (default
    on). Older Hermes without ``register_system_prompt_section`` just skips it."""
    try:
        enabled = ctx.get_config(GUIDANCE_SETTING, default=True) if hasattr(ctx, "get_config") else True
    except Exception:
        enabled = True
    if enabled is False or str(enabled).lower() in ("false", "0", "off", "no"):
        logger.info("a2ui-slack: agent guidance disabled by settings.%s", GUIDANCE_SETTING)
        return
    register = getattr(ctx, "register_system_prompt_section", None)
    if register is None or _tools is None:
        return
    try:
        register(GUIDANCE_SECTION_ID, guidance_section, position="after_memory", max_chars=GUIDANCE_MAX_CHARS)
    except Exception:
        logger.warning("a2ui-slack: could not register the agent guidance section", exc_info=True)
