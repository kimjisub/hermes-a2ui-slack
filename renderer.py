"""A2UI v1.0 surface -> Slack Block Kit. Pure: no I/O, no Slack client, never raises.

``render_surface(surface)`` takes ``{"surfaceId", "components", "dataModel"}`` (components as the
flat adjacency list of the A2UI wire format, or a ``{id: component}`` map) and returns a
``Rendered`` with ``blocks``, the mandatory ``text`` fallback, and ``inputs`` — which Slack
``state.values`` entry writes back to which data-model path — so the action handler can apply a
click's input state to the data model before resolving the action context.

Mapping (basic catalog, v1.0 names; v0.8 ``usageHint`` / ``MultipleChoice`` / ``literalString``
accepted for robustness). ``@metadata.extensions.slack`` carries optional Slack hints.

=================  ==================================================================
Text               body -> section (mrkdwn); multi-line block markdown (lists, quotes,
                   code fences, tables) -> markdown block; caption -> context;
                   ``# x``/h1-h2 -> header
Column/List        children flattened top-to-bottom
Card               children flattened (nested Card gets a divider); with
                   ``slack.color`` at the end of the message -> attachment with a colour bar
Row                all Buttons -> one actions block (crowded rows fold borderless buttons
                   into an overflow menu); 2+ Images -> gallery of image blocks;
                   Text/Icon/Image -> context (≤10); Texts -> section fields
Divider            divider
Image              image block (icon/avatar variant -> context image)
Button             button in an actions block (consecutive buttons share one block);
                   ``functionCall openUrl`` -> link button; other functionCalls run locally
                   (Slack catalog) or go to the agent (callAgentFunction)
TextField          plain_text_input (longText multiline), number_input, email_text_input /
                   url_text_input (email / URL checks or ``slack.inputType``),
                   rich_text_input (``slack.inputType: rich_text``)
CheckBox           actions block + checkboxes (one option)
ChoicePicker       radio_buttons / checkboxes (≤5 options) or static/multi_static_select
Slider             input + number_input (min/max)
DateTimeInput      input + datepicker / timepicker / datetimepicker
Tabs               tab bar (buttons, or a select beyond 5) + the active tab only
Modal              trigger button -> a real Slack modal (views.open) holding the content
Icon               emoji
Video              video block (``slack.embed`` + posterUrl) or a link with a thumbnail
AudioPlayer        section with a link
Table (Slack)      table block (one per message; monospace grid otherwise)
anything else      context placeholder "⚠️ unsupported component"
=================  ==================================================================

Slack limits enforced: 50 blocks (100 in modals; interactive blocks kept first, overflow noted),
3000 chars per section text (split), 12,000 markdown chars, 150 header, 75 button/option label,
2000 button value, 255 ids, 10 context elements, 25 actions elements, 100 select options.
``safe=True`` renders conservatively (no markdown / table / video / attachment / rich-text blocks):
it is used after Slack rejected a richer render with ``invalid_blocks``.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Optional

from . import catalog as _catalog
from .functions import (EvalError, Evaluator, Scope, call_key, check_results, get_path, join_path,  # noqa: F401
                        pointer_tokens, safe_url, set_path, to_bool, to_text)

MAX_BLOCKS = 50
MAX_MODAL_BLOCKS = 100
MAX_VIEW_TEXT = 24      # modal title / submit / close labels
MAX_SECTION_TEXT = 3000
MAX_HEADER_TEXT = 150
MAX_PLAIN_LABEL = 75
MAX_BUTTON_VALUE = 2000
MAX_ID = 255
MAX_CONTEXT_ELEMENTS = 10
MAX_ACTION_ELEMENTS = 25
MAX_SELECT_OPTIONS = 100
MAX_INLINE_CHOICES = 5  # radio buttons / checkboxes up to this many options, a select beyond
MAX_MARKDOWN_CHARS = 12_000  # cumulative limit of markdown blocks in one message
MAX_OVERFLOW_OPTIONS = 5
MAX_INPUT_LABEL = 2000
MAX_FALLBACK_TEXT = 3000
MAX_DEPTH = 24
MAX_AGENT_CALLS = 10    # pending callAgentFunction requests one render may start
MAX_TABLES = 1          # Slack renders at most one table block per message
MAX_TABLE_ROWS = 100
MAX_TABLE_COLUMNS = 20
MAX_TABLE_CHARS = 10_000

ACTION_PREFIX = "a2ui:"
BUTTON_ACTION = ACTION_PREFIX + "btn:"
OVERFLOW_ACTION = BUTTON_ACTION + "ovf:"   # an overflow menu of borderless buttons (routes like a button)
INPUT_ACTION = ACTION_PREFIX + "in:"
TAB_ACTION = ACTION_PREFIX + "tab:"
MODAL_ACTION = ACTION_PREFIX + "modal:"
MODAL_CALLBACK = ACTION_PREFIX + "modal"
MAX_TAB_BUTTONS = 5     # more tabs than this become a static_select
BLOCK_PREFIX = ACTION_PREFIX + "b:"

# Every icon name of the v1.0 basic catalog, plus a few common snake_case aliases.
_ICONS = {
    "accountCircle": "👤", "add": "➕", "arrowBack": "⬅️", "arrowForward": "➡️", "attachFile": "📎",
    "calendarToday": "📅", "call": "📞", "camera": "📷", "check": "✅", "close": "❌", "delete": "🗑️",
    "download": "⬇️", "edit": "✏️", "event": "📅", "error": "⛔", "fastForward": "⏩", "favorite": "❤️",
    "favoriteOff": "🤍", "folder": "📁", "help": "❓", "home": "🏠", "info": "ℹ️", "locationOn": "📍",
    "lock": "🔒", "lockOpen": "🔓", "mail": "✉️", "menu": "☰", "moreVert": "⋮", "moreHoriz": "⋯",
    "notificationsOff": "🔕", "notifications": "🔔", "pause": "⏸️", "payment": "💳", "person": "👤",
    "phone": "📱", "photo": "🖼️", "play": "▶️", "print": "🖨️", "refresh": "🔄", "rewind": "⏪",
    "search": "🔍", "send": "📨", "settings": "⚙️", "share": "🔗", "shoppingCart": "🛒", "skipNext": "⏭️",
    "skipPrevious": "⏮️", "star": "⭐", "starHalf": "🌗", "starOff": "☆", "stop": "⏹️", "upload": "⬆️",
    "visibility": "👁️", "visibilityOff": "🙈", "volumeDown": "🔉", "volumeMute": "🔈", "volumeOff": "🔇",
    "volumeUp": "🔊", "warning": "⚠️",
    # snake_case / extra aliases agents often use
    "check_circle": "✅", "cancel": "❌", "email": "✉️", "calendar_today": "📅", "calendar": "📅",
    "schedule": "⏰", "alarm": "⏰", "account_circle": "👤", "group": "👥", "favorite_border": "🤍",
    "location_on": "📍", "place": "📍", "attach_file": "📎", "shopping_cart": "🛒", "link": "🔗",
    "remove": "➖", "money": "💰", "attach_money": "💰",
}
_LEGACY_COMPONENTS = {"MultipleChoice"}  # v0.8 names still accepted
_V08_LITERALS = ("literalString", "literalNumber", "literalBoolean", "literalArray")


def _normalize_value(value: Any) -> Any:
    """v0.8 dynamic values in v1.0 form: ``{"literalString": x}`` -> ``x``, ``{"path": p}`` ->
    ``{"@path": p}`` (recursively). ``{"path", "literalString"}`` (a path with a literal default)
    has no v1.0 spelling and is kept; the evaluator still resolves it."""
    if isinstance(value, dict):
        if len(value) == 1:
            key = next(iter(value))
            if key in _V08_LITERALS:
                return _normalize_value(value[key])
            if key == "path" and isinstance(value["path"], str):
                return {"@path": value["path"]}
        return {k: _normalize_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_value(v) for v in value]
    return value


def _normalize_action(action: Any) -> Any:
    """v0.8 ``{name, context: [{key, value}]}`` -> v1.0 ``{event: {name, context: {...}}}``; a
    list-shaped event context and the v0.9 ``functionCall.call`` spelling are fixed too."""
    if not isinstance(action, dict):
        return action
    action = dict(action)
    if "event" not in action and "functionCall" not in action and isinstance(action.get("name"), str) \
            and action["name"]:
        event = {k: v for k, v in action.items() if k in ("name", "context", "userMessage")}
        action = {"event": event}
    event = action.get("event")
    if isinstance(event, dict) and isinstance(event.get("context"), list):
        action["event"] = dict(event, context={str(i["key"]): i.get("value") for i in event["context"]
                                               if isinstance(i, dict) and i.get("key")})
    fc = action.get("functionCall")
    if isinstance(fc, dict) and "@call" not in fc and isinstance(fc.get("call"), str):
        fc = {("@call" if k == "call" else k): v for k, v in fc.items()}
        action["functionCall"] = fc
    return action


def normalize_component(comp: Any) -> Any:
    """One component in canonical A2UI v1.0 shape: ``{"id", "component": "<Type>", ...props}``.

    Accepts the v0.8 nested shape ``{"id", "component": {"<Type>": {...props}}}`` (outer keys such
    as ``weight`` are kept), ``children: {explicitList | template}``, v0.8 actions and literal /
    path values. Canonical input comes back unchanged (equal), so this is safe to apply on every
    read and write."""
    if not isinstance(comp, dict):
        return comp
    out = dict(comp)
    inner = out.get("component")
    if isinstance(inner, dict):  # v0.8 {"Text": {...}}
        kind, props = next(iter(inner.items()), ("", {}))
        outer = {k: v for k, v in out.items() if k not in ("id", "component")}
        props = {k: v for k, v in (props if isinstance(props, dict) else {}).items() if k not in ("id", "component")}
        out = ({"id": comp["id"]} if "id" in comp else {})
        out.update({"component": str(kind or ""), **outer, **props})
    kids = out.get("children")
    if isinstance(kids, dict) and "explicitList" in kids:
        out["children"] = kids["explicitList"]
    elif isinstance(kids, dict) and "template" in kids:
        tpl = kids["template"] if isinstance(kids["template"], dict) else {}
        out["children"] = {"componentId": tpl.get("componentId"), "path": tpl.get("dataBinding") or tpl.get("path")}
    for key, value in list(out.items()):
        if key in ("id", "component", "children"):
            continue
        out[key] = _normalize_value(_normalize_action(value) if key == "action" else value)
    return out


def normalize_components(comps: Any) -> Any:
    """:func:`normalize_component` over a list (or the legacy ``{id: component}`` map)."""
    if isinstance(comps, dict):
        comps = [dict(v, id=k) if isinstance(v, dict) else v for k, v in comps.items()]
    if not isinstance(comps, list):
        return comps
    return [normalize_component(c) for c in comps]


_TEXT_HEADING = {"h1", "h2"}
_TEXT_SUBHEADING = {"h3", "h4", "h5", "h6"}
# Block-level markdown that mrkdwn sections cannot show (lists, quotes, code fences, tables, headings).
_BLOCK_MARKDOWN = re.compile(r"(?m)^\s{0,3}(?:[-*+]\s|\d+[.)]\s|>\s?|```|\|.*\||#{1,6}\s)")
_HEX_COLOR = re.compile(r"^#?[0-9a-fA-F]{6}$")

Block = dict[str, Any]


@dataclass
class Rendered:
    blocks: list[Block]
    text: str
    # block_id -> {"action_id", "path" (absolute JSON pointer), "kind"}
    inputs: dict[str, dict[str, str]] = field(default_factory=dict)
    # action_id -> {"component": id, "scope": base path for relative bindings}
    buttons: dict[str, dict[str, str]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    # A2UI renderer errors ({"code", "message"}), e.g. EXPRESSION_ERROR from a failing binding
    errors: list[dict] = field(default_factory=list)
    # instance id -> {"failures": [ValidationResult], "block_id", "component", "scope"} (validate=True)
    check_failures: dict[str, dict] = field(default_factory=dict)
    # tab bar action_id -> {"inst": Tabs instance id, "index": tab index (None for a select)}
    tabs: dict[str, dict] = field(default_factory=dict)
    # block_ids of inputs that dispatch on change because other components depend on their value
    live: list[str] = field(default_factory=list)
    # modal trigger action_id -> {"modal": Modal component id, "scope", "index"}
    modals: dict[str, dict] = field(default_factory=dict)
    # agent-side functions used by bindings with no answer yet: [{"key", "catalogId", "name", "args"}]
    agent_calls: list[dict] = field(default_factory=list)
    # legacy attachments carrying a colour bar (trailing Cards with a slack.color extension)
    attachments: list[dict] = field(default_factory=list)


# --- data model and dynamic values (see functions.py) -------------------------------

Ctx = Scope  # a render scope: base path for relative bindings + list-template index

# --- text helpers -------------------------------------------------------------------

def esc(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def clip(text: str, limit: int) -> str:
    text = text or ""
    return text if len(text) <= limit else text[: max(limit - 1, 0)].rstrip() + "…"


_MD_LINK = re.compile(r"(?<!!)\[([^\]]+)\]\((https?://[^)\s]+)\)")
_MD_BOLD = re.compile(r"\*\*(.+?)\*\*|__(.+?)__")
_MD_STRIKE = re.compile(r"~~(.+?)~~")
_MD_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$")
_MD_BULLET = re.compile(r"^(\s*)[-*+]\s+")


def md_to_mrkdwn(text: str) -> str:
    """Simple markdown (what A2UI Text allows) -> Slack mrkdwn, escaping &<> first."""
    out = []
    for line in esc(text or "").split("\n"):
        m = _MD_HEADING.match(line)
        if m:
            line = f"*{m.group(2)}*"
        line = _MD_BULLET.sub(lambda mm: mm.group(1) + "• ", line)
        out.append(line)
    text = "\n".join(out)
    text = _MD_LINK.sub(lambda m: f"<{m.group(2)}|{m.group(1)}>", text)
    text = _MD_BOLD.sub(lambda m: "\x00" + (m.group(1) or m.group(2)) + "\x00", text)
    text = re.sub(r"(?<![\w*])\*(?!\s)([^*\n]+?)(?<!\s)\*(?![\w*])", r"_\1_", text)  # *it* -> _it_
    text = text.replace("\x00", "*")
    return _MD_STRIKE.sub(r"~\1~", text)


def plain(text: str) -> str:
    """Markdown stripped to plain text (labels, header, fallback)."""
    text = _MD_LINK.sub(r"\1", text or "")
    text = _MD_BOLD.sub(lambda m: m.group(1) or m.group(2), text)
    text = re.sub(r"^\s{0,3}#{1,6}\s+", "", text, flags=re.M)
    return text.replace("`", "").strip()


def _pt(text: str, limit: int = MAX_PLAIN_LABEL) -> dict:
    return {"type": "plain_text", "text": clip(plain(text) or " ", limit), "emoji": True}


def _section(mrkdwn: str) -> list[Block]:
    """One or more section blocks (split on lines so none exceeds 3000 chars)."""
    mrkdwn = mrkdwn.strip() or " "
    chunks, cur = [], ""
    for line in mrkdwn.split("\n"):
        while len(line) > MAX_SECTION_TEXT:
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.append(line[:MAX_SECTION_TEXT])
            line = line[MAX_SECTION_TEXT:]
        if len(cur) + len(line) + 1 > MAX_SECTION_TEXT:
            chunks.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur:
        chunks.append(cur)
    return [{"type": "section", "text": {"type": "mrkdwn", "text": c}} for c in chunks]


def _short_id(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:10]


def _safe_id(prefix: str, raw: str) -> str:
    candidate = prefix + raw
    return candidate if len(candidate) <= MAX_ID else prefix + _short_id(raw)


# --- renderer -----------------------------------------------------------------------

class _Renderer:
    def __init__(self, surface: dict, interactive: bool, mode: str = "message", safe: bool = False,
                 validate: bool = False):
        self.surface_id = str(surface.get("surfaceId") or "surface")
        # Canonical v1.0 shape for every consumer (records from older versions may hold v0.8 shapes).
        comps = normalize_components(surface.get("components") or [])
        self.components: dict[str, dict] = {}
        for comp in comps if isinstance(comps, list) else []:
            if isinstance(comp, dict) and comp.get("id") is not None:
                self.components[str(comp["id"])] = comp
        self.model = surface.get("dataModel") if isinstance(surface.get("dataModel"), dict) else {}
        # A surface without a catalogId renders against the basic catalog (lenient; see README).
        self.catalog_id = str(surface.get("catalogId") or _catalog.BASIC_CATALOG_ID)
        self.agent_values = surface.get("agentValues") if isinstance(surface.get("agentValues"), dict) else {}
        self.agent_calls: list[dict] = []
        self.ev = Evaluator(self.model, catalog_id=self.catalog_id, agent=self._agent_value)
        self.interactive = interactive
        self.mode = mode          # "message" or "modal" (views cannot use every message block)
        self.safe = safe          # conservative output (retry after Slack rejected rich blocks)
        self._tables = 0
        self._md_chars = 0        # markdown block characters used (Slack caps them per message)
        self._in_attachment = 0   # > 0 while rendering a colour Card (attachment content)
        self.attachments: list[dict] = []
        ui = surface.get("ui") if isinstance(surface.get("ui"), dict) else {}
        self.ui = ui
        self.validate = validate        # evaluate @checks of every rendered component (button press)
        self.check_errors = ui.get("checkErrors") if isinstance(ui.get("checkErrors"), dict) else {}
        self.check_failures: dict[str, dict] = {}
        self.tabs: dict[str, dict] = {}
        self.modals: dict[str, dict] = {}
        self.skip_button: Optional[tuple[str, str]] = None   # (component, scope) shown as the modal submit
        self._input_blocks: dict[str, tuple[Block, str]] = {}
        self._live_insts: set[str] = set()
        self.live: list[str] = []
        self.blocks: list[Block] = []
        self.inputs: dict[str, dict[str, str]] = {}
        self.buttons: dict[str, dict[str, str]] = {}
        self.warnings: list[str] = []
        self.fallback: list[str] = []
        self._ids: set[str] = set()

    # ids ---------------------------------------------------------------------------
    def _uid(self, base: str) -> str:
        uid, n = base, 1
        while uid in self._ids:
            n += 1
            suffix = f"~{n}"
            uid = base[: MAX_ID - len(suffix)] + suffix
        self._ids.add(uid)
        return uid

    def _inst(self, comp_id: str, ctx: Ctx) -> str:
        return comp_id if ctx.index is None else f"{comp_id}@{ctx.path}"

    # entry -------------------------------------------------------------------------
    def run(self) -> Rendered:
        root = "root" if "root" in self.components else next(iter(self.components), None)
        if root is None:
            self.blocks = [{"type": "context", "elements": [{"type": "mrkdwn", "text": "_(empty)_"}]}]
            self.fallback.append("(empty)")
        else:
            if root != "root":
                self.warnings.append("no 'root' component; rendered the first component instead")
            self.node(root, Ctx(), 0, set())
        self._mark_live()
        self._finalize_attachments()
        self._merge_actions()
        self._enforce_limits()
        if not self.blocks and not self.attachments:
            self.blocks = [{"type": "context", "elements": [{"type": "mrkdwn", "text": "_(empty)_"}]}]
        joined = " · ".join(" ".join(x.split()) for x in self.fallback if x and x.strip())
        text = clip(joined or "A2UI card", MAX_FALLBACK_TEXT)
        return Rendered(self.blocks, text, self.inputs, self.buttons, self.warnings, list(self.ev.errors),
                        check_failures=self.check_failures, tabs=self.tabs, live=self.live, modals=self.modals,
                        agent_calls=self.agent_calls, attachments=self.attachments)

    def children_of(self, comp: dict, ctx: Ctx) -> list[tuple[str, Ctx]]:
        kids = comp.get("children")
        if isinstance(kids, dict) and "explicitList" in kids:  # v0.8
            kids = kids["explicitList"]
        if isinstance(kids, dict) and "template" in kids:  # v0.8 template
            tpl = kids["template"] or {}
            kids = {"componentId": tpl.get("componentId"), "path": tpl.get("dataBinding")}
        if isinstance(kids, list):
            return [(str(k), ctx) for k in kids if isinstance(k, (str, int))]
        if isinstance(kids, dict) and kids.get("componentId"):
            base = join_path(ctx.path, str(kids.get("path") or ""))
            items = get_path(self.model, base)
            out = []
            if isinstance(items, list):
                for i in range(len(items)):
                    out.append((str(kids["componentId"]), ctx.child(f"{base.rstrip('/')}/{i}", i)))
            elif isinstance(items, dict):
                for i, key in enumerate(items):
                    out.append((str(kids["componentId"]), ctx.child(f"{base.rstrip('/')}/{key}", i)))
            return out
        child = comp.get("child")
        return [(str(child), ctx)] if child is not None else []

    def node(self, comp_id: str, ctx: Ctx, depth: int, stack: set) -> None:
        comp = self.components.get(comp_id)
        key = (comp_id, ctx.path)
        if comp is None:
            self.warnings.append(f"missing component {comp_id!r}")
            self._context(f"⚠️ missing component `{esc(comp_id)}`")
            return
        if depth > MAX_DEPTH or key in stack:
            self.warnings.append(f"cycle or depth limit at {comp_id!r}")
            return
        stack = stack | {key}
        kind = str(comp.get("component") or "")  # already canonical (normalize_components in __init__)
        handler = self._handler(comp, kind, comp_id)
        if handler is None:
            self.warnings.append(f"unsupported component {kind!r} ({comp_id})")
            self._context(f"⚠️ unsupported component: `{esc(kind or '?')}` ({esc(comp_id)})")
            return
        try:
            handler(comp_id, comp, ctx, depth, stack)
        except Exception as exc:  # degrade, never raise
            self.warnings.append(f"{kind} {comp_id}: {type(exc).__name__}: {exc}")
            self._context(f"⚠️ `{esc(comp_id)}` failed to render")

    def _handler(self, comp: dict, kind: str, comp_id: str):
        """Resolve the component type through its catalog (``@catalogId``, else the surface default).

        Unknown catalogs degrade gracefully: a type the basic catalog also defines renders with the
        basic mapping (the validator reports ``CATALOG_NOT_FOUND`` to the agent)."""
        cat_id = str(comp.get("@catalogId") or self.catalog_id)
        cat = _catalog.DEFAULT_CATALOGS.get(cat_id)
        if cat is not None and kind in cat.components:
            prefix = "s_" if cat_id == _catalog.SLACK_CATALOG_ID else "c_"
            return getattr(self, prefix + kind, None)
        if kind in _LEGACY_COMPONENTS:
            return getattr(self, "c_" + kind, None)
        if cat is None and kind in _catalog.BASIC.components:
            self.warnings.append(f"{comp_id}: unknown catalog {cat_id}; rendered as basic {kind}")
            return getattr(self, "c_" + kind, None)
        return None

    def _context(self, mrkdwn: str) -> None:
        self.blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": clip(mrkdwn, MAX_SECTION_TEXT)}]})

    def _str(self, value: Any, ctx: Ctx) -> str:
        return to_text(self.ev.resolve(value, ctx))

    def _agent_value(self, catalog_id: str, name: str, args: dict) -> tuple[bool, Any]:
        """Agent-side function in a binding: the cached ``agentFunctionResponse`` value, or a pending
        call (shown as "…") that the caller sends as ``callAgentFunction``."""
        key = call_key(catalog_id, name, args)
        if key in self.agent_values:
            return True, (self.agent_values[key] or {}).get("value")
        if key not in {c["key"] for c in self.agent_calls} and len(self.agent_calls) < MAX_AGENT_CALLS:
            self.agent_calls.append({"key": key, "catalogId": catalog_id, "name": name, "args": args})
        return False, "…"

    def _own(self, value: Any, ctx: Ctx) -> Any:
        """Resolve an input's own value binding without counting it as a dependency: an input
        reading its own path must not make itself "live"."""
        before = set(self.ev.reads)
        out = self.ev.resolve(value, ctx)
        if isinstance(value, dict) and isinstance(value.get("@path"), str):
            own = join_path(ctx.path, value["@path"])
            self.ev.reads = before | (self.ev.reads - {own})
        return out

    def _a11y(self, comp: dict, ctx: Ctx) -> dict:
        """``@accessibility`` resolved: ``label`` / ``description`` strings and ``hidden``."""
        raw = comp.get("@accessibility")
        if not isinstance(raw, dict):
            return {"label": "", "description": "", "hidden": False}
        return {"label": plain(self._str(raw.get("label"), ctx)) if raw.get("label") is not None else "",
                "description": plain(self._str(raw.get("description"), ctx)) if raw.get("description") is not None else "",
                "hidden": to_bool(self.ev.resolve(raw.get("hidden"), ctx)) if raw.get("hidden") is not None else False}

    def _fallback(self, comp: dict, ctx: Ctx, text: str) -> None:
        """Add *text* to the notification / screen-reader fallback, honouring ``@accessibility``."""
        a11y = self._a11y(comp, ctx)
        if not a11y["hidden"]:
            self.fallback.append(a11y["label"] or text)

    # layout ------------------------------------------------------------------------
    def _flatten(self, comp: dict, ctx: Ctx, depth: int, stack: set) -> None:
        for kid, kctx in self.children_of(comp, ctx):
            self.node(kid, kctx, depth + 1, stack)

    def c_Column(self, cid, comp, ctx, depth, stack):
        self._flatten(comp, ctx, depth, stack)

    def c_Card(self, cid, comp, ctx, depth, stack):
        color = str(self._ext(comp).get("color") or "")
        if color and _HEX_COLOR.match(color) and self.mode == "message" and not self.safe and not self._in_attachment:
            # A Card with a colour (``@metadata.extensions.slack.color``) becomes a legacy attachment
            # with a colour bar, when it sits at the end of the message (see _finalize_attachments).
            self.blocks.append({"type": "_attach_start", "color": color if color.startswith("#") else "#" + color})
            self._in_attachment += 1
            try:
                self._flatten(comp, ctx, depth, stack)
            finally:
                self._in_attachment -= 1
            self.blocks.append({"type": "_attach_end"})
            return
        if depth > 0 and self.blocks and self.blocks[-1].get("type") != "divider":
            self.blocks.append({"type": "divider"})
        self._flatten(comp, ctx, depth, stack)

    def _ext(self, comp: dict) -> dict:
        """This renderer's component extension: ``@metadata.extensions.slack`` (A2UI v1.0 Extensions)."""
        meta = comp.get("@metadata")
        ext = ((meta or {}).get("extensions") or {}).get("slack") if isinstance(meta, dict) else None
        return ext if isinstance(ext, dict) else {}

    def c_List(self, cid, comp, ctx, depth, stack):
        if comp.get("direction") == "horizontal":
            return self.c_Row(cid, comp, ctx, depth, stack)
        self._flatten(comp, ctx, depth, stack)

    def c_Row(self, cid, comp, ctx, depth, stack):
        kids = self.children_of(comp, ctx)
        kinds = [str((self.components.get(k) or {}).get("component") or "") for k, _ in kids]
        if kids and all(k == "Button" for k in kinds):
            for kid, kctx in kids:
                self.node(kid, kctx, depth + 1, stack)
            return
        if len(kids) >= 2 and all(k == "Image" for k in kinds) and \
                any(self.components[k].get("variant") not in ("icon", "avatar") for k, _ in kids):
            # Image gallery: one full-size image block per picture, titled with its description.
            for kid, kctx in kids:
                c = self.components[kid]
                url = self._str(c.get("url"), kctx)
                a11y = self._a11y(c, kctx)
                desc = plain(self._str(c.get("description"), kctx))
                if not url.startswith(("http://", "https://")):
                    self._context(f"🖼️ {esc(desc or 'image')}")
                    continue
                block: Block = {"type": "image", "image_url": clip(url, 3000),
                                "alt_text": clip(a11y["label"] or a11y["description"] or desc or "image", 2000)}
                if desc:
                    block["title"] = _pt(desc, 2000)
                self.blocks.append(block)
            return
        if kids and len(kids) <= MAX_CONTEXT_ELEMENTS and all(k in ("Text", "Icon", "Image") for k in kinds) \
                and any(k != "Text" for k in kinds):
            elements, texts = [], []
            for kid, kctx in kids:
                c = self.components[kid]
                if c["component"] == "Image":
                    url = self._str(c.get("url"), kctx)
                    if url.startswith(("http://", "https://")):
                        elements.append({"type": "image", "image_url": url,
                                         "alt_text": clip(self._str(c.get("description"), kctx) or "image", 2000)})
                elif c["component"] == "Icon":
                    elements.append({"type": "mrkdwn", "text": self._icon(c, kctx)})
                else:
                    t = self._str(c.get("text"), kctx)
                    texts.append(plain(t))
                    elements.append({"type": "mrkdwn", "text": clip(md_to_mrkdwn(t), MAX_SECTION_TEXT)})
            # Icon + one body Text reads better as a section than as small context text.
            captions = [k for k, _ in kids if self.components[k].get("variant") == "caption"]
            if len(texts) == 1 and not captions and all(e["type"] == "mrkdwn" for e in elements):
                self.blocks.extend(_section(" ".join(e["text"] for e in elements)))
            else:
                self.blocks.append({"type": "context", "elements": elements or [{"type": "mrkdwn", "text": " "}]})
            self.fallback.extend(texts)
            return
        if kids and 2 <= len(kids) <= 10 and all(k == "Text" for k in kinds):
            fields = []
            for kid, kctx in kids:
                t = self._str(self.components[kid].get("text"), kctx)
                self.fallback.append(plain(t))
                fields.append({"type": "mrkdwn", "text": clip(md_to_mrkdwn(t) or " ", 2000)})
            self.blocks.append({"type": "section", "fields": fields})
            return
        for kid, kctx in kids:
            self.node(kid, kctx, depth + 1, stack)

    def c_Tabs(self, cid, comp, ctx, depth, stack):
        """A tab bar (buttons, or a select for many tabs) and only the active tab's content.

        The active tab lives in the surface's UI state (``ui.tabs[instance]``) and switching is a
        local re-render (``chat.update``) with no agent round-trip."""
        tabs = [t for t in comp.get("tabs") or [] if isinstance(t, dict)]
        if not tabs:
            return
        inst = self._inst(cid, ctx)
        try:
            active = int((self.ui.get("tabs") or {}).get(inst, 0))
        except (TypeError, ValueError):
            active = 0
        active = min(max(active, 0), len(tabs) - 1)
        titles = [plain(self._str(t.get("title"), ctx)) or f"Tab {i + 1}" for i, t in enumerate(tabs)]
        self.fallback.append(titles[active])
        if self.interactive and len(tabs) > 1:
            block_id = self._uid(_safe_id(BLOCK_PREFIX + "tabs:", inst))
            if len(tabs) <= MAX_TAB_BUTTONS:
                elements = []
                for i, title in enumerate(titles):
                    aid = self._uid(_safe_id(TAB_ACTION, f"{inst}:{i}"))
                    btn: Block = {"type": "button", "action_id": aid, "value": str(i),
                                  "text": _pt(("● " if i == active else "") + title)}
                    if i == active:
                        btn["style"] = "primary"
                    elements.append(btn)
                    self.tabs[aid] = {"inst": inst, "index": i}
            else:
                aid = self._uid(_safe_id(TAB_ACTION, inst))
                options = [{"text": _pt(t), "value": str(i)} for i, t in enumerate(titles[:MAX_SELECT_OPTIONS])]
                elements = [{"type": "static_select", "action_id": aid, "options": options,
                             "initial_option": options[min(active, len(options) - 1)], "placeholder": _pt("Tab")}]
                self.tabs[aid] = {"inst": inst, "index": None}
            self.blocks.append({"type": "actions", "block_id": block_id, "elements": elements})
        elif len(tabs) > 1:
            bar = " · ".join(f"*{esc(t)}*" if i == active else esc(t) for i, t in enumerate(titles))
            self.blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": clip(bar, MAX_SECTION_TEXT)}]})
        child = tabs[active].get("child")
        if child is not None:
            self.node(str(child), ctx, depth + 1, stack)

    def c_Modal(self, cid, comp, ctx, depth, stack):
        """Modal: the trigger renders in the card and opens a real Slack modal (``views.open``)
        holding the content. Inside a modal, a nested Modal's content is shown inline."""
        content = comp.get("content")
        if self.mode == "modal":
            if content is not None:
                self.blocks.append({"type": "divider"})
                self.node(str(content), ctx, depth + 1, stack)
            return
        trigger = self.components.get(str(comp.get("trigger")))
        a11y = self._a11y(comp, ctx)
        if not self.interactive:
            if trigger is not None and trigger.get("component") != "Button":
                self.node(str(comp["trigger"]), ctx, depth + 1, stack)
            return
        inst = self._inst(cid, ctx)
        if trigger is not None and trigger.get("component") == "Button":
            label = plain(self._label_of(trigger, ctx)) or a11y["label"] or "Open"
            variant = trigger.get("variant")
        else:
            if trigger is not None:
                self.node(str(comp["trigger"]), ctx, depth + 1, stack)
            label, variant = a11y["label"] or "Open", None
        aid = self._uid(_safe_id(MODAL_ACTION, inst))
        button: Block = {"type": "button", "action_id": aid, "text": _pt(label),
                         "value": json.dumps({"m": cid, "p": ctx.path, "i": ctx.index}, separators=(",", ":"))}
        if variant == "primary":
            button["style"] = "primary"
        if a11y["label"]:
            button["accessibility_label"] = clip(a11y["label"], MAX_PLAIN_LABEL)
        self.modals[aid] = {"modal": cid, "scope": ctx.path, "index": ctx.index}
        self.fallback.append(f"[{label}]")
        self.blocks.append({"type": "actions", "elements": [button], "_merge": True})

    def c_Divider(self, cid, comp, ctx, depth, stack):
        if comp.get("axis") != "vertical":
            self.blocks.append({"type": "divider"})

    # content -----------------------------------------------------------------------
    def c_Text(self, cid, comp, ctx, depth, stack):
        raw = self._str(comp.get("text"), ctx)
        hint = str(comp.get("variant") or comp.get("usageHint") or "body")
        heading = _MD_HEADING.match(raw) if "\n" not in raw.strip() else None
        self._fallback(comp, ctx, plain(raw))
        if hint in _TEXT_HEADING or (heading and len(heading.group(1)) <= 2):
            self.blocks.append({"type": "header", "text": _pt(raw, MAX_HEADER_TEXT)})
        elif hint in _TEXT_SUBHEADING or heading:
            self.blocks.extend(_section(f"*{esc(plain(raw))}*"))
        elif hint == "caption":
            self.blocks.append({"type": "context", "elements": [
                {"type": "mrkdwn", "text": clip(md_to_mrkdwn(raw) or " ", MAX_SECTION_TEXT)}]})
        elif (self.mode == "message" and not self.safe and not self._in_attachment and "\n" in raw.strip()
              and _BLOCK_MARKDOWN.search(raw) and self._md_chars + len(raw) <= MAX_MARKDOWN_CHARS):
            # Lists, quotes, code fences, tables: Slack's markdown block renders them natively.
            self._md_chars += len(raw)
            self.blocks.append({"type": "markdown", "text": raw})
        else:
            self.blocks.extend(_section(md_to_mrkdwn(raw)))

    def _icon(self, comp: dict, ctx: Ctx) -> str:
        name = self._str(comp.get("name"), ctx)
        return _ICONS.get(name) or (f":{name}:" if re.fullmatch(r"[a-z0-9_+\-]+", name or "") else "•")

    def c_Icon(self, cid, comp, ctx, depth, stack):
        self.blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": self._icon(comp, ctx)}]})

    def c_Image(self, cid, comp, ctx, depth, stack):
        url = self._str(comp.get("url"), ctx)
        a11y = self._a11y(comp, ctx)
        alt = clip(a11y["label"] or a11y["description"] or self._str(comp.get("description"), ctx) or "image", 2000)
        if not url.startswith(("http://", "https://")):
            self._context(f"🖼️ {esc(alt)}")
            return
        if comp.get("variant") in ("icon", "avatar"):
            self.blocks.append({"type": "context", "elements": [{"type": "image", "image_url": url, "alt_text": alt}]})
        else:
            self.blocks.append({"type": "image", "image_url": clip(url, 3000), "alt_text": alt})

    def c_Video(self, cid, comp, ctx, depth, stack):
        """A native ``video`` block when the agent marks the URL embeddable
        (``@metadata.extensions.slack.embed: true``) and gives a ``posterUrl``; Slack only accepts
        video blocks for URLs on the app's unfurl domains, so the default is a link with the poster
        as a thumbnail."""
        url = self._str(comp.get("url"), ctx)
        poster = self._str(comp.get("posterUrl"), ctx)
        a11y = self._a11y(comp, ctx)
        title = a11y["label"] or a11y["description"] or "Video"
        https = url.startswith("https://")
        if https and poster.startswith("https://") and self._ext(comp).get("embed") is True and not self.safe:
            self.blocks.append({"type": "video", "video_url": clip(url, 3000), "thumbnail_url": clip(poster, 3000),
                                "alt_text": clip(title, 2000), "title": _pt(title, 199), "title_url": clip(url, 3000)})
            return
        text = f"🎬 <{url}|{esc(title if title != 'Video' else 'Open video')}>" if url.startswith("http") else "🎬 Video"
        if poster.startswith(("http://", "https://")):
            self.blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": text},
                                "accessory": {"type": "image", "image_url": clip(poster, 3000), "alt_text": clip(title, 2000)}})
        else:
            self.blocks.extend(_section(text))

    def c_AudioPlayer(self, cid, comp, ctx, depth, stack):
        url = self._str(comp.get("url"), ctx)
        label = esc(self._str(comp.get("description"), ctx) or "Open audio")
        self.blocks.extend(_section(f"🔊 <{url}|{label}>" if url.startswith("http") else f"🔊 {label}"))

    # interactive -------------------------------------------------------------------
    def _label_of(self, comp: dict, ctx: Ctx) -> str:
        if comp.get("label") is not None:
            return self._str(comp.get("label"), ctx)
        child = self.components.get(str(comp.get("child")))
        if child:
            kind = child.get("component")
            if kind == "Text":
                return self._str(child.get("text"), ctx)
            if kind == "Icon":
                return self._icon(child, ctx)
            if kind in ("Row", "Column"):
                return " ".join(self._label_of({"child": k}, kctx) for k, kctx in self.children_of(child, ctx))
        return str(comp.get("id") or "button")

    def c_Button(self, cid, comp, ctx, depth, stack):
        label = plain(self._label_of(comp, ctx)) or cid
        a11y = self._a11y(comp, ctx)
        if not a11y["hidden"]:
            self.fallback.append(f"[{a11y['label'] or label}]")
        if not self.interactive or self.skip_button == (cid, ctx.path):
            return
        action = comp.get("action") or {}
        inst = self._inst(cid, ctx)
        action_id = self._uid(_safe_id(BUTTON_ACTION, inst))
        button: Block = {"type": "button", "action_id": action_id, "text": _pt(label)}
        if a11y["label"]:
            button["accessibility_label"] = clip(a11y["label"], MAX_PLAIN_LABEL)
        call = action.get("functionCall") if isinstance(action, dict) else None
        if isinstance(call, dict) and (call.get("@call") or call.get("call")) == "openUrl":
            url = safe_url(self._str((call.get("args") or {}).get("url"), ctx))
            if url and url.startswith(("http://", "https://")):
                button["url"] = clip(url, 3000)
        value = json.dumps({"c": cid, "p": ctx.path}, ensure_ascii=False, separators=(",", ":"))
        button["value"] = value if len(value) <= MAX_BUTTON_VALUE else json.dumps({"c": cid})[:MAX_BUTTON_VALUE]
        style = comp.get("variant") or comp.get("style")
        if style == "primary" or comp.get("primary") is True:
            button["style"] = "primary"
        elif style == "danger":
            button["style"] = "danger"
        elif style == "borderless":
            button["_borderless"] = True  # may collapse into an overflow menu (see _merge_list)
        self.buttons[action_id] = {"component": cid, "scope": ctx.path}
        self.blocks.append({"type": "actions", "elements": [button], "_merge": True})
        self._rpc_status(inst)
        self._checks(comp, ctx, inst, None)

    def _checks(self, comp: dict, ctx: Ctx, inst: str, block_id: Optional[str]) -> None:
        """``@checks`` of a rendered component: evaluate them (when validating a press) and show the
        failures recorded by the last press as a context line right under the component."""
        checks = comp.get("@checks")
        if not isinstance(checks, list) or not checks:
            return
        if self.validate:
            failures = check_results(checks, self.ev, ctx)
            if failures:
                self.check_failures[inst] = {"failures": failures, "block_id": block_id,
                                             "component": str(comp.get("id")), "scope": ctx.path,
                                             "path": self._value_path(comp, ctx) if block_id else None}
        shown = (self.check_errors or {}).get(inst)
        if shown:
            self._live_insts.add(inst)  # re-validate while the user fixes it
            icon = {"warning": "⚠️", "info": "ℹ️"}
            text = "\n".join(f"{icon.get(f.get('severity'), '❗')} {esc(str(f.get('message') or 'Invalid value'))}"
                             for f in shown)
            self.blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": clip(text, MAX_SECTION_TEXT)}]})

    def _rpc_status(self, inst: str) -> None:
        """Under a button whose action is an agent function: waiting / answered / failed."""
        st = (self.ui.get("rpcStatus") or {}).get(inst)
        if not isinstance(st, dict):
            return
        name = esc(str(st.get("name") or "function"))
        if st.get("state") == "pending":
            text = f"⏳ Waiting for the agent: `{name}`…"
        elif st.get("state") == "error":
            err = st.get("error") or {}
            text = f"⚠️ `{name}` failed: {esc(str(err.get('message') or err.get('code') or 'error'))}"
        else:
            text = f"↩️ `{name}` → {esc(clip(to_text(st.get('value')), 1500))}"
        self.blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": clip(text, MAX_SECTION_TEXT)}]})

    def _value_path(self, comp: dict, ctx: Ctx, key: str = "value") -> Optional[str]:
        val = comp.get(key)
        if isinstance(val, dict) and isinstance(val.get("@path"), str):
            return join_path(ctx.path, val["@path"])
        if isinstance(val, dict) and isinstance(val.get("path"), str):
            return join_path(ctx.path, val["path"])
        return None

    def _input(self, cid: str, comp: dict, ctx: Ctx, label: str, element: Block, kind: str,
               path_key: str = "value", optional: bool = True, readonly_text: str = "") -> None:
        if not self.interactive:
            self.blocks.extend(_section(f"*{esc(plain(label))}*\n{esc(readonly_text) or '—'}"))
            return
        inst = self._inst(cid, ctx)
        block_id = self._uid(_safe_id(BLOCK_PREFIX, inst))
        element["action_id"] = _safe_id(INPUT_ACTION, inst)
        a11y = self._a11y(comp, ctx)
        block: Block = {"type": "input", "block_id": block_id, "optional": optional,
                        "label": _pt(label or a11y["label"] or cid, MAX_INPUT_LABEL), "element": element}
        if a11y["description"]:
            block["hint"] = _pt(a11y["description"], MAX_INPUT_LABEL)
        self.blocks.append(block)
        self._input_blocks[block_id] = (block, inst)
        path = self._value_path(comp, ctx, path_key)
        if path:
            self.inputs[block_id] = {"action_id": element["action_id"], "path": path, "kind": kind}
        self._checks(comp, ctx, inst, block_id)

    def c_TextField(self, cid, comp, ctx, depth, stack):
        label = self._str(comp.get("label"), ctx) or cid
        value = self._own(comp.get("value", comp.get("text")), ctx)
        variant = comp.get("variant") or comp.get("textFieldType") or "shortText"
        self.fallback.append(plain(label))
        input_type = str(self._ext(comp).get("inputType") or "")
        calls = {str((r.get("condition") or {}).get("@call")) for r in comp.get("@checks") or []
                 if isinstance(r, dict) and isinstance(r.get("condition"), dict)}
        patterns = [str(((r.get("condition") or {}).get("args") or {}).get("pattern") or "")
                    for r in comp.get("@checks") or [] if isinstance(r, dict) and isinstance(r.get("condition"), dict)
                    and r["condition"].get("@call") == "regex"]
        if variant == "number":
            el: Block = {"type": "number_input", "is_decimal_allowed": True}
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                el["initial_value"] = str(value)
            kind = "number"
        elif input_type == "rich_text" and variant in ("shortText", "longText") and not self.safe:
            el = {"type": "rich_text_input"}
            if value not in (None, ""):
                el["initial_value"] = {"type": "rich_text", "elements": [{"type": "rich_text_section", "elements": [
                    {"type": "text", "text": clip(to_text(value), 3000)}]}]}
            kind = "rich_text"
        elif variant == "shortText" and (input_type in ("email", "url") or "email" in calls
                                         or any(p.lstrip("^").startswith("https?") for p in patterns)):
            # Slack's typed inputs: the email / URL keyboard, Slack's own format hint.
            is_email = input_type == "email" or (input_type != "url" and "email" in calls)
            el = {"type": "email_text_input" if is_email else "url_text_input"}
            if value not in (None, ""):
                el["initial_value"] = clip(to_text(value), 3000)
            kind = "text"
        else:
            el = {"type": "plain_text_input", "multiline": variant == "longText"}
            if value not in (None, ""):
                el["initial_value"] = clip(to_text(value), 3000)
            kind = "text"
        ph = self._str(comp.get("placeholder"), ctx)
        if ph:
            el["placeholder"] = _pt(ph, 150)
        if variant == "obscured":
            label = f"{label} (not masked in Slack)"
        self._input(cid, comp, ctx, label, el, kind, path_key="value" if "value" in comp else "text",
                    readonly_text=to_text(value) if variant != "obscured" else "••••")

    def c_CheckBox(self, cid, comp, ctx, depth, stack):
        label = self._str(comp.get("label"), ctx) or cid
        checked = to_bool(self._own(comp.get("value"), ctx))
        option = {"text": _pt(label), "value": "true"}
        el: Block = {"type": "checkboxes", "options": [option]}
        if checked:
            el["initial_options"] = [option]
        self.fallback.append(("☑ " if checked else "☐ ") + plain(label))
        if not self.interactive:
            self.blocks.extend(_section(("☑️ " if checked else "⬜ ") + esc(plain(label))))
            return
        # An actions block, not an input block: an input would print the label twice (block label +
        # option). Toggling then sends a block_action, which the plugin acks and ignores; the value
        # still arrives in state.values with the next button press.
        inst = self._inst(cid, ctx)
        block_id = self._uid(_safe_id(BLOCK_PREFIX, inst))
        el["action_id"] = _safe_id(INPUT_ACTION, inst)
        self.blocks.append({"type": "actions", "block_id": block_id, "elements": [el]})
        self._input_blocks[block_id] = (self.blocks[-1], inst)
        path = self._value_path(comp, ctx)
        if path:
            self.inputs[block_id] = {"action_id": el["action_id"], "path": path, "kind": "bool"}
        self._checks(comp, ctx, inst, block_id)

    def c_ChoicePicker(self, cid, comp, ctx, depth, stack):
        label = self._str(comp.get("label") or comp.get("description"), ctx) or "Choose"
        multi = comp.get("variant") == "multipleSelection" or (
            isinstance(comp.get("maxAllowedSelections"), int) and comp["maxAllowedSelections"] != 1)
        selected = self._own(comp.get("value", comp.get("selections")), ctx)
        selected = [to_text(s) for s in selected] if isinstance(selected, list) else (
            [to_text(selected)] if selected not in (None, "") else [])
        options, seen = [], set()
        for opt in (comp.get("options") or [])[:MAX_SELECT_OPTIONS]:
            if not isinstance(opt, dict):
                continue
            value = clip(to_text(opt.get("value")), 150)
            if value in seen:
                continue
            seen.add(value)
            options.append({"text": _pt(self._str(opt.get("label"), ctx) or value), "value": value or " "})
        if not options:
            self._context(f"⚠️ `{esc(cid)}`: no options")
            return
        initial = [o for o in options if o["value"] in selected]
        self.fallback.append(plain(label))
        if not self.interactive:
            chosen = ", ".join(o["text"]["text"] for o in initial) or "—"
            self.blocks.extend(_section(f"*{esc(plain(label))}*\n{esc(chosen)}"))
            return
        inline = len(options) <= MAX_INLINE_CHOICES and comp.get("displayStyle") != "chips" and not comp.get("filterable")
        if multi:
            el: Block = {"type": "checkboxes" if inline else "multi_static_select", "options": options}
            if not inline:
                el["placeholder"] = _pt("Select…")
            if initial:
                el["initial_options"] = initial
            kind = "multi"
        else:
            el = {"type": "radio_buttons" if inline else "static_select", "options": options}
            if not inline:
                el["placeholder"] = _pt("Select…")
            if initial:
                el["initial_option"] = initial[0]
            kind = "single"
        self._input(cid, comp, ctx, label, el, kind, path_key="value" if "value" in comp else "selections")

    c_MultipleChoice = c_ChoicePicker  # v0.8 name

    def c_Slider(self, cid, comp, ctx, depth, stack):
        label = self._str(comp.get("label"), ctx) or cid
        value = self._own(comp.get("value"), ctx)
        el: Block = {"type": "number_input", "is_decimal_allowed": True}
        for key, slack in (("min", "min_value"), ("max", "max_value"), ("minValue", "min_value"), ("maxValue", "max_value")):
            if isinstance(comp.get(key), (int, float)):
                el[slack] = str(comp[key])
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            el["initial_value"] = str(value)
        rng = f" ({el.get('min_value', '')}–{el.get('max_value', '')})" if "max_value" in el else ""
        self.fallback.append(plain(label))
        self._input(cid, comp, ctx, label + rng, el, "number", readonly_text=to_text(value))

    def c_DateTimeInput(self, cid, comp, ctx, depth, stack):
        label = self._str(comp.get("label"), ctx) or "Date/time"
        value = to_text(self._own(comp.get("value"), ctx))
        date, time_ = comp.get("enableDate", True) is not False, comp.get("enableTime") is True
        el: Block
        if date and time_:
            el, kind = {"type": "datetimepicker"}, "datetime"
        elif time_:
            el, kind = {"type": "timepicker"}, "time"
            if re.fullmatch(r"\d{2}:\d{2}", value[:5] if value else ""):
                el["initial_time"] = value[:5]
        else:
            el, kind = {"type": "datepicker"}, "date"
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value[:10] if value else ""):
                el["initial_date"] = value[:10]
        self.fallback.append(plain(label))
        self._input(cid, comp, ctx, label, el, kind, readonly_text=value)

    # Slack catalog --------------------------------------------------------------------
    def s_Table(self, cid, comp, ctx, depth, stack):
        """Slack catalog ``Table`` -> one native ``table`` block (header row + data rows)."""
        columns = [c for c in comp.get("columns") or [] if isinstance(c, dict)][:MAX_TABLE_COLUMNS]
        rows = self.ev.resolve(comp.get("rows"), ctx)
        rows = rows if isinstance(rows, list) else []
        header = [plain(self._str(c.get("label"), ctx)) for c in columns]
        body = []
        for row in rows[: MAX_TABLE_ROWS - 1]:
            if isinstance(row, dict):
                body.append([to_text(row.get(str(c.get("key") or ""))) for c in columns])
            elif isinstance(row, list):
                body.append([to_text(v) for v in row[: len(columns) or MAX_TABLE_COLUMNS]])
        if len(rows) > MAX_TABLE_ROWS - 1:
            self.warnings.append(f"{cid}: table cut to {MAX_TABLE_ROWS - 1} rows")
        self._fallback(comp, ctx, " | ".join(header))
        aligns = [str(c.get("align") or "left") for c in columns]
        self._table(header, body, aligns)

    def _table(self, header: list[str], body: list[list[str]], aligns: list[str]) -> None:
        width = max([len(header)] + [len(r) for r in body] or [0])
        if width == 0:
            return
        grid = [header + [""] * (width - len(header))] + [r + [""] * (width - len(r)) for r in body]
        chars = sum(len(c) for r in grid for c in r)
        if self.mode != "message" or self.safe or self._tables >= MAX_TABLES or chars > MAX_TABLE_CHARS:
            # Fallback: a monospace grid (modals and repeated tables cannot use the table block).
            widths = [min(30, max(len(r[i]) for r in grid)) for i in range(width)]
            lines = [" | ".join(clip(r[i], 30).ljust(widths[i]) for i in range(width)).rstrip() for r in grid]
            lines.insert(1, "-+-".join("-" * w for w in widths))
            self.blocks.extend(_section("```\n" + "\n".join(lines) + "\n```"))
            return
        self._tables += 1

        def cell(text: str, bold: bool = False) -> dict:
            if bold:
                return {"type": "rich_text", "elements": [{"type": "rich_text_section", "elements": [
                    {"type": "text", "text": text or " ", "style": {"bold": True}}]}]}
            return {"type": "raw_text", "text": text or " "}

        block: Block = {"type": "table", "rows": [[cell(t, bold=bool(header)) for t in grid[0]]] +
                        [[cell(t) for t in r] for r in grid[1:]]}
        if any(a != "left" for a in aligns):
            block["column_settings"] = [{"align": a if a in ("left", "center", "right") else "left"} for a in aligns]
        self.blocks.append(block)

    # post-processing ---------------------------------------------------------------
    def _mark_live(self) -> None:
        """Renderer-local live bindings: an input whose bound path another rendered component reads
        (a formatString, a label, a check being fixed) gets ``dispatch_action`` so a change re-renders
        the card locally, without an agent turn."""
        if not self.interactive:
            return
        deps = self.ev.reads

        def related(path: str) -> bool:
            p = path.rstrip("/")
            return any(r == path or r.startswith(p + "/") or path.startswith(r.rstrip("/") + "/") for r in deps)

        for block_id, info in self.inputs.items():
            block, inst = self._input_blocks.get(block_id, (None, ""))
            if block is None or not (related(info["path"]) or inst in self._live_insts):
                continue
            self.live.append(block_id)
            if block.get("type") == "input":
                block["dispatch_action"] = True
                element = block.get("element") or {}
                if element.get("type") in ("plain_text_input", "number_input", "email_text_input", "url_text_input"):
                    element["dispatch_action_config"] = {"trigger_actions_on": ["on_enter_pressed"]}


    def _merge_actions(self) -> None:
        self.blocks = self._merge_list(self.blocks)

    def _merge_list(self, blocks: list[Block]) -> list[Block]:
        merged: list[Block] = []
        for block in blocks:
            if block.pop("_merge", False) and merged and merged[-1].get("_merged") \
                    and len(merged[-1]["elements"]) < MAX_ACTION_ELEMENTS:
                merged[-1]["elements"].extend(block["elements"])
                continue
            if block.get("type") == "actions" and "block_id" not in block:
                block["_merged"] = True
            merged.append(block)
        for block in merged:
            if block.pop("_merged", False):
                first = block["elements"][0]["action_id"]
                block["block_id"] = self._uid(_safe_id(BLOCK_PREFIX + "act:", first[len(BUTTON_ACTION):]))
            if block.get("type") == "actions":
                self._overflow(block)
        # Two adjacent dividers (nested cards) collapse to one; a leading divider is noise.
        out: list[Block] = []
        for block in merged:
            if block.get("type") == "divider" and (not out or out[-1].get("type") == "divider"):
                continue
            out.append(block)
        while out and out[-1].get("type") == "divider":
            out.pop()
        return out

    def _overflow(self, block: Block) -> None:
        """In a crowded button row (4+ elements), borderless buttons (A2UI's link-like variant) fold
        into one overflow menu; picking an option is handled exactly like pressing the button."""
        els = block["elements"]
        flags = [bool(e.pop("_borderless", False)) for e in els]
        if len(els) < 4:
            return
        movable = [e for e, f in zip(els, flags) if f and e.get("type") == "button" and "url" not in e
                   and len(e.get("value") or "") <= 150]
        if len(movable) < 2:
            return
        movable = movable[:MAX_OVERFLOW_OPTIONS]
        aid = self._uid(_safe_id(OVERFLOW_ACTION, movable[0]["action_id"][len(BUTTON_ACTION):]))
        menu = {"type": "overflow", "action_id": aid,
                "options": [{"text": e["text"], "value": e["value"]} for e in movable]}
        block["elements"] = [e for e in els if e not in movable] + [menu]

    def _finalize_attachments(self) -> None:
        """Turn colour Cards into attachments when they trail the message; otherwise inline them
        (attachments always render below the blocks, so a Card in the middle cannot be one)."""
        blocks = self.blocks
        starts = [i for i, b in enumerate(blocks) if b.get("type") == "_attach_start"]
        if not starts:
            return
        segments, current, trailing, inside = [], None, True, False
        for b in blocks[starts[0]:]:
            if b.get("type") == "_attach_start":
                current, inside = {"color": b["color"], "blocks": []}, True
            elif b.get("type") == "_attach_end":
                segments.append(current)
                inside = False
            elif inside:
                current["blocks"].append(b)
            else:
                trailing = False
        if trailing and len(segments) <= 20:
            self.blocks = blocks[:starts[0]]
            self.attachments = [{"color": s["color"], "blocks": self._merge_list(s["blocks"])[:MAX_BLOCKS]}
                                for s in segments if s["blocks"]]
            return
        self.warnings.append("a coloured Card is followed by other content; rendered inline without its colour bar")
        self.blocks = [{"type": "divider"} if b.get("type") == "_attach_start" else b
                       for b in blocks if b.get("type") != "_attach_end"]

    def _enforce_limits(self) -> None:
        limit = MAX_MODAL_BLOCKS if self.mode == "modal" else MAX_BLOCKS
        if len(self.blocks) <= limit:
            return
        interactive = {"actions", "input"}
        excess = len(self.blocks) - (limit - 1)
        keep = list(self.blocks)
        # Drop non-interactive blocks from the end first: buttons and inputs carry the reply path.
        for i in range(len(keep) - 1, -1, -1):
            if excess <= 0:
                break
            if keep[i].get("type") not in interactive:
                keep.pop(i)
                excess -= 1
        if excess > 0:  # still too many: hard cut
            keep = keep[: limit - 1]
        dropped = len(self.blocks) - len(keep)
        self.warnings.append(f"block limit: dropped {dropped} block(s)")
        for bid in [b for b in self.inputs if b not in {blk.get("block_id") for blk in keep}]:
            self.inputs.pop(bid, None)
        kept_actions = {el.get("action_id") for blk in keep if blk.get("type") == "actions" for el in blk["elements"]}
        for aid in [a for a in self.buttons if a not in kept_actions]:
            self.buttons.pop(aid, None)
        keep.append({"type": "context", "elements": [
            {"type": "mrkdwn", "text": f"…{dropped} block(s) omitted (Slack allows 50 per message)"}]})
        self.blocks = keep


