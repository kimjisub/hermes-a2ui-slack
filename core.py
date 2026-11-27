"""Surface state + the two flows (tool call, button click), with Slack and the gateway injected.

Nothing here imports Hermes or Slack: ``__init__.py`` hands in a ``post``/``update``/``ephemeral``
coroutine set, an ``inject`` callable and an ``authorize`` callable, so the flows are unit-tested
with fakes.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

from . import catalog as _catalog
from . import validate
from .functions import Evaluator, get_path, set_path, to_text
from .renderer import (BUTTON_ACTION, INPUT_ACTION, MODAL_ACTION, TAB_ACTION, action_refs, apply_state_values,
                       blocking_failures, find_component, is_link_button, normalize_components,
                       render_modal, clip, esc, plain, press_failures, render_surface,
                       resolve_action_ex, resolve_function_action)

logger = logging.getLogger(__name__)

MAX_COMPONENTS = 300
MAX_FRAMES = 20
MAX_PAYLOAD_CHARS = 100_000
MAX_INJECT_CHARS = 8000
STATE_TTL_SECONDS = 14 * 24 * 3600
SURFACE_KINDS = ("createSurface", "updateComponents", "updateDataModel", "deleteSurface")
RPC_KINDS = ("callRendererFunction", "agentFunctionResponse")
KINDS = SURFACE_KINDS + RPC_KINDS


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

    def find_rpc(self, session_key: str, call_id: str) -> Optional[tuple[str, dict]]:
        """The surface of *session_key* waiting for the agent's answer to *call_id*."""
        with self._lock:
            for key, rec in self._load().items():
                if rec.get("session_key") == session_key and call_id in (rec.get("rpc") or {}):
                    return key, rec
        return None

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
        if not isinstance(body, dict):
            raise ValueError(f"messages[{i}].{kinds[0]} must be an object")
        if kinds[0] in SURFACE_KINDS and not str(body.get("surfaceId") or "").strip():
            raise ValueError(f"messages[{i}].{kinds[0]}.surfaceId is required")
        if kinds[0] in RPC_KINDS and not str(body.get("functionCallId") or "").strip():
            raise ValueError(f"messages[{i}].{kinds[0]}.functionCallId is required")
        out.append({"kind": kinds[0], "body": body, "version": str(msg.get("version") or "")})
    return out


def _merge_components(existing: list, incoming: list) -> list:
    by_id = {str(c["id"]): c for c in existing if isinstance(c, dict) and "id" in c}
    for comp in incoming:
        if isinstance(comp, dict) and comp.get("id") not in (None, ""):
            by_id[str(comp["id"])] = comp
    return list(by_id.values())


def _canonical(plan: "Plan", sid: str, comps: Any) -> Any:
    """Normalize incoming components to the canonical v1.0 shape once, at ingestion, so the stored
    record (and every consumer: render, click resolution, checks, modals, RPC) sees one shape.
    Older spellings (v0.8 nested ``component``, ``explicitList``, ``literalString``, v0.8 actions)
    are accepted and noted, not rejected."""
    if not isinstance(comps, list):
        return comps
    out = normalize_components(comps)
    if out != comps:
        plan.notes.append(f"{sid}: components in an older A2UI shape (v0.8) were normalized to v1.0")
    return out


@dataclass
class Plan:
    """What one tool call does: final record per touched surface (``None`` = delete) + feedback."""
    work: dict = field(default_factory=dict)
    notes: list = field(default_factory=list)
    errors: list = field(default_factory=list)   # renderer_to_agent ``error`` envelopes
    frames: list = field(default_factory=list)   # work snapshots after each envelope (progressive)
    renderer_calls: list = field(default_factory=list)  # validated callRendererFunction, run after the writes
    responses: list = field(default_factory=list)  # renderer_to_agent messages answered while planning


