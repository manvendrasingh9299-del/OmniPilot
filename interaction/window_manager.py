"""Window / application awareness (Phase 1: frontmost window only)."""

from __future__ import annotations

from adapters.base import DesktopBackend, WindowInfo


class WindowManager:
    """Reports which app is in front. Switching and focusing arrive in Phase 4."""

    def __init__(self, backend: DesktopBackend) -> None:
        self._backend = backend

    def active_window(self) -> WindowInfo | None:
        """Frontmost window, or ``None`` when the platform cannot report it."""
        return self._backend.active_window()