def render_surface(surface: dict, *, interactive: bool = True, footer: Optional[str] = None,
                   safe: bool = False, validate: bool = False) -> Rendered:
    """Render one A2UI surface. ``interactive=False`` drops buttons and shows inputs as text
    (a card whose answer is in flight). ``footer`` (mrkdwn) is appended as a context line."""
    try:
        rendered = _Renderer(surface if isinstance(surface, dict) else {}, interactive, safe=safe, validate=validate).run()
    except Exception as exc:  # pragma: no cover - last-resort degrade
        rendered = Rendered([{"type": "section", "text": {"type": "mrkdwn", "text": "⚠️ Could not render this A2UI card"}}],
                            "A2UI card", warnings=[f"render failed: {exc}"])
    if footer:
        if len(rendered.blocks) >= MAX_BLOCKS:
            rendered.blocks = rendered.blocks[: MAX_BLOCKS - 1]
        rendered.blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": clip(footer, MAX_SECTION_TEXT)}]})
        rendered.text = clip(f"{rendered.text} · {plain(footer)}", MAX_FALLBACK_TEXT)
    return rendered


def rich_text_to_text(value: Any) -> str:
    """A ``rich_text_input`` value as markdown-ish plain text (bold, italics, links, lists, code)."""
    def inline(el: dict) -> str:
        t = el.get("type")
        if t == "text":
            s = str(el.get("text") or "")
            style = el.get("style") or {}
            if style.get("code"):
                s = f"`{s}`"
            if style.get("bold"):
                s = f"**{s}**"
            if style.get("italic"):
                s = f"_{s}_"
            if style.get("strike"):
                s = f"~~{s}~~"
            return s
        if t == "link":
            return f"[{el.get('text')}]({el.get('url')})" if el.get("text") else str(el.get("url") or "")
        if t == "emoji":
            return f":{el.get('name')}:"
        if t == "user":
            return f"<@{el.get('user_id')}>"
        if t == "channel":
            return f"<#{el.get('channel_id')}>"
        return str(el.get("text") or "")

    def block(el: dict) -> str:
        t = el.get("type")
        kids = [e for e in el.get("elements") or [] if isinstance(e, dict)]
        if t == "rich_text_list":
            ordered = el.get("style") == "ordered"
            return "\n".join((f"{i + 1}. " if ordered else "- ") + block(k) for i, k in enumerate(kids))
        if t == "rich_text_preformatted":
            return "```\n" + "".join(inline(k) for k in kids) + "\n```"
        if t == "rich_text_quote":
            return "> " + "".join(inline(k) for k in kids)
        return "".join(inline(k) if k.get("type") not in ("rich_text_section", "rich_text_list") else block(k)
                       for k in kids)

    if not isinstance(value, dict):
        return ""
    return "\n".join(block(e) for e in value.get("elements") or [] if isinstance(e, dict)).strip()


