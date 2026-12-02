"""Emergency stop.

Sources that can trigger it:
  * programmatically (``trigger()``): used by the API in Phase 6 and by Ctrl+C handling;
  * a stop file on disk (``python main.py stop`` from another terminal);
  * the mouse thrown into any screen corner, noticed by :class:`CornerWatcher` within ~50 ms
    (even during a wait), plus PyAutoGUI's own fail-safe translated by the backend.

The orchestrator and the desktop controller call :meth:`check` before every action and
inside every wait, so a stop takes effect within ~50 ms between actions.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Callable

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


class CornerWatcher:
    """Triggers the emergency stop when the pointer rests in a corner of the screen.

    PyAutoGUI's built-in fail-safe is only evaluated when the *next* PyAutoGUI call runs, so
    it cannot interrupt a ``wait`` or OCR polling (and it is documented as covering the
    top-left corner only). This watcher polls the pointer instead, so a stop is immediate
    and works for all four corners.
    """

    def __init__(
        self, stop: EmergencyStop, position: Callable[[], tuple[int, int]],
        size: tuple[int, int], interval: float = 0.05,
    ) -> None:
        self._stop = stop
        self._position = position
        self._size = size
        self._interval = interval
        self._quit = threading.Event()
        self._thread = threading.Thread(target=self._run, name="corner-watcher", daemon=True)

    @staticmethod
    def in_corner(pos: tuple[float, float], size: tuple[int, int]) -> bool:
        """True if ``pos`` is on the corner pixel of a ``size`` (width, height) display."""
        x, y = round(pos[0]), round(pos[1])
        w, h = size
        return (x <= 0 or x >= w - 1) and (y <= 0 or y >= h - 1)

    def _run(self) -> None:
        while not self._quit.wait(self._interval):
            try:
                if self.in_corner(self._position(), self._size):
                    self._stop.trigger("mouse moved to a screen corner (fail-safe)")
                    return
            except Exception:  # noqa: BLE001 - a flaky position read must not kill the watcher
                continue

    def start(self) -> "CornerWatcher":
        self._thread.start()
        return self

    def close(self) -> None:
        """Stop watching (idempotent)."""
        self._quit.set()
        if self._thread.is_alive():
            self._thread.join(timeout=1.0)