def plan_messages(store: SurfaceStore, session: Session, messages: list[dict], *, frames: bool = False) -> Plan:
    """Apply envelopes to in-memory copies of this session's records, without touching Slack or the
    file. An invalid envelope is skipped and reported (``Plan.errors``); the others still apply.

    ``deleteSurface`` followed by ``createSurface`` for the same id in one call edits the existing
    Slack message in place instead of posting a new one."""
    plan = Plan()
    deleted: dict[str, dict] = {}
    for msg in messages:
        kind, body = msg["kind"], msg["body"]
        if kind == "callRendererFunction":
            _plan_renderer_call(plan, store, session, body)
            continue
        if kind == "agentFunctionResponse":
            _plan_agent_response(plan, store, session, body)
            if frames:
                plan.frames.append(json.loads(json.dumps(plan.work)))
            continue
        sid = str(body["surfaceId"]).strip()
        key = surface_key(session.session_key, sid)
        if msg["version"] and msg["version"] != "1.0":
            plan.notes.append(f"{sid}: version {msg['version']!r} treated as 1.0")
        rec = plan.work[key] if key in plan.work else store.get(key)
        err = lambda code, text, path=None: plan.errors.append(validate.error(code, sid, text, path))  # noqa: E731
        if kind == "createSurface":
            if rec is not None:
                err("INTEGRITY_ERROR", f"surface {sid} already exists; send deleteSurface first "
                                       "(delete + create in one call edits the card in place)")
                continue
            if body.get("theme") is not None:
                err("VALIDATION_FAILED", "'theme' is not part of A2UI v1.0 and was ignored", "/theme")
            catalog_id = body.get("catalogId")
            if not catalog_id:
                catalog_id = _catalog.BASIC_CATALOG_ID
                plan.notes.append(f"{sid}: no catalogId; using the basic catalog")
            elif catalog_id not in _catalog.DEFAULT_CATALOGS:
                err("CATALOG_NOT_FOUND", f"unknown catalog {catalog_id}; basic-catalog components still render")
            comps = _canonical(plan, sid, body.get("components") or [])
            errs = validate.validate_components(comps, surface_id=sid, surface_catalog=catalog_id)
            plan.errors += errs
            merged = _merge_components([], comps if isinstance(comps, list) else [])
            if len(merged) > MAX_COMPONENTS:
                err("VALIDATION_FAILED", f"too many components ({len(merged)} > {MAX_COMPONENTS})", "/components")
                continue
            prev = deleted.get(key) or {}
            rec = {
                "surfaceId": sid, "session_key": session.session_key, "channel": prev.get("channel") or session.chat_id,
                "thread_ts": prev.get("thread_ts") or session.thread_id, "ts": prev.get("ts"),
                "team_id": session.team_id, "catalogId": catalog_id,
                "sendDataModel": bool(body.get("sendDataModel")),
                "components": merged,
                "dataModel": body.get("dataModel") if isinstance(body.get("dataModel"), dict) else {},
                "authority": {"requester_id": session.actor_id, "requester_name": session.actor_name or session.actor_id,
                              "chat_type": session.chat_type, "approvers": []},
                "frozen": False,
            }
        elif rec is None:
            err("INTEGRITY_ERROR", f"surface {sid} does not exist in this conversation; send createSurface first")
            continue
        elif kind == "updateComponents":
            comps = body.get("components")
            if not isinstance(comps, list) or not comps:
                err("VALIDATION_FAILED", "updateComponents needs a non-empty components list", "/components")
                continue
            comps = _canonical(plan, sid, comps)
            existing = normalize_components(rec.get("components") or [])
            plan.errors += validate.validate_components(comps, surface_id=sid, surface_catalog=rec.get("catalogId")
                                                        or _catalog.BASIC_CATALOG_ID, existing=existing)
            merged = _merge_components(existing, comps)
            if len(merged) > MAX_COMPONENTS:
                err("VALIDATION_FAILED", f"too many components ({len(merged)} > {MAX_COMPONENTS})", "/components")
                continue
            rec = dict(rec, components=merged, frozen=False)
        elif kind == "updateDataModel":
            if "value" not in body:
                err("VALIDATION_FAILED", "updateDataModel needs 'value' (null deletes)", "/value")
                continue
            model = json.loads(json.dumps(rec.get("dataModel") or {}))
            model = set_path(model, str(body.get("path") or "/"), body["value"])
            rec = dict(rec, dataModel=model if isinstance(model, dict) else {}, frozen=False)
        elif kind == "deleteSurface":
            deleted[key] = rec
            rec = None
        plan.work[key] = rec
        if frames:
            plan.frames.append(json.loads(json.dumps(plan.work)))
    if frames and len(plan.frames) > MAX_FRAMES:  # keep the first frames and always the final state
        plan.frames = plan.frames[: MAX_FRAMES - 1] + [plan.frames[-1]]
    return plan


# --- function RPC (A2UI v1.0 callRendererFunction / callAgentFunction) ------------------

def _rpc_error(call_id: str, code: str, message: str) -> dict:
    return {"version": "1.0", "rendererFunctionResponse": {"functionCallId": call_id,
                                                           "error": {"code": code, "message": message}}}


def _plan_renderer_call(plan: Plan, store: SurfaceStore, session: Session, body: dict) -> None:
    """``callRendererFunction``: validate now (catalog, ``allowedCallers``, user activation,
    arguments) and run after the card writes. The surface data model is captured here, so
    envelopes before the call apply first and later ones do not leak into it."""
    call_id = str(body["functionCallId"])
    fc = body.get("callFunction") if isinstance(body.get("callFunction"), dict) else {}
    name, cat_id = str(fc.get("@call") or ""), fc.get("catalogId")
    if not name or not cat_id:
        plan.responses.append({"version": "1.0", "error": {
            "code": "INVALID_FUNCTION_CALL", "functionCallId": call_id,
            "message": "Malformed callRendererFunction payload: callFunction needs @call and catalogId."}})
        return
    cat = _catalog.DEFAULT_CATALOGS.get(cat_id)
    if cat is None:
        plan.responses.append(_rpc_error(call_id, "INVALID_FUNCTION_CALL", f"Catalog not registered: {cat_id}"))
        return
    fdef = cat.functions.get(name)
    if fdef is None or name not in _catalog.LOCAL_FUNCTIONS.get(cat_id, ()):
        plan.responses.append(_rpc_error(call_id, "INVALID_FUNCTION_CALL", f"Function '{name}' is not registered in {cat_id}."))
        return
    if fdef.allowed_callers == "rendererOnly" or fdef.requires_user_activation:
        why = "requires user activation" if fdef.requires_user_activation else f"allowedCallers is {fdef.allowed_callers}"
        plan.responses.append(_rpc_error(call_id, "INVALID_FUNCTION_CALL",
                                         f"Function '{name}' cannot be called by agent ({why})."))
        return
    rec_key, snapshot = None, None
    if body.get("surfaceId"):
        rec_key = surface_key(session.session_key, str(body["surfaceId"]))
        rec = plan.work[rec_key] if rec_key in plan.work else store.get(rec_key)
        if rec is None:
            plan.responses.append(_rpc_error(call_id, "INVALID_FUNCTION_CALL",
                                             f"No active surface {body['surfaceId']} in this conversation."))
            return
        snapshot = json.loads(json.dumps(rec.get("dataModel") or {}))
    raw_args = fc.get("args") if isinstance(fc.get("args"), dict) else {}
    ev = Evaluator(snapshot or {}, catalog_id=cat_id)
    args = {k: ev.resolve(v) for k, v in raw_args.items()}
    if ev.errors:
        plan.responses.append(_rpc_error(call_id, "EXECUTION_ERROR", "; ".join(e["message"] for e in ev.errors)))
        return
    missing = [a for a in fdef.required_args if a not in args]
    unknown = [a for a in args if a not in fdef.args]
    if missing or unknown:
        detail = ", ".join([f"missing {a}" for a in missing] + [f"unknown {a}" for a in unknown])
        plan.responses.append(_rpc_error(call_id, "INVALID_FUNCTION_CALL", f"Function '{name}': {detail}"))
        return
    plan.renderer_calls.append({"id": call_id, "name": name, "catalogId": cat_id, "args": args,
                                "surfaceKey": rec_key, "dataModel": snapshot})