def apply_state_values(model: dict, inputs: dict[str, dict[str, str]], state_values: dict) -> dict:
    """Write Slack ``state.values`` (from a block_actions payload) into the data model at each
    input's bound path. Unknown blocks are ignored; returns the (mutated) model."""
    if not isinstance(state_values, dict):
        return model
    for block_id, spec in (inputs or {}).items():
        entry = (state_values.get(block_id) or {}).get(spec.get("action_id")) or {}
        if not isinstance(entry, dict) or not entry or not spec.get("path"):
            continue  # not in this payload: keep the data model's value
        kind = spec.get("kind")
        if kind == "text":
            value: Any = entry.get("value") or ""
        elif kind == "rich_text":
            value = rich_text_to_text(entry.get("rich_text_value"))
        elif kind == "number":
            raw = entry.get("value")
            if raw in (None, ""):
                continue
            try:
                num = float(raw)
                value = int(num) if num.is_integer() else num
            except (TypeError, ValueError):
                continue
        elif kind == "bool":
            value = bool(entry.get("selected_options"))
        elif kind == "multi":
            value = [o.get("value") for o in entry.get("selected_options") or [] if isinstance(o, dict)]
        elif kind == "single":
            opt = entry.get("selected_option")
            value = [opt.get("value")] if isinstance(opt, dict) else []
        elif kind == "date":
            value = entry.get("selected_date") or ""
        elif kind == "time":
            value = entry.get("selected_time") or ""
        elif kind == "datetime":
            ts = entry.get("selected_date_time")
            if not ts:
                continue
            from datetime import datetime, timezone
            value = datetime.fromtimestamp(int(ts), tz=timezone.utc).isoformat().replace("+00:00", "Z")
        else:
            continue
        set_path(model, spec["path"], value)
    return model


