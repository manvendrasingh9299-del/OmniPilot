"""Emergency stop.

Sources that can trigger it:
  * programmatically (``trigger()``): used by the API in Phase 6 and by Ctrl+C handling;
  * a stop file on disk (``python main.py stop`` from another terminal);
  * PyAutoGUI's fail-safe (mouse thrown into a screen corner), translated by the backend.

The orchestrator and the desktop controller call :meth:`check` before every action and
inside every wait, so a stop takes effect within ~50 ms between actions.
"""

from __future__ import annotations

import threading
from pathlib import Path

from core.errors import EmergencyStopError


class EmergencyStop:
    """Thread-safe, sticky stop flag."""

    def __init__(self, stop_file: Path | None = None) -> None:
        self._event = threading.Event()
        self._reason = ""
        self._stop_file = Path(stop_file) if stop_file else None

    @property
    def is_set(self) -> bool:
        """True if a stop has been requested (also detects the stop file)."""
        if not self._event.is_set() and self._stop_file and self._stop_file.exists():
            self.trigger(f"stop file present: {self._stop_file}")
        return self._event.is_set()

    @property
    def reason(self) -> str:
        return self._reason

    def trigger(self, reason: str = "manual") -> None:
        """Request an immediate stop. Safe to call from any thread or signal handler."""
        if not self._event.is_set():
            self._reason = reason
        self._event.set()

    def check(self) -> None:
        """Raise :class:`EmergencyStopError` if a stop is active."""
        if self.is_set:
            raise EmergencyStopError(self._reason or "emergency stop")

    def reset(self) -> None:
        """Clear the stop (and delete the stop file). Must be called explicitly."""
        self._event.clear()
        self._reason = ""
        if self._stop_file and self._stop_file.exists():
            self._stop_file.unlink()