def _plan_agent_response(plan: Plan, store: SurfaceStore, session: Session, body: dict) -> None:
    """``agentFunctionResponse``: settle the pending ``callAgentFunction`` and re-render its card."""
    call_id = str(body["functionCallId"])
    if ("value" in body) == ("error" in body):
        plan.responses.append({"version": "1.0", "error": {
            "code": "VALIDATION_FAILED", "functionCallId": call_id,
            "message": "agentFunctionResponse needs exactly one of value / error"}})
        return
    found = next(((k, r) for k, r in plan.work.items() if r and call_id in (r.get("rpc") or {})), None) \
        or store.find_rpc(session.session_key, call_id)
    if found is None:
        plan.responses.append({"version": "1.0", "error": {
            "code": "INVALID_FUNCTION_CALL", "functionCallId": call_id,
            "message": "No pending callAgentFunction with this id in this conversation."}})
        return
    key, rec = found
    rec = json.loads(json.dumps(rec))
    pending = rec["rpc"].pop(call_id)
    error = body.get("error") if isinstance(body.get("error"), dict) else None
    if pending.get("kind") == "binding":
        rec.setdefault("agentValues", {})[pending["key"]] = {"error": error} if error else {"value": body.get("value")}
        if error:  # a failed binding resolves to null and is reported (A2UI "Failure Propagation")
            plan.responses.append({"version": "1.0", "error": {
                "code": "EXPRESSION_ERROR", "functionCallId": call_id,
                "message": f"{pending.get('name')}: {error.get('code')}: {error.get('message')}"}})
    else:
        rec.setdefault("ui", {}).setdefault("rpcStatus", {})[pending["inst"]] = (
            {"state": "error", "name": pending.get("name"), "error": error} if error
            else {"state": "done", "name": pending.get("name"), "value": body.get("value")})
    plan.work[key] = rec


def new_call_id() -> str:
    return "fc_" + uuid.uuid4().hex[:16]


def call_agent_envelope(surface_id: str, call_id: str, catalog_id: str, name: str, args: dict) -> dict:
    return {"version": "1.0", "callAgentFunction": {"surfaceId": surface_id, "functionCallId": call_id,
                                                     "callFunction": {"@call": name, "catalogId": catalog_id,
                                                                      "args": args}}}


def register_agent_calls(rec: dict, rendered: Any) -> list[dict]:
    """Give the agent-side calls a render needs an id and remember them on the record.

    The calls come from the render's bindings and from its ``@checks`` (evaluated in a validate
    pass, so a check such as ``inStock`` is asked before the user presses). Returns the
    ``callAgentFunction`` envelopes to send. A call already pending or answered (same catalog,
    function and resolved arguments) is not sent again (spec: reactive calls MAY share)."""
    out: list[dict] = []
    calls = rec.setdefault("agentCalls", {})
    rpc = rec.setdefault("rpc", {})
    wanted = list(getattr(rendered, "agent_calls", None) or [])
    if not rec.get("frozen"):
        wanted += render_surface(rec, validate=True).agent_calls
    for call in wanted:
        if call["key"] in calls or call["key"] in (rec.get("agentValues") or {}):
            continue
        call_id = new_call_id()
        calls[call["key"]] = call_id
        rpc[call_id] = {"kind": "binding", "key": call["key"], "name": call["name"]}
        out.append(call_agent_envelope(rec["surfaceId"], call_id, call["catalogId"], call["name"], call["args"]))
    return out


def forget_agent_calls(rec: dict, envelopes: list[dict]) -> None:
    """Undo :func:`register_agent_calls` for envelopes that could not be delivered."""
    for env in envelopes:
        pend = (rec.get("rpc") or {}).pop(env["callAgentFunction"]["functionCallId"], {})
        (rec.get("agentCalls") or {}).pop(pend.get("key"), None)


def rpc_message(envelopes: list[dict], user_id: str = "") -> str:
    """The injected text for renderer -> agent ``callAgentFunction`` requests."""
    lines = ["[A2UI callAgentFunction] " + json.dumps(e, ensure_ascii=False, separators=(",", ":")) for e in envelopes]
    lines.append('Answer each with a2ui_render(messages=[{"version":"1.0","agentFunctionResponse":'
                 '{"functionCallId":"…","value":…}}]) or "error":{"code","message"} instead of "value".'
                 + (f" by=<@{user_id}>" if user_id else ""))
    return clip("\n".join(lines), MAX_INJECT_CHARS)


def _code_block(text: str) -> str:
    return "```" + text.replace("```", "``\u200b`") + "```"