def resolve_action(surface: dict, component_id: str, scope: str = "") -> Optional[dict]:
    """The A2UI ``action`` (renderer -> agent) a click on *component_id* produces, bindings
    resolved against the surface's current data model; ``None`` if it has no event action."""
    return resolve_action_ex(surface, component_id, scope)[0]


def find_component(surface: dict, component_id: str) -> Optional[dict]:
    """The component *component_id* in canonical v1.0 shape (normalized on read, so records stored
    by older versions in v0.8 shape still resolve their action)."""
    comps = surface.get("components") or []
    if isinstance(comps, dict):
        comps = [dict(v, id=k) for k, v in comps.items() if isinstance(v, dict)]
    found = next((c for c in comps if isinstance(c, dict) and str(c.get("id")) == component_id), None)
    return normalize_component(found) if found is not None else None


def is_link_button(comp: Optional[dict]) -> bool:
    """A Button whose action is ``openUrl``: Slack opens the URL itself, there is no agent event."""
    fc = ((comp or {}).get("action") or {}).get("functionCall") if isinstance((comp or {}).get("action"), dict) else None
    return isinstance(fc, dict) and (fc.get("@call") or fc.get("call")) == "openUrl"


def resolve_action_ex(surface: dict, component_id: str, scope: str = "") -> tuple[Optional[dict], list[dict]]:
    """:func:`resolve_action` plus the evaluation errors (``EXPRESSION_ERROR``) it hit."""
    comp = find_component(surface, component_id)
    if comp is None:
        return None, []
    action = comp.get("action") or {}
    event = action.get("event") if isinstance(action, dict) else None
    if not isinstance(event, dict) and isinstance(action, dict) and action.get("name"):  # v0.8 {name, context[]}
        ctx_list = action.get("context") or []
        event = {"name": action["name"], "context": {
            i.get("key"): i.get("value") for i in ctx_list if isinstance(i, dict) and i.get("key")}}
    if not isinstance(event, dict) or not event.get("name"):
        return None, []
    ctx = Ctx(scope or "")
    ev = Evaluator(surface.get("dataModel") or {}, catalog_id=str(surface.get("catalogId") or _catalog.BASIC_CATALOG_ID),
                   user_activation=True)
    out = {"name": str(event["name"]), "surfaceId": str(surface.get("surfaceId") or ""),
           "sourceComponentId": component_id,
           "context": ev.resolve(event.get("context") or {}, ctx)}
    if event.get("userMessage") is not None:
        out["userMessage"] = to_text(ev.resolve(event.get("userMessage"), ctx))
    return out, list(ev.errors)


