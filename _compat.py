"""Compatibility shims for Hermes internals that have no public plugin API yet.

Everything in this module touches something Hermes does not document for plugins. It is kept
here, in one place, so that:

* the rest of the plugin only uses documented surfaces (``ctx.register_*``, ``ctx.inject_message``,
  the native ``slack_bolt.AsyncApp`` handed to a ``register_platform_handler`` factory, and
  ``gateway.session_context.get_session_env``);
* each shim degrades to a safe, documented-only behaviour when the internal is missing or changes;
* the README "Limitations" section can list exactly what needs an upstream public seam.

Shims:

``workspace_client(adapter, app, channel, team_id)``
    The Slack adapter keeps one ``WebClient`` per workspace in multi-workspace installs and
    exposes it only through the private ``SlackAdapter._get_client``. Without it, the plugin uses
    the documented ``app.client`` (the primary workspace), which is correct for single-workspace
    installs. Needed upstream: a public "client for this chat" accessor, or a send path that
    accepts raw Block Kit ``blocks`` and returns the message ``ts``.

``may_answer(authority, user_id, adapter)``
    Who may press a card's buttons. Hermes decides this for its own approval / clarify cards with
    ``gateway.approval_actor.may_answer`` (requester, configured approvers, chat admins), which is
    not in the public plugin API (only the ``*_refusal`` helpers bound to Hermes' own pending
    prompts are). Without it, only the user whose turn created the card may answer. Needed
    upstream: a public "may this actor answer a prompt with this recorded authority" helper.
"""
from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


def workspace_client(adapter: Any, app: Any, channel: str, team_id: str = "") -> Any:
    """Slack ``WebClient`` for *channel*'s workspace; ``app.client`` when unknown."""
    getter = getattr(adapter, "_get_client", None)  # private: see module docstring
    if callable(getter):
        try:
            client = getter(channel, team_id=team_id or None)
            if client is not None:
                return client
        except Exception:  # pragma: no cover - defensive, internal API may change
            logger.debug("a2ui-slack: adapter workspace client lookup failed", exc_info=True)
    return app.client


def may_answer(authority: dict, user_id: str, adapter: Any = None) -> bool:
    """Whether *user_id* may answer a card whose creator is recorded in *authority*."""
    try:
        from gateway.approval_actor import may_answer as _may_answer  # private: see module docstring
    except Exception:
        _may_answer = None
    if _may_answer is not None:
        try:
            extra = getattr(getattr(adapter, "config", None), "extra", None)
            return bool(_may_answer(authority, user_id, extra=extra))
        except Exception:  # pragma: no cover - defensive, internal API may change
            logger.debug("a2ui-slack: approval_actor.may_answer failed; using requester-only", exc_info=True)
    return bool(user_id) and user_id == authority.get("requester_id")
