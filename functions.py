"""A2UI v1.0 dynamic values and catalog functions. Pure: no I/O, no Slack, no Hermes.

``Evaluator`` resolves ``DynamicValue``s (literals, ``{"@path"}`` bindings, ``{"@call"}`` function
calls) against a surface's data model, following the v1.0 rules:

* **Catalog resolution**: a call runs in its own ``catalogId``, else the surface default; a
  catalog the renderer does not know is a catalog error. ``formatString`` ``${...}`` calls inherit
  the catalog the ``formatString`` call resolved to; ``@``-prefixed system functions
  (``@index``) are catalogless.
* **Boundaries**: ``agentOnly`` functions cannot run in the renderer; ``requiresUserActivation``
  functions (``openUrl``) only run from an action (``user_activation=True``).
* **Agent routing**: a function a known catalog does not implement locally is an agent function.
  In a passive binding the evaluator asks the ``agent`` hook for a cached answer (and registers the
  call so the caller can send ``callAgentFunction``); without a hook it is an error.
  ``formatString`` template parts never route to the agent.
* **Coercion**: ``ValidationResult`` -> boolean in ``DynamicBoolean`` positions, and the
  any-value -> boolean table of the spec.

Errors never propagate out of :meth:`Evaluator.resolve`: they are recorded in
``Evaluator.errors`` (``{"code", "message"}``) and the value resolves to ``None``. The strict
:func:`evaluate_function` raises :class:`EvalError` instead (conformance tests use it).
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import math
import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Callable, Optional
from urllib.parse import urlparse

from . import catalog as _catalog
from ._vendor.a2ui_expression_parser import ExpressionParser
from ._vendor.a2ui_regex_subset import A2uiExpressionError, regex_test

EXPRESSION_ERROR = "EXPRESSION_ERROR"
CATALOG_ERROR = "CatalogError"   # error category name used by the A2UI conformance suite
MAX_CALL_DEPTH = 32


class EvalError(Exception):
    def __init__(self, message: str, *, code: str = EXPRESSION_ERROR, category: str = "ExpressionError"):
        super().__init__(message)
        self.code, self.category, self.message = code, category, message


# --- JSON Pointer ---------------------------------------------------------------------

def _unescape(token: str) -> str:
    return token.replace("~1", "/").replace("~0", "~")


def pointer_tokens(path: str) -> list[str]:
    path = (path or "").strip()
    if path in ("", "/"):
        return []
    return [_unescape(t) for t in path.lstrip("/").split("/")]


def join_path(scope: str, path: str) -> str:
    """Absolute pointer for *path*: absolute paths stand alone; relative ones hang off *scope*."""
    path = str(path or "")
    if path.startswith("/"):
        return path
    base = (scope or "").rstrip("/")
    return f"{base}/{path}" if path else (base or "/")


def get_path(model: Any, path: str, default: Any = None) -> Any:
    node = model
    for token in pointer_tokens(path):
        if isinstance(node, dict) and token in node:
            node = node[token]
        elif isinstance(node, list) and token.isdigit() and int(token) < len(node):
            node = node[int(token)]
        else:
            return default
    return node


def set_path(model: dict, path: str, value: Any) -> dict:
    """Write *value* at *path* in place (``None`` deletes; ``/`` replaces the root). Returns the root."""
    tokens = pointer_tokens(path)
    if not tokens:
        return value if isinstance(value, dict) else ({} if value is None else {"value": value})
    node: Any = model
    for token in tokens[:-1]:
        nxt = node.get(token) if isinstance(node, dict) else (
            node[int(token)] if isinstance(node, list) and token.isdigit() and int(token) < len(node) else None)
        if not isinstance(nxt, (dict, list)):
            nxt = {}
            if isinstance(node, dict):
                node[token] = nxt
            elif isinstance(node, list) and token.isdigit():
                while len(node) <= int(token):
                    node.append(None)
                node[int(token)] = nxt
            else:
                return model
        node = nxt
    last = tokens[-1]
    if isinstance(node, dict):
        if value is None:
            node.pop(last, None)
        else:
            node[last] = value
    elif isinstance(node, list) and (last.isdigit() or last == "-"):
        if last == "-":
            if value is not None:
                node.append(value)
        else:
            idx = int(last)
            if value is None:
                if idx < len(node):
                    node.pop(idx)
            else:
                while len(node) <= idx:
                    node.append(None)
                node[idx] = value
    return model


# --- coercion -------------------------------------------------------------------------

def is_validation_result(value: Any) -> bool:
    return isinstance(value, dict) and isinstance(value.get("valid"), bool)


def to_bool(value: Any) -> bool:
    """``DynamicBoolean`` coercion (A2UI v1.0, "Any value -> boolean")."""
    if isinstance(value, bool):
        return value
    if is_validation_result(value):
        return value["valid"]
    if isinstance(value, str):
        return value.lower() == "true"
    if isinstance(value, (int, float)):
        return value != 0
    return False


def to_text(value: Any) -> str:
    """String conversion used by ``formatString`` and text properties (JavaScript-like)."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        if math.isnan(value):
            return "NaN"
        if math.isinf(value):
            return "Infinity" if value > 0 else "-Infinity"
        if value.is_integer() and abs(value) < 1e21:
            return str(int(value))
        return repr(value)
    if isinstance(value, (int, str)):
        return str(value)
    try:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        return str(value)