def block_kit_builder_url(blocks: list[Block]) -> str:
    from urllib.parse import quote
    return "https://app.slack.com/block-kit-builder/#" + quote(json.dumps({"blocks": blocks}, ensure_ascii=False,
                                                                          separators=(",", ":")), safe="")


def press_failures(surface: dict, component_id: str, scope: str = "") -> dict[str, list[dict]]:
    """``@checks`` that block a press of *component_id*: failing checks (severity ``error``) of every
    rendered input, plus the button's own checks. ``{instance id: [ValidationResult]}``; empty = go.

    A2UI disables a button whose checks fail; Slack buttons cannot be disabled, so the press is
    intercepted instead and the failures are shown inline (``surface["ui"]["checkErrors"]``)."""
    return blocking_failures(render_surface(surface, validate=True).check_failures, component_id, scope,
                             action_refs(surface, component_id, scope))


_TEMPLATE_PATH = re.compile(r"\$\{\s*([^${}()'\"\s,:]+)\s*\}")


def action_refs(surface: dict, component_id: Optional[str], scope: str = "") -> Optional[set[str]]:
    """Data-model paths a button's action sends (its event context / function arguments).

    ``None`` means "everything" (``sendDataModel`` surfaces send the whole model)."""
    if surface.get("sendDataModel") or not component_id:
        return None
    comp = find_component(surface, component_id) or {}
    refs: set[str] = set()

    def walk(v: Any) -> None:
        if isinstance(v, dict):
            if isinstance(v.get("@path"), str):
                refs.add(join_path(scope, v["@path"]))
            elif isinstance(v.get("path"), str) and not set(v) - {"path", "literalString"}:  # v0.8 path + default
                refs.add(join_path(scope, v["path"]))
            for item in v.values():
                walk(item)
        elif isinstance(v, list):
            for item in v:
                walk(item)
        elif isinstance(v, str) and "${" in v:
            refs.update(join_path(scope, m) for m in _TEMPLATE_PATH.findall(v))

    walk(comp.get("action") or {})
    return refs