async def run_renderer_calls(plan: Plan, session: Session, slack: SlackOps) -> list[dict]:
    """Execute the validated ``callRendererFunction``s: one ``rendererFunctionResponse`` each."""
    out: list[dict] = []
    for call in plan.renderer_calls:
        name, args = call["name"], call["args"]
        try:
            value: Any = None
            if name == "notify":
                if not session.actor_id:
                    raise RuntimeError("no user to notify in this conversation")
                await slack.ephemeral(channel=session.chat_id, user=session.actor_id,
                                      thread_ts=session.thread_id or None, text=clip(to_text(args.get("message")), 3000))
            elif name == "copyText":
                label, text = to_text(args.get("label")), to_text(args.get("text"))
                blocks = ([{"type": "context", "elements": [{"type": "mrkdwn", "text": clip(esc(label), 3000)}]}]
                          if label else [])
                blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": clip(_code_block(text), 3000)}})
                await slack.post(channel=session.chat_id, thread_ts=session.thread_id or None,
                                 text=clip(label or text, 3000), blocks=blocks)
            elif name == "getDataModel":
                value = get_path(call.get("dataModel") or {}, str(args.get("path") or "/"))
            else:
                raise RuntimeError(f"no implementation for {name}")
            out.append({"version": "1.0", "rendererFunctionResponse": {"functionCallId": call["id"], "value": value}})
        except Exception as exc:
            out.append(_rpc_error(call["id"], "EXECUTION_ERROR", f"{name} failed: {exc}"))
    return out


SlackCall = Callable[..., Awaitable[dict]]


@dataclass
class SlackOps:
    post: SlackCall        # (channel, thread_ts, text, blocks) -> {"ts", "channel"}
    update: SlackCall      # (channel, ts, text, blocks) -> {}
    ephemeral: SlackCall   # (channel, user, text, thread_ts) -> {}
    open_view: Optional[SlackCall] = None    # (trigger_id, view) -> {"view": {...}}
    update_view: Optional[SlackCall] = None  # (view_id, view) -> {}


async def commit(store: SurfaceStore, session: Session, work: dict, slack: SlackOps,
                 throttle: Optional[Throttle] = None, continuing: bool = False) -> list[dict]:
    """Render and post/update each touched surface, saving state after each Slack write.

    All envelopes of one call are already coalesced into ``work`` (one write per surface);
    ``throttle`` spaces writes to the same card across calls (streamed incremental updates).
    ``continuing``: *work* is a later frame of the same call, so a surface posted by an earlier
    frame is edited instead of posted again."""
    results = []
    for key, rec in work.items():
        old = store.get(key)
        if continuing and rec is not None and not rec.get("ts") and old and old.get("ts"):
            rec = dict(rec, ts=old["ts"], channel=old.get("channel") or rec.get("channel"))
        if throttle is not None:
            await throttle.wait(key)
        if rec is None:
            if old and old.get("ts"):
                title = plain(render_surface(old, interactive=False).text)
                await slack.update(channel=old["channel"], ts=old["ts"], text=f"Closed card: {clip(title, 200)}", blocks=[
                    {"type": "context", "elements": [{"type": "mrkdwn", "text": f"🗑️ ~{esc(clip(title, 2800))}~ (closed)"}]}])
            store.delete(key)
            results.append({"surfaceId": key.split(":", 1)[1], "op": "deleted"})
            continue
        rendered = render_record(rec)
        rec["inputs"], rec["buttons"], rec["tabs"], rec["live"], rec["modals"] = (
            rendered.inputs, rendered.buttons, rendered.tabs, rendered.live, rendered.modals)
        agent_calls = register_agent_calls(rec, rendered)
        had_ts = bool(rec.get("ts"))
        resp, rendered = await write_card(slack, rec, rendered)
        if had_ts:
            op = "updated"
        else:
            rec["ts"], rec["channel"] = resp.get("ts"), resp.get("channel") or rec["channel"]
            op = "posted"
        store.put(key, rec)
        results.append({"surfaceId": rec["surfaceId"], "op": op, "blocks": len(rendered.blocks),
                        "buttons": len(rendered.buttons), "inputs": len(rendered.inputs),
                        **({"warnings": rendered.warnings} if rendered.warnings else {}),
                        **({"agentCalls": agent_calls} if agent_calls else {}),
                        **({"errors": render_errors(rec["surfaceId"], rendered.errors)} if rendered.errors else {})})
    return results


def render_errors(surface_id: str, errors: list[dict]) -> list[dict]:
    """Renderer evaluation errors (``{"code", "message"}``) as ``renderer_to_agent`` envelopes."""
    return [validate.error(e.get("code") or "EXPRESSION_ERROR", surface_id, e.get("message") or "") for e in errors]


def error_message(errors: list[dict]) -> str:
    """The injected text for renderer -> agent ``error`` messages raised outside a tool call."""
    lines = ["[A2UI error] " + json.dumps(e, ensure_ascii=False, separators=(",", ":")) for e in errors]
    return clip("\n".join(lines), MAX_INJECT_CHARS)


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


class Throttle:
    """Per-surface rate limit and coalescing for ``chat.update``.

    ``wait(key)`` spaces updates of one message at least ``interval`` seconds apart (Slack allows
    about one message update per second). ``schedule(key, job)`` coalesces: while a job for *key*
    is already waiting, later requests are dropped, because the job re-reads the latest state when
    it runs."""

    def __init__(self, interval: float = 1.0, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep):
        self.interval, self.clock, self.sleep = interval, clock, sleep
        self._last: dict[str, float] = {}
        self._scheduled: set[str] = set()

    async def wait(self, key: str) -> None:
        last = self._last.get(key)
        if last is not None:
            delay = last + self.interval - self.clock()
            if delay > 0:
                await self.sleep(delay)
        self._last[key] = self.clock()

    def schedule(self, key: str, job: Callable[[], Awaitable[Any]]) -> Optional["asyncio.Future"]:
        if key in self._scheduled:
            return None
        self._scheduled.add(key)

        async def runner() -> None:
            try:
                await self.wait(key)
            finally:
                self._scheduled.discard(key)
            await job()

        return asyncio.ensure_future(runner())


IMMEDIATE = Throttle(interval=0.0)


