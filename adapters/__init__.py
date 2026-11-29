"""Platform adapters. Use :func:`create_backend` to obtain the right one."""

from __future__ import annotations

import sys

from adapters.base import DesktopBackend
from core.errors import BackendError


def create_backend(
    name: str = "auto", failsafe: bool = True, key_delay: float = 0.1,
    paste_restore_delay: float = 0.6,
) -> DesktopBackend:
    """Instantiate a backend by name (``auto``, ``mock`` or ``pyautogui``)."""
    if name == "mock":
        from adapters.mock import MockBackend

        return MockBackend()
    if name in {"auto", "pyautogui"}:
        if sys.platform == "darwin" and name == "auto":
            from adapters.macos import MacOSBackend

            return MacOSBackend(failsafe, key_delay, paste_restore_delay)
        from adapters.pyautogui_backend import PyAutoGUIBackend

        return PyAutoGUIBackend(failsafe, key_delay, paste_restore_delay)
    raise BackendError(f"Unknown backend: {name!r}")