def _to_number(value: Any) -> float:
    if isinstance(value, bool):
        raise ValueError("boolean is not a number")
    if isinstance(value, (int, float)):
        return float(value)
    return float(str(value).strip())


def call_key(catalog_id: str, name: str, args: Any) -> str:
    """Stable key for an agent function call (same catalog, name and resolved args)."""
    blob = json.dumps([catalog_id, name, args], sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:16]


# --- formatting helpers ----------------------------------------------------------------

_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
           "October", "November", "December"]
_DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
_DATE_TOKENS = re.compile(r"yyyy|yy|MMMM|MMM|MM|M|EEEE|E|dd|d|HH|H|hh|h|mm|ss|a")
_CURRENCY = {"USD": "$", "EUR": "€", "GBP": "£", "JPY": "¥", "KRW": "₩", "CNY": "CN¥", "INR": "₹",
             "CAD": "CA$", "AUD": "A$", "BRL": "R$", "MXN": "MX$", "CHF": "CHF\u00a0", "SEK": "SEK\u00a0"}
_ZERO_DECIMAL = {"JPY", "KRW", "VND", "CLP", "ISK", "HUF"}


def _parse_date(value: Any) -> Optional[_dt.datetime]:
    if isinstance(value, bool) or value in (None, ""):
        return None
    if isinstance(value, (int, float)):  # epoch milliseconds, like JavaScript's Date(number)
        return _dt.datetime.fromtimestamp(float(value) / 1000.0, tz=_dt.timezone.utc)
    text = str(value).strip()
    try:
        return _dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        pass
    try:
        t = _dt.time.fromisoformat(text)
        return _dt.datetime.combine(_dt.date(1970, 1, 1), t)
    except ValueError:
        return None


def format_date(value: Any, fmt: str) -> str:
    dt = _parse_date(value)
    if dt is None:
        return ""
    if fmt == "ISO":
        utc = dt.replace(tzinfo=_dt.timezone.utc) if dt.tzinfo is None else dt.astimezone(_dt.timezone.utc)
        return f"{utc.strftime('%Y-%m-%dT%H:%M:%S')}.{utc.microsecond // 1000:03d}Z"

    def sub(m: re.Match) -> str:
        tok = m.group(0)
        hour12 = dt.hour % 12 or 12
        return {
            "yyyy": f"{dt.year:04d}", "yy": f"{dt.year % 100:02d}", "MMMM": _MONTHS[dt.month - 1],
            "MMM": _MONTHS[dt.month - 1][:3], "MM": f"{dt.month:02d}", "M": str(dt.month),
            "EEEE": _DAYS[dt.weekday()], "E": _DAYS[dt.weekday()][:3], "dd": f"{dt.day:02d}", "d": str(dt.day),
            "HH": f"{dt.hour:02d}", "H": str(dt.hour), "hh": f"{hour12:02d}", "h": str(hour12),
            "mm": f"{dt.minute:02d}", "ss": f"{dt.second:02d}", "a": "AM" if dt.hour < 12 else "PM",
        }[tok]

    # Quoted literals ('at') are kept verbatim, as in TR35.
    out, parts = [], re.split(r"('(?:[^']|'')*')", fmt)
    for part in parts:
        if len(part) >= 2 and part.startswith("'") and part.endswith("'"):
            out.append(part[1:-1].replace("''", "'") or "'")
        else:
            out.append(_DATE_TOKENS.sub(sub, part))
    return "".join(out)