def render_record(rec: dict, **kw: Any):
    """Render a stored surface as it should currently look (frozen cards keep their footer;
    cards Slack rejected once stay in conservative ``safe`` mode)."""
    kw.setdefault("safe", bool(rec.get("safe")))
    if rec.get("frozen"):
        return render_surface(rec, interactive=False, footer=rec.get("footer"), **kw)
    return render_surface(rec, **kw)


BLOCK_ERRORS = frozenset({"invalid_blocks", "invalid_blocks_format", "invalid_attachments", "msg_blocks_too_long",
                          "invalid_arguments"})


def slack_error_code(exc: BaseException) -> str:
    """The Slack Web API ``error`` code carried by an SDK exception (``SlackApiError.response``)."""
    resp = getattr(exc, "response", None)
    try:
        data = resp.data if hasattr(resp, "data") else dict(resp or {})
        return str(data.get("error") or "")
    except Exception:
        return ""


async def write_card(slack: SlackOps, rec: dict, rendered: Any) -> tuple[dict, Any]:
    """Post or edit *rec*'s message with *rendered*. If Slack rejects the rich blocks
    (``invalid_blocks`` and friends: a markdown / table / video block or an attachment it will
    not take here), re-render conservatively (``safe``) once, remember that on the record and retry."""
    async def send(r: Any) -> dict:
        kw: dict[str, Any] = {"text": r.text, "blocks": r.blocks}
        if r.attachments:
            kw["attachments"] = r.attachments
        if rec.get("ts"):
            return await slack.update(channel=rec["channel"], ts=rec["ts"], **kw) or {}
        return await slack.post(channel=rec["channel"], thread_ts=rec.get("thread_ts") or None, **kw) or {}

    try:
        return await send(rendered), rendered
    except Exception as exc:
        if rec.get("safe") or slack_error_code(exc) not in BLOCK_ERRORS:
            raise
        rec["safe"] = True
        safe = render_record(rec)
        if not rec.get("frozen"):
            rec["inputs"], rec["buttons"] = safe.inputs, safe.buttons
        safe.warnings.append(f"Slack rejected the card ({slack_error_code(exc)}); re-rendered with conservative blocks")
        return await send(safe), safe


async def refresh(store: SurfaceStore, key: str, rec: dict, slack: SlackOps,
                  inject: Optional[Callable[[str, str], bool]] = None) -> None:
    """Re-render *rec* locally (no agent turn) and edit its Slack message. Agent-side functions
    that bindings newly need go out as ``callAgentFunction`` through *inject*."""
    rendered = render_record(rec)
    if not rec.get("frozen"):
        rec["inputs"], rec["buttons"] = rendered.inputs, rendered.buttons
    rec["tabs"], rec["live"], rec["modals"] = rendered.tabs, rendered.live, rendered.modals
    if inject is not None:
        envelopes = register_agent_calls(rec, rendered)
        if envelopes and not inject(rec.get("session_key") or "", rpc_message(envelopes)):
            forget_agent_calls(rec, envelopes)  # not delivered: a later render retries
    store.put(key, rec)
    if rec.get("ts"):
        await write_card(slack, rec, rendered)
        store.put(key, rec)


def _state_values(body: dict) -> dict:
    return ((body.get("state") or {}).get("values") or {}) if isinstance(body, dict) else {}


async def handle_click(body: dict, action: dict, *, store: SurfaceStore, slack: SlackOps,
                       inject: Callable[[str, str], bool],
                       authorize: Callable[[dict, str], Optional[str]],
                       throttle: Optional[Throttle] = None) -> str:
    """Everything after ``ack()``. Returns a short outcome code (tests and logs)."""
    channel, ts, thread_ts, user_id = _origin(body)
    action_id = str(action.get("action_id") or "")
    if isinstance(body.get("view"), dict) and (body.get("container") or {}).get("type", "view") == "view":
        return await _handle_view_action(body, action, store=store, slack=slack, inject=inject,
                                         authorize=authorize)
    if action_id.startswith(MODAL_ACTION):
        return await _open_modal(body, action, store=store, slack=slack, authorize=authorize)
    if action_id.startswith(TAB_ACTION):
        return await _handle_tab(body, action, store=store, slack=slack, inject=inject)
    if action_id.startswith(INPUT_ACTION):
        return await _handle_input(body, action, store=store, slack=slack, throttle=throttle or IMMEDIATE,
                                   inject=inject)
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
        value = json.loads(action.get("value") or (action.get("selected_option") or {}).get("value") or "{}")
    except ValueError:
        value = {}
    component_id = str(value.get("c") or (rec.get("buttons") or {}).get(action_id, {}).get("component") or "")
    scope = str(value.get("p") or (rec.get("buttons") or {}).get(action_id, {}).get("scope") or "")
    apply_state_values(rec.setdefault("dataModel", {}), rec.get("inputs") or {}, _state_values(body))
    failures = press_failures(rec, component_id, scope)
    ui = rec.setdefault("ui", {})
    if failures:
        # Checks failed: keep the card interactive, show the messages inline and privately, inject nothing.
        ui["checkErrors"] = failures
        try:
            await refresh(store, key, rec, slack, inject)
        except Exception:
            store.put(key, rec)
        lines = [f"• {f.get('message') or 'Invalid value'}" for fs in failures.values() for f in fs
                 if (f.get("severity") or "error") == "error"]
        await slack.ephemeral(channel=channel, user=user_id, thread_ts=thread_ts or None,
                              text=clip("Please fix the form first:\n" + "\n".join(lines), 3000))
        return "checks_failed"
    ui.pop("checkErrors", None)
    label = next((el.get("text", {}).get("text") for blk in (body.get("message") or {}).get("blocks") or []
                  if blk.get("type") == "actions" for el in blk.get("elements") or [] if el.get("action_id") == action_id),
                 None)
    return await _dispatch(rec, key, component_id, scope, user_id, label, store=store, slack=slack, inject=inject,
                           channel=channel, thread_ts=thread_ts)