def _related(path: Optional[str], refs: set[str]) -> bool:
    if not path:
        return False
    p = path.rstrip("/")
    return any(r == path or r.startswith(p + "/") or path.startswith(r.rstrip("/") + "/") for r in refs)


def blocking_failures(check_failures: dict, component_id: Optional[str], scope: str = "",
                      refs: Optional[set[str]] = None) -> dict[str, list[dict]]:
    """Filter a validate-render's ``check_failures`` to what blocks pressing *component_id*: the
    button's own checks, and the checks of inputs whose value the action sends (*refs*; ``None`` =
    every input)."""
    button_inst = (component_id if not scope else f"{component_id}@{scope}") if component_id else None
    out: dict[str, list[dict]] = {}
    for inst, info in check_failures.items():
        if info.get("block_id") is None and inst != button_inst:
            continue  # another button's checks do not block this press
        if info.get("block_id") is not None and refs is not None and not _related(info.get("path"), refs):
            continue  # an input this action does not send
        blocking = [f for f in info["failures"] if (f.get("severity") or "error") == "error"]
        if blocking:
            out[inst] = info["failures"]
    return out


@dataclass
class ModalView:
    view: dict
    inputs: dict
    buttons: dict
    tabs: dict
    live: list
    submit: Optional[dict]          # {"component", "scope"} of the event button behind "Submit"
    check_failures: dict
    errors: list


