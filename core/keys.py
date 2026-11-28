"""Keyboard key-name normalisation shared by the interaction and security layers."""

from __future__ import annotations

from core.errors import ActionValidationError

_ALIASES = {
    "cmd": "command", "⌘": "command", "meta": "command", "super": "command",
    "win": "winleft", "windows": "winleft",
    "control": "ctrl", "ctl": "ctrl", "⌃": "ctrl",
    "opt": "option", "⌥": "option",
    "⇧": "shift",
    "esc": "escape", "return": "enter", "del": "delete", "bksp": "backspace",
    "spacebar": "space", "pgup": "pageup", "pgdn": "pagedown", "pgdown": "pagedown",
    "arrowup": "up", "arrowdown": "down", "arrowleft": "left", "arrowright": "right",
}

_NAMED = {
    "enter", "tab", "space", "escape", "backspace", "delete", "home", "end",
    "pageup", "pagedown", "up", "down", "left", "right", "shift", "ctrl", "alt",
    "option", "command", "winleft", "winright", "capslock", "insert", "printscreen",
    "volumeup", "volumedown", "volumemute",
} | {f"f{i}" for i in range(1, 25)}


def normalize_key(key: str) -> str:
    """Return the canonical lowercase name for ``key``.

    Raises:
        ActionValidationError: if the key name is not recognised.
    """
    if not isinstance(key, str):
        raise ActionValidationError(f"Key must be a string, got {type(key).__name__}")
    if key == " ":
        return "space"
    k = key.strip().lower()
    k = _ALIASES.get(k, k)
    if len(k) == 1 or k in _NAMED:
        return k
    raise ActionValidationError(f"Unknown key name: {key!r}")


def normalize_combo(keys: list[str] | tuple[str, ...]) -> tuple[str, ...]:
    """Normalise every key in a shortcut, preserving order."""
    return tuple(normalize_key(k) for k in keys)