async def _dispatch(rec: dict, key: str, component_id: str, scope: str, user_id: str, label: Optional[str], *,
                    store: SurfaceStore, slack: SlackOps, inject: Callable[[str, str], bool],
                    channel: str, thread_ts: str) -> str:
    """Send a pressed Button's ``action`` to the agent and freeze the card (shared by card
    buttons, modal buttons and modal submit). A ``functionCall`` action runs locally (Slack
    catalog ``notify`` / ``copyText``) or goes to the agent as ``callAgentFunction``."""
    fn, fn_errors = resolve_function_action(rec, component_id, scope)
    if fn is not None or fn_errors:
        return await _dispatch_function(rec, key, component_id, scope, user_id, fn, fn_errors, store=store,
                                        slack=slack, inject=inject, channel=channel, thread_ts=thread_ts)
    a2ui_action, action_errors = resolve_action_ex(rec, component_id, scope)
    if action_errors:
        # Action pipeline failure: dispatch nothing, report the error (A2UI v1.0 "Failure Propagation").
        store.put(key, rec)
        inject(rec.get("session_key") or "", error_message(render_errors(rec["surfaceId"], action_errors)))
        await slack.ephemeral(channel=channel, user=user_id, thread_ts=thread_ts or None,
                              text="This button could not run: " + "; ".join(e["message"] for e in action_errors)[:500])
        return "action_error"
    if a2ui_action is None:
        store.put(key, rec)  # keep typed input
        comp = find_component(rec, component_id)
        if is_link_button(comp):
            return "no_event"  # a link button: Slack opened the URL, there is no agent event
        # Never fail silently: the presser expected something to happen.
        logger.warning("a2ui-slack: button press resolved to no action (surfaceId=%s component=%s)",
                       rec.get("surfaceId"), component_id or "?")
        why = (f"component {component_id!r} does not exist on surface {rec.get('surfaceId')}" if comp is None else
               f"Button {component_id!r} has no action (needs action.event or action.functionCall)")
        try:
            inject(rec.get("session_key") or "", error_message([validate.error(
                "VALIDATION_FAILED", str(rec.get("surfaceId") or ""), f"A user pressed a button but nothing was sent: {why}.")]))
        except Exception:
            logger.warning("a2ui-slack: could not report the missing action to the agent", exc_info=True)
        await slack.ephemeral(channel=channel, user=user_id, thread_ts=thread_ts or None,
                              text="This button has no action attached; nothing was sent to the agent.")
        return "no_action"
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
    rec["footer"] = f"✅ <@{user_id}> → *{esc(str(label or a2ui_action['name']))}* · sent to the agent"
    store.put(key, rec)
    try:
        await refresh(store, key, rec, slack)
    except Exception:
        pass  # the turn is already queued; a stale card is cosmetic
    return "injected"


async def _dispatch_function(rec: dict, key: str, component_id: str, scope: str, user_id: str,
                             fn: Optional[dict], fn_errors: list[dict], *, store: SurfaceStore, slack: SlackOps,
                             inject: Callable[[str, str], bool], channel: str, thread_ts: str) -> str:
    if fn_errors or fn is None:
        store.put(key, rec)
        inject(rec.get("session_key") or "", error_message(render_errors(rec["surfaceId"], fn_errors)))
        await slack.ephemeral(channel=channel, user=user_id, thread_ts=thread_ts or None,
                              text="This button could not run: " + "; ".join(e["message"] for e in fn_errors)[:500])
        return "action_error"
    name, args = fn["@call"], fn["args"]
    if fn["local"]:
        store.put(key, rec)
        if fn["catalogId"] == _catalog.SLACK_CATALOG_ID and name == "notify":
            await slack.ephemeral(channel=channel, user=user_id, thread_ts=thread_ts or None,
                                  text=clip(to_text(args.get("message")), 3000))
        elif fn["catalogId"] == _catalog.SLACK_CATALOG_ID and name == "copyText":
            label = to_text(args.get("label"))
            await slack.ephemeral(channel=channel, user=user_id, thread_ts=thread_ts or None,
                                  text=clip((label + "\n" if label else "") + _code_block(to_text(args.get("text"))), 3000))
        # openUrl ran in the user's browser (link button); other basic functions have no effect.
        return "local_function"
    inst = component_id if not scope else f"{component_id}@{scope}"
    rpc = rec.setdefault("rpc", {})
    if any(v.get("kind") == "action" and v.get("inst") == inst for v in rpc.values()):
        await slack.ephemeral(channel=channel, user=user_id, thread_ts=thread_ts or None,
                              text="Still waiting for the agent to answer this one.")
        return "rpc_pending"
    call_id = new_call_id()
    envelope = call_agent_envelope(rec["surfaceId"], call_id, fn["catalogId"], name, args)
    rpc[call_id] = {"kind": "action", "inst": inst, "name": name}
    rec.setdefault("ui", {}).setdefault("rpcStatus", {})[inst] = {"state": "pending", "name": name}
    store.put(key, rec)
    if not inject(rec.get("session_key") or "", rpc_message([envelope], user_id)):
        rpc.pop(call_id, None)
        rec["ui"]["rpcStatus"].pop(inst, None)
        store.put(key, rec)
        await slack.ephemeral(channel=channel, user=user_id, thread_ts=thread_ts or None,
                              text="Could not deliver this to the agent (check plugins.entries.a2ui-slack.allow_gateway_injection and the gateway log).")
        return "inject_failed"
    try:
        await refresh(store, key, rec, slack)
    except Exception:
        pass
    return "agent_call"