def _modal_submit(r: "_Renderer", content_id: str, ctx: Ctx) -> Optional[tuple[str, str, str]]:
    """The event Button inside the modal content that becomes the modal's Submit: the first
    ``primary`` one, else the first one. Returns ``(component id, scope, label)``."""
    found: list[tuple[int, str, str]] = []
    seen: set[str] = set()

    def walk(cid: str, c: Ctx, depth: int) -> None:
        if cid in seen or depth > MAX_DEPTH:
            return
        seen.add(cid)
        comp = r.components.get(cid) or {}
        if comp.get("component") == "Button" and isinstance((comp.get("action") or {}).get("event"), dict):
            found.append((0 if comp.get("variant") == "primary" else 1, cid, plain(r._label_of(comp, c)) or cid))
            return
        if comp.get("component") == "Modal":
            return
        for kid, kctx in r.children_of(comp, c):
            if not (isinstance(comp.get("children"), dict)):  # templates repeat: no single submit there
                walk(kid, kctx, depth + 1)
        for tab in comp.get("tabs") or []:
            if isinstance(tab, dict) and tab.get("child") is not None:
                walk(str(tab["child"]), c, depth + 1)

    walk(content_id, ctx, 0)
    if not found:
        return None
    found.sort(key=lambda f: f[0])
    _, cid, label = found[0]
    return cid, ctx.path, label


