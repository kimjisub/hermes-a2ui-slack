"""Surface state + the two flows (tool call, button click), with Slack and the gateway injected.

Nothing here imports Hermes or Slack: ``__init__.py`` hands in a ``post``/``update``/``ephemeral``
coroutine set, an ``inject`` callable and an ``authorize`` callable, so the flows are unit-tested
with fakes.
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

from .renderer import BUTTON_ACTION, apply_state_values, clip, esc, plain, render_surface, resolve_action

MAX_COMPONENTS = 300
MAX_PAYLOAD_CHARS = 100_000
MAX_INJECT_CHARS = 8000
STATE_TTL_SECONDS = 14 * 24 * 3600
KINDS = ("createSurface", "updateComponents", "updateDataModel", "deleteSurface")


@dataclass
class Session:
    platform: str
    chat_id: str
    thread_id: str
    session_key: str
    actor_id: str
    actor_name: str
    chat_type: str = ""
    team_id: str = ""


def surface_key(session_key: str, surface_id: str) -> str:
    """Surface ids are only unique per conversation (agents reuse ``main``), so the store key
    pins the session: one thread can never update another thread's card."""
    return f"{hashlib.sha1(session_key.encode('utf-8')).hexdigest()[:12]}:{surface_id}"


class SurfaceStore:
    """``{key: record}`` in one JSON file, written atomically; records older than 14 days drop."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.RLock()

    def _load(self) -> dict[str, Any]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            return raw.get("surfaces", {}) if isinstance(raw, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, surfaces: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        now = time.time()
        surfaces = {k: v for k, v in surfaces.items() if now - float(v.get("updated_at") or now) < STATE_TTL_SECONDS}
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=self.path.parent, delete=False) as fh:
            json.dump({"surfaces": surfaces}, fh, ensure_ascii=False)
            tmp = fh.name
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    def get(self, key: str) -> Optional[dict]:
        with self._lock:
            return self._load().get(key)

    def put(self, key: str, record: dict) -> None:
        with self._lock:
            surfaces = self._load()
            record["updated_at"] = time.time()
            surfaces[key] = record
            self._save(surfaces)

    def delete(self, key: str) -> None:
        with self._lock:
            surfaces = self._load()
            if surfaces.pop(key, None) is not None:
                self._save(surfaces)

    def find_by_message(self, channel: str, ts: str) -> Optional[tuple[str, dict]]:
        with self._lock:
            for key, rec in self._load().items():
                if rec.get("ts") == ts and rec.get("channel") == channel:
                    return key, rec
        return None


# --- tool: A2UI messages -> card operations -----------------------------------------

def parse_messages(raw: Any) -> list[dict]:
    if isinstance(raw, str):
        raw = raw.strip()
        if len(raw) > MAX_PAYLOAD_CHARS:
            raise ValueError(f"payload too large ({len(raw)} chars > {MAX_PAYLOAD_CHARS})")
        try:
            raw = json.loads(raw)
        except ValueError:  # JSONL
            raw = [json.loads(line) for line in raw.splitlines() if line.strip()]
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list) or not raw:
        raise ValueError("messages must be a non-empty list of A2UI v1.0 envelopes")
    if len(json.dumps(raw, ensure_ascii=False)) > MAX_PAYLOAD_CHARS:
        raise ValueError(f"payload too large (> {MAX_PAYLOAD_CHARS} chars)")
    out = []
    for i, msg in enumerate(raw):
        if not isinstance(msg, dict):
            raise ValueError(f"messages[{i}] is not an object")
        kinds = [k for k in KINDS if k in msg]
        if len(kinds) != 1:
            raise ValueError(f"messages[{i}] needs exactly one of {', '.join(KINDS)}")
        body = msg[kinds[0]]
        if not isinstance(body, dict) or not str(body.get("surfaceId") or "").strip():
            raise ValueError(f"messages[{i}].{kinds[0]}.surfaceId is required")
        out.append({"kind": kinds[0], "body": body, "version": str(msg.get("version") or "")})
    return out


def _merge_components(existing: list, incoming: Any) -> list:
    if not isinstance(incoming, list):
        raise ValueError("components must be a list")
    by_id = {str(c["id"]): c for c in existing if isinstance(c, dict) and "id" in c}
    for comp in incoming:
        if not isinstance(comp, dict) or comp.get("id") in (None, ""):
            raise ValueError("every component needs an id")
        by_id[str(comp["id"])] = comp
    if len(by_id) > MAX_COMPONENTS:
        raise ValueError(f"too many components ({len(by_id)} > {MAX_COMPONENTS})")
    return list(by_id.values())


def plan_messages(store: SurfaceStore, session: Session, messages: list[dict]) -> tuple[dict, list[str]]:
    """Apply envelopes to in-memory copies of this session's records. Returns
    ``({key: record | None}, notes)`` — ``None`` means delete — without touching Slack or the file."""
    from .renderer import set_path
    work: dict[str, Optional[dict]] = {}
    notes: list[str] = []
    for msg in messages:
        kind, body = msg["kind"], msg["body"]
        sid = str(body["surfaceId"]).strip()
        key = surface_key(session.session_key, sid)
        if msg["version"] and msg["version"] != "1.0":
            notes.append(f"{sid}: version {msg['version']!r} treated as 1.0")
        rec = work[key] if key in work else store.get(key)
        if kind == "createSurface":
            if body.get("theme") is not None:
                notes.append(f"{sid}: 'theme' is not part of v1.0 and was ignored")
            if rec is not None:
                notes.append(f"{sid}: surface already existed; replaced in place")
            rec = {
                "surfaceId": sid, "session_key": session.session_key, "channel": (rec or {}).get("channel") or session.chat_id,
                "thread_ts": (rec or {}).get("thread_ts") or session.thread_id, "ts": (rec or {}).get("ts"),
                "team_id": session.team_id, "catalogId": body.get("catalogId") or "",
                "sendDataModel": bool(body.get("sendDataModel")),
                "components": _merge_components([], body.get("components") or []),
                "dataModel": body.get("dataModel") if isinstance(body.get("dataModel"), dict) else {},
                "authority": {"requester_id": session.actor_id, "requester_name": session.actor_name or session.actor_id,
                              "chat_type": session.chat_type, "approvers": []},
                "frozen": False,
            }
        elif rec is None:
            raise ValueError(f"{sid}: {kind} before createSurface (or the surface belongs to another conversation)")
        elif kind == "updateComponents":
            rec = dict(rec, components=_merge_components(rec.get("components") or [], body.get("components")), frozen=False)
        elif kind == "updateDataModel":
            if "value" not in body:
                raise ValueError(f"{sid}: updateDataModel needs 'value'")
            model = json.loads(json.dumps(rec.get("dataModel") or {}))
            model = set_path(model, str(body.get("path") or "/"), body["value"])
            rec = dict(rec, dataModel=model if isinstance(model, dict) else {}, frozen=False)
        elif kind == "deleteSurface":
            rec = None
            if store.get(key) is None and key not in work:
                notes.append(f"{sid}: nothing to delete")
        work[key] = rec
    return work, notes


SlackCall = Callable[..., Awaitable[dict]]


@dataclass
class SlackOps:
    post: SlackCall        # (channel, thread_ts, text, blocks) -> {"ts", "channel"}
    update: SlackCall      # (channel, ts, text, blocks) -> {}
    ephemeral: SlackCall   # (channel, user, text, thread_ts) -> {}


async def commit(store: SurfaceStore, session: Session, work: dict, slack: SlackOps) -> list[dict]:
    """Render and post/update each touched surface, saving state after each Slack write."""
    results = []
    for key, rec in work.items():
        old = store.get(key)
        if rec is None:
            if old and old.get("ts"):
                title = plain(render_surface(old, interactive=False).text)
                await slack.update(channel=old["channel"], ts=old["ts"], text=f"Closed card: {clip(title, 200)}", blocks=[
                    {"type": "context", "elements": [{"type": "mrkdwn", "text": f"🗑️ ~{esc(clip(title, 2800))}~ (closed)"}]}])
            store.delete(key)
            results.append({"surfaceId": key.split(":", 1)[1], "op": "deleted"})
            continue
        rendered = render_surface(rec)
        rec["inputs"], rec["buttons"] = rendered.inputs, rendered.buttons
        if rec.get("ts"):
            await slack.update(channel=rec["channel"], ts=rec["ts"], text=rendered.text, blocks=rendered.blocks)
            op = "updated"
        else:
            resp = await slack.post(channel=rec["channel"], thread_ts=rec.get("thread_ts") or None,
                                    text=rendered.text, blocks=rendered.blocks)
            rec["ts"], rec["channel"] = resp.get("ts"), resp.get("channel") or rec["channel"]
            op = "posted"
        store.put(key, rec)
        results.append({"surfaceId": rec["surfaceId"], "op": op, "blocks": len(rendered.blocks),
                        "buttons": len(rendered.buttons), "inputs": len(rendered.inputs),
                        **({"warnings": rendered.warnings} if rendered.warnings else {})})
    return results


# --- click: Slack block_actions -> agent turn ----------------------------------------

def _origin(body: dict) -> tuple[str, str, str, str]:
    container = body.get("container") or {}
    channel = (body.get("channel") or {}).get("id") or container.get("channel_id") or ""
    message = body.get("message") or {}
    ts = message.get("ts") or container.get("message_ts") or ""
    thread_ts = message.get("thread_ts") or container.get("thread_ts") or ""
    return channel, ts, thread_ts, (body.get("user") or {}).get("id") or ""


def action_message(action: dict, user_id: str, data_model: Optional[dict]) -> str:
    ctx = json.dumps(action.get("context") or {}, ensure_ascii=False, separators=(",", ":"))
    lines = [f"[A2UI action] surface={action['surfaceId']} action={action['name']} context={ctx}",
             f"component={action['sourceComponentId']} by=<@{user_id}> at={action.get('timestamp', '')}"]
    if action.get("userMessage"):
        lines.append(f"userMessage={action['userMessage']}")
    if data_model is not None:
        lines.append("dataModel=" + json.dumps(data_model, ensure_ascii=False, separators=(",", ":")))
    return clip("\n".join(lines), MAX_INJECT_CHARS)


async def handle_click(body: dict, action: dict, *, store: SurfaceStore, slack: SlackOps,
                       inject: Callable[[str, str], bool],
                       authorize: Callable[[dict, str], Optional[str]]) -> str:
    """Everything after ``ack()``. Returns a short outcome code (tests and logs)."""
    channel, ts, thread_ts, user_id = _origin(body)
    action_id = str(action.get("action_id") or "")
    if not action_id.startswith(BUTTON_ACTION):
        return "ignored"  # input elements send nothing on their own; stray selects just ack
    found = store.find_by_message(channel, ts)
    if found is None:
        await slack.ephemeral(channel=channel, user=user_id, thread_ts=thread_ts or None,
                              text="This card is no longer connected to the agent.")
        return "unknown_card"
    key, rec = found
    refusal = authorize(rec.get("authority") or {}, user_id)
    if refusal:
        await slack.ephemeral(channel=channel, user=user_id, thread_ts=thread_ts or None, text=refusal)
        return "refused"
    if rec.get("frozen"):
        await slack.ephemeral(channel=channel, user=user_id, thread_ts=thread_ts or None,
                              text="An answer was already sent. Wait for the agent to update the card.")
        return "already_sent"
    try:
        value = json.loads(action.get("value") or "{}")
    except ValueError:
        value = {}
    component_id = str(value.get("c") or (rec.get("buttons") or {}).get(action_id, {}).get("component") or "")
    scope = str(value.get("p") or (rec.get("buttons") or {}).get(action_id, {}).get("scope") or "")
    apply_state_values(rec.setdefault("dataModel", {}), rec.get("inputs") or {}, (body.get("state") or {}).get("values") or {})
    a2ui_action = resolve_action(rec, component_id, scope)
    if a2ui_action is None:
        store.put(key, rec)  # keep typed input; a link button has no agent event
        return "no_event"
    a2ui_action["timestamp"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    text = action_message(a2ui_action, user_id, rec["dataModel"] if rec.get("sendDataModel") else None)
    rec["frozen"], rec["last_action"] = True, {**a2ui_action, "by": user_id}
    store.put(key, rec)  # frozen before injecting: a double click must not start two turns
    if not inject(rec.get("session_key") or "", text):
        rec["frozen"] = False
        store.put(key, rec)
        await slack.ephemeral(channel=channel, user=user_id, thread_ts=thread_ts or None,
                              text="Could not deliver this to the agent (check plugins.entries.a2ui-slack.allow_gateway_injection and the gateway log).")
        return "inject_failed"
    label = next((el.get("text", {}).get("text") for blk in (body.get("message") or {}).get("blocks") or []
                  if blk.get("type") == "actions" for el in blk.get("elements") or [] if el.get("action_id") == action_id),
                 a2ui_action["name"])
    rendered = render_surface(rec, interactive=False,
                              footer=f"✅ <@{user_id}> → *{esc(str(label))}* · sent to the agent")
    try:
        await slack.update(channel=channel, ts=ts, text=rendered.text, blocks=rendered.blocks)
    except Exception:
        pass  # the turn is already queued; a stale card is cosmetic
    return "injected"