async def _handle_tab(body: dict, action: dict, *, store: SurfaceStore, slack: SlackOps,
                      inject: Optional[Callable[[str, str], bool]] = None) -> str:
    """Tab bar press: switch the active tab and re-render locally (no agent turn).

    Anyone who can see the card may switch tabs (it only changes what is shown); typed input is
    folded into the data model first so it survives the re-render."""
    channel, ts, _thread_ts, _user = _origin(body)
    found = store.find_by_message(channel, ts)
    if found is None:
        return "unknown_card"
    key, rec = found
    tab = (rec.get("tabs") or {}).get(str(action.get("action_id") or "")) or {}
    inst = tab.get("inst")
    index = tab.get("index")
    if index is None:  # static_select tab picker
        try:
            index = int(((action.get("selected_option") or {}).get("value")) or 0)
        except (TypeError, ValueError):
            index = 0
    if inst is None:
        return "ignored"
    if not rec.get("frozen"):
        apply_state_values(rec.setdefault("dataModel", {}), rec.get("inputs") or {}, _state_values(body))
    rec.setdefault("ui", {}).setdefault("tabs", {})[inst] = int(index)
    await refresh(store, key, rec, slack, inject)
    return "tab_switched"


async def _handle_input(body: dict, action: dict, *, store: SurfaceStore, slack: SlackOps, throttle: Throttle,
                        inject: Optional[Callable[[str, str], bool]] = None) -> str:
    """An input changed (``dispatch_action``): fold the new values into the data model and, when
    other components depend on them, schedule a throttled local re-render. No agent turn."""
    channel, ts, _thread_ts, _user = _origin(body)
    found = store.find_by_message(channel, ts)
    if found is None:
        return "ignored"
    key, rec = found
    block_id = str(action.get("block_id") or "")
    ui = rec.get("ui") or {}
    if rec.get("frozen") or (block_id not in (rec.get("live") or []) and not ui.get("checkErrors")):
        return "ignored"
    apply_state_values(rec.setdefault("dataModel", {}), rec.get("inputs") or {}, _state_values(body))
    store.put(key, rec)

    async def job() -> None:
        latest = store.get(key)
        if not latest or latest.get("frozen"):
            return
        shown = (latest.get("ui") or {}).get("checkErrors")
        if shown:  # re-validate only what is already flagged, so errors clear as the user fixes them
            fresh = render_surface(latest, validate=True).check_failures
            still = {inst: fresh[inst]["failures"] for inst in shown if inst in fresh}
            if still:
                latest["ui"]["checkErrors"] = still
            else:
                latest["ui"].pop("checkErrors", None)
        await refresh(store, key, latest, slack, inject)

    task = throttle.schedule(key, job)
    if task is not None and throttle is IMMEDIATE:
        await task
    return "live_update" if task is not None else "coalesced"


# --- modals: views.open, block actions inside the view, view_submission ---------------

def _modal_meta(rec_key: str, modal: str, scope: str, index: Any) -> str:
    return json.dumps({"k": rec_key, "m": modal, "p": scope, "i": index}, separators=(",", ":"))


def _view_record(body: dict, store: SurfaceStore) -> Optional[tuple[str, dict, dict]]:
    view = body.get("view") or {}
    try:
        meta = json.loads(view.get("private_metadata") or "{}")
    except ValueError:
        return None
    rec = store.get(str(meta.get("k") or "")) if meta.get("k") else None
    if rec is None or not meta.get("m"):
        return None
    return str(meta["k"]), rec, meta


def _modal(rec: dict, meta: dict, **kw: Any):
    return render_modal(rec, str(meta["m"]), str(meta.get("p") or ""), meta.get("i"),
                        metadata=_modal_meta(meta["k"], meta["m"], meta.get("p") or "", meta.get("i")), **kw)


async def _open_modal(body: dict, action: dict, *, store: SurfaceStore, slack: SlackOps,
                      authorize: Callable[[dict, str], Optional[str]]) -> str:
    """A Modal trigger was pressed: open the modal content as a Slack modal (``views.open``)."""
    channel, ts, thread_ts, user_id = _origin(body)
    found = store.find_by_message(channel, ts)
    if found is None:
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
    info = (rec.get("modals") or {}).get(str(action.get("action_id") or "")) or {}
    if not info:
        return "ignored"
    apply_state_values(rec.setdefault("dataModel", {}), rec.get("inputs") or {}, _state_values(body))
    rec.setdefault("ui", {}).pop("checkErrors", None)
    store.put(key, rec)
    meta = {"k": key, "m": info["modal"], "p": info.get("scope") or "", "i": info.get("index")}
    if slack.open_view is None or not body.get("trigger_id"):
        await slack.ephemeral(channel=channel, user=user_id, thread_ts=thread_ts or None,
                              text="This card's dialog cannot be opened here.")
        return "no_modal"
    await slack.open_view(trigger_id=body["trigger_id"], view=_modal(rec, meta).view)
    return "modal_opened"


def _modal_failures(rec: dict, meta: dict, component_id: Optional[str], scope: str = "") -> dict:
    refs = action_refs(rec, component_id, scope) if component_id else None
    return blocking_failures(_modal(rec, meta, validate=True).check_failures, component_id, scope, refs)


async def _update_view(slack: SlackOps, body: dict, view: dict) -> None:
    if slack.update_view is not None:
        await slack.update_view(view_id=(body.get("view") or {}).get("id"), view=view)