def render_modal(surface: dict, modal_id: str, scope: str = "", index: Optional[int] = None, *,
                 metadata: str = "", validate: bool = False, notice: Optional[str] = None) -> ModalView:
    """The Slack ``modal`` view for the A2UI Modal *modal_id* of *surface* (``views.open``).

    The content renders with modal-safe blocks (up to 100). Its main event Button becomes the
    view's Submit button, so ``view_submission`` can run A2UI ``@checks`` and answer with
    ``response_action: errors`` before the action is sent. ``notice`` replaces the content (shown
    after a button inside the modal has been sent)."""
    r = _Renderer(surface if isinstance(surface, dict) else {}, True, mode="modal", validate=validate)
    comp = r.components.get(modal_id) or {}
    ctx = Ctx(scope, index)
    a11y = r._a11y(comp, ctx)
    trigger = r.components.get(str(comp.get("trigger"))) or {}
    title = a11y["label"] or (plain(r._label_of(trigger, ctx)) if trigger.get("component") == "Button" else "") or "Details"
    submit = None
    if notice is not None:
        r.blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": clip(notice, MAX_SECTION_TEXT)}}]
    elif comp.get("content") is not None:
        sub = _modal_submit(r, str(comp["content"]), ctx)
        if sub:
            r.skip_button = (sub[0], sub[1])
            submit = {"component": sub[0], "scope": sub[1], "label": sub[2]}
        r.node(str(comp["content"]), ctx, 1, set())
        if sub:  # the submit button is not drawn, but its @checks still apply (shown at the bottom)
            sctx = Ctx(sub[1], ctx.index)
            r._checks(r.components.get(sub[0]) or {}, sctx, r._inst(sub[0], sctx), None)
        r._mark_live()
        r._merge_actions()
        r._enforce_limits()
    if not r.blocks:
        r.blocks = [{"type": "context", "elements": [{"type": "mrkdwn", "text": "_(empty)_"}]}]
    view: Block = {"type": "modal", "callback_id": MODAL_CALLBACK, "title": _pt(title, MAX_VIEW_TEXT),
                   "close": _pt("Close" if notice is not None or not (submit or r.inputs) else "Cancel", MAX_VIEW_TEXT),
                   "blocks": r.blocks, "private_metadata": metadata[:3000]}
    if notice is None and (submit or r.inputs):
        view["submit"] = _pt(submit["label"] if submit else "Done", MAX_VIEW_TEXT)
    return ModalView(view, r.inputs, r.buttons, r.tabs, r.live, submit, r.check_failures, list(r.ev.errors))


def resolve_function_action(surface: dict, component_id: str, scope: str = "") -> tuple[Optional[dict], list[dict]]:
    """A pressed Button's ``action.functionCall`` resolved for execution: ``{"@call", "catalogId",
    "args", "local"}`` (``local``: this renderer implements it; otherwise it is an agent function
    and goes out as ``callAgentFunction``). ``(None, [])`` when the action is not a function call."""
    comp = find_component(surface, component_id) or {}
    action = comp.get("action")
    fc = action.get("functionCall") if isinstance(action, dict) else None
    if not isinstance(fc, dict) or not fc.get("@call"):
        return None, []
    name = str(fc["@call"])
    ev = Evaluator(surface.get("dataModel") or {}, catalog_id=str(surface.get("catalogId") or _catalog.BASIC_CATALOG_ID),
                   user_activation=True)
    try:
        cat_id = ev._catalog_for(fc, None)
    except EvalError as exc:
        return None, [{"code": "EXPRESSION_ERROR", "message": exc.message}]
    fdef = ev.catalogs[cat_id].functions.get(name)
    if fdef is not None and fdef.allowed_callers == "agentOnly":
        return None, [{"code": "EXPRESSION_ERROR",
                       "message": f"Function '{name}' cannot be called by renderer (allowedCallers is agentOnly)"}]
    ctx = Ctx(scope or "")
    args = {k: ev.resolve(v, ctx) for k, v in (fc.get("args") or {}).items()} if isinstance(fc.get("args"), dict) else {}
    if ev.errors:
        return None, list(ev.errors)
    missing = [a for a in (fdef.required_args if fdef else ()) if a not in args]
    if missing:
        return None, [{"code": "EXPRESSION_ERROR",
                       "message": f"Function '{name}' is missing required argument(s): {', '.join(missing)}"}]
    return {"@call": name, "catalogId": cat_id, "args": args,
            "local": name in _catalog.LOCAL_FUNCTIONS.get(cat_id, ())}, []
