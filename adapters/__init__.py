"""Platform adapters. Use :func:`create_backend` to obtain the right one."""

from __future__ import annotations

import sys

from adapters.base import DesktopBackend
from core.errors import BackendError


def create_backend(name: str = "auto", failsafe: bool = True) -> DesktopBackend:
    """Instantiate a backend by name (``auto``, ``mock`` or ``pyautogui``)."""
    if name == "mock":
        from adapters.mock import MockBackend

        return MockBackend()
    if name in {"auto", "pyautogui"}:
        if sys.platform == "darwin" and name == "auto":
            from adapters.macos import MacOSBackend

            return MacOSBackend(failsafe=failsafe)
        from adapters.pyautogui_backend import PyAutoGUIBackend

        return PyAutoGUIBackend(failsafe=failsafe)
    raise BackendError(f"Unknown backend: {name!r}")