async def _handle_view_action(body: dict, action: dict, *, store: SurfaceStore, slack: SlackOps,
                              inject: Callable[[str, str], bool],
                              authorize: Callable[[dict, str], Optional[str]]) -> str:
    """Tabs, live inputs and buttons inside an open A2UI modal (``views.update``)."""
    found = _view_record(body, store)
    if found is None:
        return "unknown_card"
    key, rec, meta = found
    user_id = (body.get("user") or {}).get("id") or ""
    action_id = str(action.get("action_id") or "")
    if rec.get("frozen"):
        return "already_sent"
    view_state = ((body.get("view") or {}).get("state") or {}).get("values") or {}
    current = _modal(rec, meta)
    apply_state_values(rec.setdefault("dataModel", {}), current.inputs, view_state)
    ui = rec.setdefault("ui", {})
    if action_id.startswith(TAB_ACTION):
        tab = current.tabs.get(action_id) or {}
        index = tab.get("index")
        if index is None:
            try:
                index = int(((action.get("selected_option") or {}).get("value")) or 0)
            except (TypeError, ValueError):
                index = 0
        if tab.get("inst") is not None:
            ui.setdefault("tabs", {})[tab["inst"]] = int(index)
        store.put(key, rec)
        await _update_view(slack, body, _modal(rec, meta).view)
        return "tab_switched"
    if action_id.startswith(INPUT_ACTION):
        if str(action.get("block_id") or "") not in current.live and not ui.get("checkErrors"):
            store.put(key, rec)
            return "ignored"
        if ui.get("checkErrors"):
            fresh = _modal(rec, meta, validate=True).check_failures
            still = {i: fresh[i]["failures"] for i in ui["checkErrors"] if i in fresh}
            if still:
                ui["checkErrors"] = still
            else:
                ui.pop("checkErrors", None)
        store.put(key, rec)
        await _update_view(slack, body, _modal(rec, meta).view)
        return "live_update"
    if not action_id.startswith(BUTTON_ACTION):
        return "ignored"
    refusal = authorize(rec.get("authority") or {}, user_id)
    if refusal:
        await _update_view(slack, body, _modal(rec, meta, notice=refusal).view)
        return "refused"
    info = current.buttons.get(action_id) or {}
    if not info and action.get("selected_option"):  # an overflow menu option stands for a button
        try:
            picked = json.loads((action.get("selected_option") or {}).get("value") or "{}")
            info = {"component": picked.get("c"), "scope": picked.get("p") or ""}
        except ValueError:
            info = {}
    component_id, scope = str(info.get("component") or ""), str(info.get("scope") or "")
    failures = _modal_failures(rec, meta, component_id, scope)
    if failures:
        ui["checkErrors"] = failures
        store.put(key, rec)
        await _update_view(slack, body, _modal(rec, meta).view)
        return "checks_failed"
    ui.pop("checkErrors", None)
    outcome = await _dispatch(rec, key, component_id, scope, user_id, None, store=store, slack=slack, inject=inject,
                              channel=rec.get("channel") or "", thread_ts=rec.get("thread_ts") or "")
    if outcome == "injected":
        await _update_view(slack, body, _modal(rec, meta, notice="✅ Sent to the agent.").view)
    return outcome


async def handle_view_submission(body: dict, *, store: SurfaceStore, slack: SlackOps,
                                 inject: Callable[[str, str], bool],
                                 authorize: Callable[[dict, str], Optional[str]]
                                 ) -> tuple[Optional[dict], Optional[Callable[[], Awaitable[str]]]]:
    """A modal's Submit: returns ``(ack payload, follow-up)``. The ack must go out within three
    seconds, so validation happens here and the agent turn is started by the follow-up.

    Failing ``@checks`` on input blocks answer ``response_action: errors`` (Slack shows them under
    each field); other failures (a checkbox, the submit button's own checks) re-render the view
    with inline messages (``response_action: update``)."""
    found = _view_record(body, store)
    if found is None:
        return {"response_action": "errors", "errors": {}}, None
    key, rec, meta = found
    user_id = (body.get("user") or {}).get("id") or ""
    refusal = authorize(rec.get("authority") or {}, user_id)
    if refusal or rec.get("frozen"):
        text = refusal or "An answer was already sent. Wait for the agent to update the card."
        return {"response_action": "update", "view": _modal(rec, meta, notice=text).view}, None
    current = _modal(rec, meta)
    view_state = ((body.get("view") or {}).get("state") or {}).get("values") or {}
    apply_state_values(rec.setdefault("dataModel", {}), current.inputs, view_state)
    submit = current.submit or {}
    failures = _modal_failures(rec, meta, submit.get("component"), str(submit.get("scope") or ""))
    ui = rec.setdefault("ui", {})
    if failures:
        input_blocks = {b.get("block_id") for b in current.view["blocks"] if b.get("type") == "input"}
        checked = _modal(rec, meta, validate=True).check_failures
        by_block = {checked[i]["block_id"]: fs for i, fs in failures.items() if i in checked}
        store.put(key, rec)
        if by_block and set(by_block) <= input_blocks and len(by_block) == len(failures):
            return {"response_action": "errors", "errors": {
                bid: clip("; ".join(str(f.get("message") or "Invalid value") for f in fs), 150)
                for bid, fs in by_block.items()}}, None
        ui["checkErrors"] = failures
        store.put(key, rec)
        return {"response_action": "update", "view": _modal(rec, meta).view}, None
    ui.pop("checkErrors", None)
    store.put(key, rec)

    async def follow() -> str:
        latest = store.get(key) or rec
        latest["dataModel"] = rec["dataModel"]
        if not submit:
            await refresh(store, key, latest, slack)  # "Done": values folded, nothing sent
            return "modal_saved"
        return await _dispatch(latest, key, str(submit["component"]), str(submit.get("scope") or ""), user_id,
                               submit.get("label"), store=store, slack=slack, inject=inject,
                               channel=latest.get("channel") or "", thread_ts=latest.get("thread_ts") or "")

    return None, follow
