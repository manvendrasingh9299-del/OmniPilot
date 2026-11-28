"""Executes validated :class:`Action` objects against a desktop backend."""

from __future__ import annotations

import time
from typing import Any, Callable

from adapters.base import DesktopBackend
from config.settings import Settings
from core.actions import Action, ActionResult, ActionType
from interaction.clipboard import Clipboard
from interaction.keyboard import Keyboard
from interaction.mouse import Mouse
from interaction.window_manager import WindowManager
from perception.screenshot import ScreenshotService
from security.emergency_stop import EmergencyStop


class DesktopController:
    """Single entry point for performing actions. Synchronous and thread-safe to call."""

    def __init__(
        self,
        backend: DesktopBackend,
        settings: Settings,
        stop: EmergencyStop | None = None,
        screenshots: ScreenshotService | None = None,
    ) -> None:
        self.backend = backend
        self.settings = settings
        self.stop = stop
        self.screenshots = screenshots or ScreenshotService(backend, settings.screenshot_dir)
        self.mouse = Mouse(backend, settings.move_duration)
        self.keyboard = Keyboard(backend, settings.type_interval)
        self.clipboard = Clipboard(backend)
        self.windows = WindowManager(backend)
        self._handlers: dict[ActionType, Callable[[dict[str, Any]], dict[str, Any] | None]] = {
            ActionType.MOVE: lambda p: self.mouse.move(p["x"], p["y"], p.get("duration")),
            ActionType.CLICK: lambda p: self.mouse.click(p["x"], p["y"], p.get("button", "left")),
            ActionType.DOUBLE_CLICK: lambda p: self.mouse.double_click(p["x"], p["y"]),
            ActionType.RIGHT_CLICK: lambda p: self.mouse.right_click(p["x"], p["y"]),
            ActionType.DRAG: lambda p: self.mouse.drag(
                p["x"], p["y"], p["to_x"], p["to_y"], p.get("duration"), p.get("button", "left")
            ),
            ActionType.SCROLL: lambda p: self.mouse.scroll(p["amount"], p.get("x"), p.get("y")),
            ActionType.TYPE_TEXT: lambda p: self.keyboard.type_text(p["text"], p.get("interval")),
            ActionType.PRESS: lambda p: self.keyboard.press(p["key"]),
            ActionType.HOTKEY: lambda p: self.keyboard.hotkey(p["keys"]),
            ActionType.WAIT: lambda p: self._wait(p["seconds"]),
            ActionType.SCREENSHOT: self._screenshot,
            ActionType.GET_CLIPBOARD: lambda p: {"text": self.clipboard.get()},
            ActionType.SET_CLIPBOARD: lambda p: self.clipboard.set(p["text"]),
        }

    def execute(self, action: Action) -> ActionResult:
        """Run one action; raises on failure (never returns ``ok=False``)."""
        if self.stop:
            self.stop.check()
        started = time.perf_counter()
        data = self._handlers[action.type](dict(action.params)) or {}
        return ActionResult(True, data, (time.perf_counter() - started) * 1000)

    def _wait(self, seconds: float) -> None:
        """Sleep, but wake immediately if the emergency stop fires."""
        deadline = time.monotonic() + seconds
        while (remaining := deadline - time.monotonic()) > 0:
            if self.stop:
                self.stop.check()
            time.sleep(min(0.05, remaining))

    def _screenshot(self, params: dict[str, Any]) -> dict[str, Any]:
        shot = self.screenshots.capture(
            display_index=params.get("display", self.settings.display_index),
            save=True,
            label=params.get("label", "screenshot"),
        )
        return {
            "path": str(shot.path), "width": shot.image.width, "height": shot.image.height,
            "scale": round(shot.scale_x, 3),
        }
