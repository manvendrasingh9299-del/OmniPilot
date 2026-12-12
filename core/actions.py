"""Typed, validated desktop actions.

An :class:`Action` is the single unit of work the operator can perform. Actions are
validated strictly on construction (unknown parameters and wrong types are rejected)
so that nothing malformed, whether authored by a human or produced by an LLM later,
can reach the desktop.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping

from core.errors import ActionValidationError
from security.redaction import describe_text

MAX_TEXT_LENGTH = 10_000
MAX_WAIT_SECONDS = 600
MAX_HOTKEY_KEYS = 5


class ActionType(str, Enum):
    """Every operation the desktop controller supports."""

    MOVE = "move"
    CLICK = "click"
    DOUBLE_CLICK = "double_click"
    RIGHT_CLICK = "right_click"
    DRAG = "drag"
    SCROLL = "scroll"
    TYPE_TEXT = "type_text"
    PRESS = "press"
    HOTKEY = "hotkey"
    WAIT = "wait"
    SCREENSHOT = "screenshot"
    GET_CLIPBOARD = "get_clipboard"
    SET_CLIPBOARD = "set_clipboard"
    # screen understanding (Phase 2)
    READ_SCREEN = "read_screen"
    FIND_TEXT = "find_text"
    CLICK_TEXT = "click_text"
    WAIT_FOR_TEXT = "wait_for_text"
    WAIT_UNTIL_STABLE = "wait_until_stable"
    # applications and files (Phase 4)
    OPEN_APP = "open_app"
    OPEN_PATH = "open_path"
    LIST_DIR = "list_dir"
    MAKE_FOLDER = "make_folder"
    MOVE_PATH = "move_path"
    # browser (Phase 4)
    BROWSER_GOTO = "browser_goto"
    BROWSER_CLICK = "browser_click"
    BROWSER_FILL = "browser_fill"
    BROWSER_PRESS = "browser_press"
    BROWSER_READ = "browser_read"
    BROWSER_TABS = "browser_tabs"
    BROWSER_WAIT = "browser_wait"
    BROWSER_BACK = "browser_back"
    BROWSER_SCREENSHOT = "browser_screenshot"
    BROWSER_CLOSE = "browser_close"


class Risk(str, Enum):
    """Declared intent of an action. Anything other than NONE requires human approval."""

    NONE = "none"
    DESTRUCTIVE = "destructive"
    PURCHASE = "purchase"
    PAYMENT = "payment"
    SEND_MESSAGE = "send_message"


# (required params, optional params) -> param name -> kind
_SPECS: dict[ActionType, tuple[dict[str, str], dict[str, str]]] = {
    ActionType.MOVE: ({"x": "int", "y": "int"}, {"duration": "number"}),
    ActionType.CLICK: ({"x": "int", "y": "int"}, {"button": "button", "label": "str"}),
    ActionType.DOUBLE_CLICK: ({"x": "int", "y": "int"}, {"label": "str"}),
    ActionType.RIGHT_CLICK: ({"x": "int", "y": "int"}, {"label": "str"}),
    ActionType.DRAG: (
        {"x": "int", "y": "int", "to_x": "int", "to_y": "int"},
        {"duration": "number", "button": "button"},
    ),
    ActionType.SCROLL: ({"amount": "int"}, {"x": "int", "y": "int"}),
    ActionType.TYPE_TEXT: ({"text": "str"}, {"interval": "number", "sensitive": "bool"}),
    ActionType.PRESS: ({"key": "str"}, {}),
    ActionType.HOTKEY: ({"keys": "str_list"}, {}),
    ActionType.WAIT: ({"seconds": "number"}, {}),
    ActionType.SCREENSHOT: ({}, {"label": "str", "display": "int"}),
    ActionType.GET_CLIPBOARD: ({}, {"sensitive": "bool"}),
    ActionType.SET_CLIPBOARD: ({"text": "str"}, {"sensitive": "bool"}),
    ActionType.READ_SCREEN: ({}, {}),
    ActionType.FIND_TEXT: ({"text": "query"}, {"exact": "bool", "region": "rect"}),
    ActionType.CLICK_TEXT: (
        {"text": "query"}, {"exact": "bool", "nth": "posint", "button": "button", "region": "rect"},
    ),
    ActionType.WAIT_FOR_TEXT: (
        {"text": "query"}, {"timeout": "number", "gone": "bool", "exact": "bool"},
    ),
    ActionType.WAIT_UNTIL_STABLE: ({}, {"timeout": "number", "stable_for": "number"}),
    ActionType.OPEN_APP: ({"name": "appname"}, {}),
    ActionType.OPEN_PATH: ({"path": "path"}, {}),
    ActionType.LIST_DIR: ({"path": "path"}, {}),
    ActionType.MAKE_FOLDER: ({"path": "path"}, {}),
    ActionType.MOVE_PATH: ({"src": "path", "dst": "path"}, {}),
    ActionType.BROWSER_GOTO: ({"url": "url"}, {}),
    ActionType.BROWSER_CLICK: ({}, {"id": "elid", "text": "query", "selector": "selector", "nth": "posint",
                                    "exact": "bool", "download": "bool", "expect_label": "str"}),
    ActionType.BROWSER_FILL: ({"text": "str"}, {"id": "elid", "label": "query", "selector": "selector",
                                                "nth": "posint", "sensitive": "bool", "expect_label": "str"}),
    ActionType.BROWSER_PRESS: ({"key": "str"}, {}),
    ActionType.BROWSER_READ: ({}, {"selector": "selector", "max_chars": "posint"}),
    ActionType.BROWSER_TABS: ({"action": "tabaction"}, {"index": "posint", "url": "url"}),
    ActionType.BROWSER_WAIT: ({}, {"text": "query", "selector": "selector", "gone": "bool", "timeout": "number"}),
    ActionType.BROWSER_BACK: ({}, {}),
    ActionType.BROWSER_SCREENSHOT: ({}, {"label": "str"}),
    ActionType.BROWSER_CLOSE: ({}, {}),
}

# Exactly one of these parameters must be given (how the target element is identified).
_ONE_OF: dict[ActionType, tuple[str, ...]] = {
    ActionType.BROWSER_CLICK: ("id", "text", "selector"),
    ActionType.BROWSER_FILL: ("id", "label", "selector"),
    ActionType.BROWSER_WAIT: ("text", "selector"),
}
BROWSER_ACTIONS = frozenset(t for t in ActionType if t.value.startswith("browser_"))
FILE_ACTIONS = frozenset({ActionType.OPEN_PATH, ActionType.LIST_DIR, ActionType.MAKE_FOLDER, ActionType.MOVE_PATH})

_BUTTONS = {"left", "right", "middle"}


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _check_param(action: str, name: str, kind: str, value: Any) -> None:
    ok = True
    if kind == "int":
        ok = _is_int(value)
    elif kind == "number":
        ok = (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
            and value >= 0
        )
    elif kind == "str":
        ok = isinstance(value, str) and len(value) <= MAX_TEXT_LENGTH
    elif kind == "query":
        ok = isinstance(value, str) and 0 < len(value.strip()) <= 500
    elif kind == "posint":
        ok = _is_int(value) and value >= 1
    elif kind == "rect":   # [left, top, width, height] in logical points
        ok = (isinstance(value, (list, tuple)) and len(value) == 4 and all(_is_int(v) for v in value)
              and value[2] > 0 and value[3] > 0)
    elif kind == "bool":
        ok = isinstance(value, bool)
    elif kind == "path":
        ok = isinstance(value, str) and 0 < len(value.strip()) <= 1000 and "\x00" not in value
    elif kind == "url":
        ok = (isinstance(value, str) and 0 < len(value.strip()) <= 2000
              and not any(c.isspace() or ord(c) < 32 for c in value.strip()))
    elif kind == "appname":
        ok = isinstance(value, str) and re.fullmatch(r"\w[\w .&'()+\-]{0,78}", value) is not None
    elif kind == "elid":
        ok = isinstance(value, str) and re.fullmatch(r"[A-Za-z]{1,3}\d{1,5}", value) is not None
    elif kind == "selector":
        ok = isinstance(value, str) and 0 < len(value.strip()) <= 500
    elif kind == "tabaction":
        ok = value in {"list", "new", "switch", "close"}
    elif kind == "button":
        ok = value in _BUTTONS
    elif kind == "str_list":
        ok = (
            isinstance(value, (list, tuple))
            and 1 <= len(value) <= MAX_HOTKEY_KEYS
            and all(isinstance(k, str) and k for k in value)
        )
    if not ok:
        raise ActionValidationError(f"{action}: invalid value for {name!r}: {value!r}")


@dataclass(frozen=True)
class Action:
    """A single validated desktop operation.

    Attributes:
        type: What to do.
        params: Operation parameters (strictly validated against the type).
        description: Human-readable intent, shown in logs and approval prompts.
        risk: Declared risk class; non-``NONE`` values force human approval.
    """

    type: ActionType
    params: Mapping[str, Any] = field(default_factory=dict)
    description: str = ""
    risk: Risk = Risk.NONE

    def __post_init__(self) -> None:
        try:
            object.__setattr__(self, "type", ActionType(self.type))
        except ValueError as exc:
            raise ActionValidationError(f"Unknown action type: {self.type!r}") from exc
        try:
            object.__setattr__(self, "risk", Risk(self.risk))
        except ValueError as exc:
            raise ActionValidationError(f"Unknown risk class: {self.risk!r}") from exc
        object.__setattr__(self, "params", dict(self.params))
        self._validate()

    def _validate(self) -> None:
        required, optional = _SPECS[self.type]
        name = self.type.value
        missing = [k for k in required if k not in self.params]
        if missing:
            raise ActionValidationError(f"{name}: missing parameter(s): {', '.join(missing)}")
        unknown = [k for k in self.params if k not in required and k not in optional]
        if unknown:
            raise ActionValidationError(f"{name}: unknown parameter(s): {', '.join(unknown)}")
        for key, value in self.params.items():
            _check_param(name, key, required.get(key) or optional[key], value)
        if self.type is ActionType.SCROLL and ("x" in self.params) != ("y" in self.params):
            raise ActionValidationError("scroll: give both x and y, or neither")
        if self.type is ActionType.WAIT and self.params["seconds"] > MAX_WAIT_SECONDS:
            raise ActionValidationError(f"wait: seconds must be <= {MAX_WAIT_SECONDS}")
        if self.type in _ONE_OF:
            given = [k for k in _ONE_OF[self.type] if k in self.params]
            if len(given) != 1:
                raise ActionValidationError(f"{name}: give exactly one of {', '.join(_ONE_OF[self.type])}")
        if self.type is ActionType.BROWSER_TABS:
            action = self.params["action"]
            if action in {"switch", "close"} and "index" not in self.params:
                raise ActionValidationError(f"{name}: {action} needs an index")
            if "url" in self.params and action != "new":
                raise ActionValidationError(f"{name}: url is only valid with action 'new'")
        if self.type is ActionType.BROWSER_READ and not 100 <= self.params.get("max_chars", 4000) <= 20000:
            raise ActionValidationError(f"{name}: max_chars must be between 100 and 20000")
        for key in ("timeout", "stable_for"):
            if self.params.get(key, 0) > MAX_WAIT_SECONDS:
                raise ActionValidationError(f"{name}: {key} must be <= {MAX_WAIT_SECONDS}")

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Action":
        """Build an action from a flat dict such as ``{"type": "click", "x": 1, "y": 2}``."""
        if "type" not in data:
            raise ActionValidationError("Action is missing 'type'")
        params = {k: v for k, v in data.items() if k not in {"type", "description", "risk"}}
        return cls(
            type=data["type"],  # type: ignore[arg-type]
            params=params,
            description=str(data.get("description", "")),
            risk=data.get("risk", Risk.NONE),  # type: ignore[arg-type]
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialise to the flat dict form accepted by :meth:`from_dict`."""
        out: dict[str, Any] = {"type": self.type.value, **self.params}
        if self.description:
            out["description"] = self.description
        if self.risk is not Risk.NONE:
            out["risk"] = self.risk.value
        return out

    def loggable(self) -> dict[str, Any]:
        """Return a log-safe dict: typed/copied text is never written in clear."""
        out = self.to_dict()
        if "text" in out:
            out["text"] = describe_text(out["text"], bool(self.params.get("sensitive")))
        if "label" in out:
            out["label"] = describe_text(out["label"])
        return out

    def summary(self) -> str:
        """One-line, log-safe description."""
        body = ", ".join(f"{k}={v!r}" for k, v in self.loggable().items() if k != "type")
        return f"{self.type.value}({body})"


@dataclass
class ActionResult:
    """Outcome of a successfully executed action."""

    ok: bool = True
    data: dict[str, Any] = field(default_factory=dict)
    duration_ms: float = 0.0

    def loggable(self, sensitive: bool = False) -> dict[str, Any]:
        """Log-safe view of the result (text payloads are redacted/truncated)."""
        data = dict(self.data)
        if "text" in data and isinstance(data["text"], str):
            data["text"] = describe_text(data["text"], sensitive)
        return {"ok": self.ok, "duration_ms": round(self.duration_ms, 1), "data": data}
