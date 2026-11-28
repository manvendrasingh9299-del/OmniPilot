"""Keyboard control with key-name normalisation."""

from __future__ import annotations

from adapters.base import DesktopBackend
from core.actions import MAX_TEXT_LENGTH
from core.errors import ActionError
from core.keys import normalize_combo, normalize_key


class Keyboard:
    """Typing, single key presses and shortcuts."""

    def __init__(self, backend: DesktopBackend, type_interval: float = 0.02) -> None:
        self._backend = backend
        self._type_interval = type_interval

    def type_text(self, text: str, interval: float | None = None) -> None:
        if len(text) > MAX_TEXT_LENGTH:
            raise ActionError(f"Text is too long ({len(text)} > {MAX_TEXT_LENGTH} characters)")
        self._backend.type_text(text, self._type_interval if interval is None else interval)

    def press(self, key: str) -> None:
        self._backend.press(normalize_key(key))

    def hotkey(self, keys: list[str] | tuple[str, ...]) -> None:
        self._backend.hotkey(list(normalize_combo(keys)))