def format_number(value: Any, decimals: Any = None, grouping: bool = True) -> str:
    num = _to_number(value)
    if math.isnan(num) or math.isinf(num):
        return to_text(num)
    places = 3 if decimals is None else max(0, min(20, int(_to_number(decimals))))
    quant = Decimal(1).scaleb(-places)
    try:
        dec = Decimal(repr(num)).quantize(quant, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        return to_text(num)
    text = f"{dec:,.{places}f}" if grouping else f"{dec:.{places}f}"
    if decimals is None and "." in text:  # Intl default: up to 3 fraction digits, no trailing zeros
        text = text.rstrip("0").rstrip(".")
    if text.startswith("-") and set(text[1:]) <= set("0.,"):
        text = text[1:]
    return text


def format_currency(value: Any, currency: str, decimals: Any = None, grouping: bool = True) -> str:
    code = str(currency or "USD").upper()
    places = (0 if code in _ZERO_DECIMAL else 2) if decimals is None else decimals
    num = _to_number(value)
    body = format_number(abs(num), places, grouping)
    symbol = _CURRENCY.get(code, code + "\u00a0")
    return ("-" if num < 0 and set(body) - set("0.,") else "") + symbol + body


def pluralize(args: dict) -> str:
    count = _to_number(args.get("value", 0))
    if count == 0 and "zero" in args:
        category = "zero"
    elif count == 1 and "one" in args:
        category = "one"
    elif count == 2 and "two" in args:
        category = "two"
    else:  # CLDR English: "one" for exactly 1, else "other"
        category = "one" if count == 1 else "other"
    res = args.get(category)
    if res is None:
        res = args.get("other")
    return "" if res is None else to_text(res)


_EMAIL = re.compile(r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$")
SAFE_URL_SCHEMES = ("http", "https", "mailto", "tel")


def safe_url(url: Any) -> Optional[str]:
    if not isinstance(url, str) or not url.strip():
        return None
    return url if urlparse(url.strip()).scheme.lower() in SAFE_URL_SCHEMES else None


# --- evaluator ------------------------------------------------------------------------

class Scope:
    """Data context: the base path of relative bindings and the list-template index."""

    __slots__ = ("path", "index")

    def __init__(self, path: str = "", index: Optional[int] = None):
        self.path, self.index = path, index

    def child(self, path: str, index: int) -> "Scope":
        return Scope(path, index)


AgentHook = Callable[[str, str, dict], tuple[bool, Any]]


class Evaluator:
    """Resolves dynamic values for one surface render (or one action).

    ``agent(catalog_id, name, args) -> (settled, value)``: answers agent-side function calls in
    passive bindings from the surface's cache; ``settled=False`` means the call is pending.
    ``effects(catalog_id, name, args)``: runs side-effecting local functions (Slack ``notify`` /
    ``copyText``) and is only set while handling a user action.
    """

    def __init__(self, model: Any, *, catalog_id: Optional[str] = None,
                 catalogs: Optional[dict] = None, user_activation: bool = False,
                 agent: Optional[AgentHook] = None,
                 effects: Optional[Callable[[str, str, dict], Any]] = None):
        self.model = model if isinstance(model, dict) else {}
        self.catalog_id = catalog_id
        self.catalogs = catalogs or _catalog.DEFAULT_CATALOGS
        self.user_activation = user_activation
        self.agent = agent
        self.effects = effects
        self.errors: list[dict] = []
        self.reads: set[str] = set()
        self.pending = False  # an agent call this resolution depended on has no answer yet
        self._depth = 0
        self._template = 0  # > 0 while evaluating formatString ${...} parts

    # public ---------------------------------------------------------------------------
    def resolve(self, value: Any, scope: Optional[Scope] = None) -> Any:
        """Resolve *value*; errors are recorded in :attr:`errors` and yield ``None``."""
        try:
            return self.value(value, scope or Scope())
        except EvalError as exc:
            self._record(exc)
            return None

    def resolve_bool(self, value: Any, scope: Optional[Scope] = None) -> bool:
        return to_bool(self.resolve(value, scope))

    def _record(self, exc: EvalError) -> None:
        err = {"code": exc.code, "message": exc.message}
        if err not in self.errors:
            self.errors.append(err)

    # resolution -----------------------------------------------------------------------
    def value(self, value: Any, scope: Scope) -> Any:
        if isinstance(value, dict):
            if "@path" in value:
                path = join_path(scope.path, str(value.get("@path") or ""))
                self.reads.add(path)
                return get_path(self.model, path)
            if "@call" in value:
                return self.call(value, scope)
            # v0.8 compatibility: {"path": ...} / {"literalString": ...}
            if isinstance(value.get("path"), str) and not set(value) - {"path", "literalString"}:
                path = join_path(scope.path, value["path"])
                self.reads.add(path)
                got = get_path(self.model, path, _UNSET)
                return value.get("literalString") if got is _UNSET else got
            for key in ("literalString", "literalNumber", "literalBoolean", "literalArray"):
                if key in value and len(value) == 1:
                    return value[key]
            return {k: self.value(v, scope) for k, v in value.items()}
        if isinstance(value, list):
            return [self.value(v, scope) for v in value]
        return value

    def _catalog_for(self, fc: dict, inherit: Optional[str]) -> str:
        explicit = fc.get("catalogId")
        cat = explicit or inherit or self.catalog_id
        if not cat:
            raise EvalError(f"Function '{fc.get('@call')}' has no catalogId and the surface has no default catalogId",
                            category=CATALOG_ERROR)
        if cat not in self.catalogs:
            raise EvalError(f"Catalog not found: {cat}", category=CATALOG_ERROR)
        return cat

    def call(self, fc: dict, scope: Scope, inherit: Optional[str] = None) -> Any:
        name = str(fc.get("@call") or "")
        raw_args = fc.get("args") if isinstance(fc.get("args"), dict) else {}
        self._depth += 1
        try:
            if self._depth > MAX_CALL_DEPTH:
                raise EvalError("Function calls nested too deeply")
            if name.startswith("@"):
                return self._system(name, raw_args, scope)
            cat_id = self._catalog_for(fc, inherit)
            fdef = self.catalogs[cat_id].functions.get(name)
            local = name in _catalog.LOCAL_FUNCTIONS.get(cat_id, ())
            if fdef is not None:
                if fdef.allowed_callers == "agentOnly":
                    raise EvalError(f"Function '{name}' cannot be called by renderer (allowedCallers is agentOnly)")
                if fdef.requires_user_activation and not self.user_activation:
                    raise EvalError(f"Function '{name}' requires a user action and cannot be used in a binding")
            if name == "formatString":
                return self._format_string(raw_args, scope, cat_id)
            args = {k: self.value(v, scope) for k, v in raw_args.items()}
            if fdef is not None:
                missing = [a for a in fdef.required_args if a not in args]
                if missing:
                    raise EvalError(f"Function '{name}' is missing required argument(s): {', '.join(missing)}")
                for arg, minimum in fdef.min_items.items():
                    if arg in args and (not isinstance(args[arg], list) or len(args[arg]) < minimum):
                        raise EvalError(f"Function '{name}' needs at least {minimum} '{arg}'")
            if local:
                return self._local(cat_id, name, args)
            if self._template:  # formatString template part: never routed to the agent
                raise EvalError(f"Unknown function '{name}' in formatString (template parts cannot call the agent)")
            if self.agent is None:
                raise EvalError(f"Unknown function '{name}' in catalog {cat_id}")
            settled, result = self.agent(cat_id, name, args)
            if not settled:
                self.pending = True
            return result
        finally:
            self._depth -= 1

    def _system(self, name: str, args: dict, scope: Scope) -> Any:
        if name != "@index":
            raise EvalError(f"Unknown system function '{name}'")
        if scope.index is None:
            raise EvalError("@index function can only be evaluated inside a collection template iteration scope.")
        offset = self.value(args.get("offset", 0), scope)
        try:
            off = _to_number(offset) if offset is not None else 0
        except (TypeError, ValueError):
            raise EvalError("@index offset must be a number")
        result = scope.index + off
        return int(result) if float(result).is_integer() else result

    def _format_string(self, raw_args: dict, scope: Scope, cat_id: str) -> str:
        if "value" not in raw_args:
            raise EvalError("Function 'formatString' is missing required argument(s): value")
        template = to_text(self.value(raw_args.get("value"), scope))
        try:
            parts = ExpressionParser().parse(template)
        except A2uiExpressionError as exc:
            raise EvalError(f"formatString: {exc}")
        self._template += 1
        try:
            return "".join(to_text(self._template_part(p, scope, cat_id)) for p in parts)
        finally:
            self._template -= 1

    def _template_part(self, part: Any, scope: Scope, cat_id: str) -> Any:
        if isinstance(part, dict) and "path" in part and "call" not in part:
            path = join_path(scope.path, str(part["path"]))
            self.reads.add(path)
            return get_path(self.model, path)
        if isinstance(part, dict) and "call" in part:
            args = {k: self._template_arg(v, cat_id) for k, v in (part.get("args") or {}).items()}
            return self.call({"@call": part["call"], "args": args}, scope, inherit=cat_id)
        return part

    def _template_arg(self, part: Any, cat_id: str) -> Any:
        """Expression-parser AST -> A2UI dynamic value; nested calls inherit the template's catalog."""
        if isinstance(part, dict) and "call" in part:
            fc = {"@call": part["call"], "args": {k: self._template_arg(v, cat_id) for k, v in (part.get("args") or {}).items()}}
            if not str(part["call"]).startswith("@"):
                fc["catalogId"] = cat_id
            return fc
        if isinstance(part, dict) and "path" in part:
            return {"@path": part["path"]}
        return part

    def _local(self, cat_id: str, name: str, args: dict) -> Any:
        if cat_id == _catalog.SLACK_CATALOG_ID:
            if self.effects is None:
                raise EvalError(f"Function '{name}' has a side effect and only runs from a button action")
            return self.effects(cat_id, name, args)
        try:
            return _BASIC[name](args)
        except EvalError:
            raise
        except A2uiExpressionError as exc:
            raise EvalError(str(exc))
        except (TypeError, ValueError, ArithmeticError) as exc:
            raise EvalError(f"{name}: {exc}")


_UNSET = object()


def _valid(ok: bool, **extra: Any) -> dict:
    return {"valid": True} if ok else {"valid": False, **extra}


def _required(a: dict) -> dict:
    v = a.get("value")
    return _valid(v is not None and v != "" and v != [])


def _regex(a: dict) -> dict:
    res = regex_test(to_text(a.get("pattern", "")), to_text(a.get("value", "")))
    return _valid(bool(res))


def _length(a: dict) -> dict:
    v = a.get("value")
    n = len(v) if isinstance(v, list) else (0 if v is None else len(to_text(v)))
    lo, hi = a.get("min"), a.get("max")
    return _valid((lo is None or n >= int(_to_number(lo))) and (hi is None or n <= int(_to_number(hi))))


def _numeric(a: dict) -> dict:
    try:
        v = _to_number(a.get("value"))
        lo = None if a.get("min") is None else _to_number(a["min"])
        hi = None if a.get("max") is None else _to_number(a["max"])
    except (TypeError, ValueError):
        return _valid(False)
    if math.isnan(v):
        return _valid(False)
    return _valid((lo is None or v >= lo) and (hi is None or v <= hi))


def _email(a: dict) -> dict:
    return _valid(bool(_EMAIL.match(to_text(a.get("value", "")))), code="INVALID_EMAIL",
                  message="Please enter a valid email address (e.g. user@example.com).", severity="error")


def _open_url(a: dict) -> None:
    if a.get("url") not in (None, "") and safe_url(a.get("url")) is None:
        raise EvalError(f"Unsupported URL scheme: {urlparse(str(a.get('url'))).scheme}")
    return None


def _bool_list(a: dict, name: str) -> list[bool]:
    values = a.get("values")
    if not isinstance(values, list) or len(values) < 2:
        raise EvalError(f"Function '{name}' needs at least 2 values")
    return [to_bool(v) for v in values]


_BASIC: dict[str, Callable[[dict], Any]] = {
    "required": _required,
    "regex": _regex,
    "length": _length,
    "numeric": _numeric,
    "email": _email,
    "formatNumber": lambda a: format_number(a.get("value", 0), a.get("decimals"),
                                            True if a.get("grouping") is None else to_bool(a.get("grouping"))),
    "formatCurrency": lambda a: format_currency(a.get("value", 0), a.get("currency", "USD"), a.get("decimals"),
                                                True if a.get("grouping") is None else to_bool(a.get("grouping"))),
    "formatDate": lambda a: format_date(a.get("value"), to_text(a.get("format") or "yyyy-MM-dd")),
    "pluralize": pluralize,
    "openUrl": _open_url,
    "and": lambda a: all(_bool_list(a, "and")),
    "or": lambda a: any(_bool_list(a, "or")),
    "not": lambda a: not to_bool(a.get("value")),
}


def evaluate_function(name: str, args: dict, *, data_model: Optional[dict] = None,
                      catalog_id: Optional[str] = None,
                      surface_catalog_id: Optional[str] = _catalog.BASIC_CATALOG_ID,
                      catalogs: Optional[dict] = None, user_activation: bool = True) -> Any:
    """Strict single-call evaluation (raises :class:`EvalError`); the conformance harness."""
    ev = Evaluator(data_model or {}, catalog_id=surface_catalog_id, catalogs=catalogs, user_activation=user_activation)
    fc = {"@call": name, "args": args}
    if catalog_id:
        fc["catalogId"] = catalog_id
    return ev.call(fc, Scope())


# --- checks ---------------------------------------------------------------------------

def check_results(checks: Any, ev: Evaluator, scope: Scope) -> list[dict]:
    """Evaluate ``@checks``; returns the failing ``ValidationResult``s (empty when all pass).

    ``CheckRule`` coercion: ``true`` -> valid; ``false`` -> invalid with the rule's ``message``; a
    ``ValidationResult`` keeps its own message, falling back to the rule's; an evaluation error
    counts as a failure with the rule's message (or the error text)."""
    failures: list[dict] = []
    for rule in checks if isinstance(checks, list) else []:
        if not isinstance(rule, dict) or "condition" not in rule:
            continue
        fallback = rule.get("message")
        was_pending, ev.pending = ev.pending, False
        try:
            result = ev.value(rule["condition"], scope)
        except EvalError as exc:
            ev._record(exc)
            failures.append({"valid": False, "message": fallback or exc.message, "severity": "error",
                             "code": exc.code})
            continue
        finally:
            pending, ev.pending = ev.pending, was_pending or ev.pending
        if pending:  # depends on an agent function that has not answered yet: block until it does
            failures.append({"valid": False, "message": "Waiting for the agent to check this…", "severity": "error",
                             "code": "PENDING"})
            continue
        if is_validation_result(result):
            if not result["valid"]:
                failures.append({**result, "message": result.get("message") or fallback or "Invalid value",
                                 "severity": result.get("severity") or "error"})
        elif not to_bool(result):
            failures.append({"valid": False, "message": fallback or "Invalid value", "severity": "error"})
    return failures
