"""Real-desktop backend built on PyAutoGUI, Pillow and pyperclip.

Works on macOS, Windows and Linux (X11). Platform-specific extras (frontmost-app
detection, permission checks) live in subclasses such as ``adapters.macos``.

NOTE: this module cannot be exercised in headless CI; it must be verified on a real
desktop with ``python main.py doctor`` and the smoke-test task files.
"""

from __future__ import annotations

import os
import subprocess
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

    def __init__(self, failsafe: bool = True, key_delay: float = 0.1,
                 paste_restore_delay: float = 0.6) -> None:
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
        self._key_delay = key_delay
        self._restore_delay = paste_restore_delay

    @contextmanager
    def _guard(self) -> Iterator[None]:
        """Translate PyAutoGUI's own fail-safe trip into an emergency stop (the orchestrator's
        CornerWatcher covers all four corners and waits; this is the second layer)."""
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
        # PyAutoGUI cannot type non-ASCII characters, so paste them via the clipboard and then
        # put the user's clipboard back. Two timing details were found on a real Mac:
        #  * the shortcut must hold its keys (see hotkey), or Cmd+V degrades to a plain "v";
        #  * pasting is asynchronous: the target app reads the clipboard some time after the
        #    keystroke, so restoring it immediately makes the app paste the OLD contents.
        previous = self.get_clipboard()
        try:
            self.set_clipboard(text)
            self._wait_for_clipboard(text)
            modifier = "command" if sys.platform == "darwin" else "ctrl"
            self.hotkey([modifier, "v"])
            time.sleep(self._restore_delay)
        finally:
            self.set_clipboard(previous)

    def _wait_for_clipboard(self, text: str) -> None:
        """Wait (up to ~1 s) until the clipboard really holds ``text``; never paste anything else."""
        for _ in range(50):
            if self.get_clipboard() == text:
                return
            time.sleep(0.02)
        raise BackendError("The clipboard did not accept the text; refusing to paste something else")

    def press(self, key: str) -> None:
        with self._guard():
            self._pg.press(key)

    def hotkey(self, keys: Sequence[str]) -> None:
        """Press a shortcut, holding each key for ``key_delay`` seconds.

        macOS tends to ignore a modifier that is pressed and released in the same instant,
        which turned Cmd+V into a plain "v". Keys are always released, even on failure, so a
        modifier can never be left stuck down.
        """
        pressed: list[str] = []
        try:
            with self._guard():
                for key in keys:
                    self._pg.keyDown(key)
                    pressed.append(key)
                    time.sleep(self._key_delay)
        finally:
            for key in reversed(pressed):
                try:
                    self._pg.keyUp(key)
                except Exception:  # noqa: BLE001 - keep releasing the rest
                    pass
                time.sleep(self._key_delay)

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

    # -- files ---------------------------------------------------------
    def open_path(self, path: str) -> None:
        """Open a file or folder with the system default (list arguments, never a shell)."""
        if sys.platform == "win32":
            os.startfile(path)  # type: ignore[attr-defined]  # noqa: S606
            return
        command = ["open", path] if sys.platform == "darwin" else ["xdg-open", path]
        try:
            proc = subprocess.run(command, capture_output=True, text=True, timeout=15, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise BackendError(f"Could not open the file: {exc}") from None
        if proc.returncode != 0:
            raise BackendError(f"Could not open the file: {proc.stderr.strip()[:200] or 'unknown error'}")
