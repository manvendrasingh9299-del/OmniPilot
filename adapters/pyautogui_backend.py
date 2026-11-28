"""Real-desktop backend built on PyAutoGUI, Pillow and pyperclip.

Works on macOS, Windows and Linux (X11). Platform-specific extras (frontmost-app
detection, permission checks) live in subclasses such as ``adapters.macos``.

NOTE: this module cannot be exercised in headless CI; it must be verified on a real
desktop with ``python main.py doctor`` and the smoke-test task files.
"""

from __future__ import annotations

import sys
import time
from contextlib import contextmanager
from typing import Any, Iterator, Sequence

from PIL import Image

from adapters.base import DesktopBackend, DisplayInfo, MouseButton
from core.errors import BackendError, EmergencyStopError


class PyAutoGUIBackend(DesktopBackend):
    """Drive the real mouse, keyboard and screen."""

    name = "pyautogui"

    def __init__(self, failsafe: bool = True) -> None:
        try:
            import pyautogui  # imported lazily: it needs a display and OS permissions
        except Exception as exc:  # noqa: BLE001 - any import-time failure is a backend failure
            raise BackendError(
                f"PyAutoGUI is unavailable ({exc}). Install it with "
                "`pip install pyautogui` and make sure a graphical session is running."
            ) from exc
        self._pg: Any = pyautogui
        self._pg.FAILSAFE = failsafe
        self._pg.PAUSE = 0.0
        self._displays: list[DisplayInfo] | None = None

    @contextmanager
    def _guard(self) -> Iterator[None]:
        """Translate PyAutoGUI's fail-safe corner trip into an emergency stop."""
        try:
            yield
        except self._pg.FailSafeException as exc:
            raise EmergencyStopError(
                "PyAutoGUI fail-safe triggered (mouse moved to a screen corner)"
            ) from exc

    # -- displays and capture -----------------------------------------
    def displays(self) -> list[DisplayInfo]:
        if self._displays is None:
            with self._guard():
                logical = self._pg.size()
                pixels = self._pg.screenshot()
            scale = round(pixels.width / logical.width, 3)
            self._displays = [DisplayInfo(0, 0, 0, logical.width, logical.height, scale, True)]
        return list(self._displays)

    def capture(self, display_index: int | None = None) -> Image.Image:
        if display_index not in (None, 0):
            raise BackendError("Only the primary display (index 0) is supported in Phase 1")
        with self._guard():
            return self._pg.screenshot()

    # -- mouse ---------------------------------------------------------
    def mouse_position(self) -> tuple[int, int]:
        pos = self._pg.position()
        return int(pos.x), int(pos.y)

    def move_to(self, x: int, y: int, duration: float = 0.0) -> None:
        with self._guard():
            self._pg.moveTo(x, y, duration=duration)

    def click(self, x: int, y: int, button: MouseButton = "left", clicks: int = 1) -> None:
        with self._guard():
            self._pg.click(x=x, y=y, button=button, clicks=clicks, interval=0.1)

    def drag(self, x, y, to_x, to_y, duration=0.3, button="left") -> None:  # type: ignore[no-untyped-def]
        with self._guard():
            self._pg.moveTo(x, y)
            self._pg.dragTo(to_x, to_y, duration=max(duration, 0.1), button=button)

    def scroll(self, amount: int, x: int | None = None, y: int | None = None) -> None:
        with self._guard():
            self._pg.scroll(amount, x=x, y=y)

    # -- keyboard ------------------------------------------------------
    def type_text(self, text: str, interval: float = 0.0) -> None:
        with self._guard():
            if text.isascii():
                self._pg.write(text, interval=interval)
                return
        # PyAutoGUI cannot type non-ASCII characters; paste them instead and restore
        # whatever was on the clipboard.
        previous = self.get_clipboard()
        try:
            self.set_clipboard(text)
            modifier = "command" if sys.platform == "darwin" else "ctrl"
            self.hotkey([modifier, "v"])
            time.sleep(0.15)
        finally:
            self.set_clipboard(previous)

    def press(self, key: str) -> None:
        with self._guard():
            self._pg.press(key)

    def hotkey(self, keys: Sequence[str]) -> None:
        with self._guard():
            self._pg.hotkey(*keys)

    # -- clipboard -----------------------------------------------------
    def _pyperclip(self) -> Any:
        try:
            import pyperclip
        except ImportError as exc:
            raise BackendError("pyperclip is not installed: `pip install pyperclip`") from exc
        return pyperclip

    def get_clipboard(self) -> str:
        try:
            return str(self._pyperclip().paste())
        except BackendError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise BackendError(f"Could not read the clipboard: {exc}") from exc

    def set_clipboard(self, text: str) -> None:
        try:
            self._pyperclip().copy(text)
        except BackendError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise BackendError(f"Could not write the clipboard: {exc}") from exc
