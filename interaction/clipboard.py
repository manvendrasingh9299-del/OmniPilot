"""Clipboard access."""

from __future__ import annotations

from adapters.base import DesktopBackend


class Clipboard:
    """Read and write the system clipboard (text only)."""

    def __init__(self, backend: DesktopBackend) -> None:
        self._backend = backend

    def get(self) -> str:
        return self._backend.get_clipboard()

    def set(self, text: str) -> None:
        self._backend.set_clipboard(text)
