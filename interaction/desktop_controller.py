"""Executes validated :class:`Action` objects against a desktop backend."""

from __future__ import annotations

import time
from typing import Any, Callable

from adapters.base import DesktopBackend
from config.settings import Settings
from core.actions import Action, ActionResult, ActionType
from core.errors import ActionError
from perception.elements import UIElement
from perception.screen_analyzer import ScreenAnalyzer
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
        analyzer: ScreenAnalyzer | None = None,
    ) -> None:
        self.backend = backend
        self.analyzer = analyzer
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
            ActionType.READ_SCREEN: self._read_screen,
            ActionType.FIND_TEXT: self._find_text,
            ActionType.CLICK_TEXT: lambda p: self.click_resolved(self.resolve_target_params(p), p),
            ActionType.WAIT_FOR_TEXT: self._wait_for_text,
            ActionType.WAIT_UNTIL_STABLE: self._wait_until_stable,
        }

    def execute(self, action: Action) -> ActionResult:
        """Run one action; raises on failure (never returns ``ok=False``)."""
        if self.stop:
            self.stop.check()
        started = time.perf_counter()
        data = self._handlers[action.type](dict(action.params)) or {}
        return ActionResult(True, data, (time.perf_counter() - started) * 1000)

    # -- screen understanding ----------------------------------------
    def _need_analyzer(self) -> ScreenAnalyzer:
        if self.analyzer is None:
            raise ActionError("Screen analysis is not configured for this controller")
        return self.analyzer

    def resolve_target(self, action: Action) -> UIElement:
        """Find the single element a ``click_text`` action refers to (does not click)."""
        return self.resolve_target_params(dict(action.params))

    def resolve_target_params(self, p: dict[str, Any]) -> UIElement:
        return self._need_analyzer().resolve_text(
            p["text"], p.get("exact", False), p.get("nth"),
            tuple(p["region"]) if p.get("region") else None,  # type: ignore[arg-type]
        )

    def click_resolved(self, target: UIElement, p: dict[str, Any] | None = None) -> dict[str, Any]:
        """Click exactly ``target`` (so what was validated is what gets clicked)."""
        x, y = target.center
        self.mouse.click(x, y, (p or {}).get("button", "left"))
        return {"target": target.to_dict()}

    def _read_screen(self, p: dict[str, Any]) -> dict[str, Any]:
        analysis = self._need_analyzer().analyze()
        return {"text": analysis.text, "lines": len(analysis.lines),
                "elements": len(analysis.elements), "sources": analysis.sources}

    def _find_text(self, p: dict[str, Any]) -> dict[str, Any]:
        matches = self._need_analyzer().find_text(
            p["text"], p.get("exact", False), tuple(p["region"]) if p.get("region") else None)  # type: ignore[arg-type]
        return {"count": len(matches), "matches": [m.to_dict() for m in matches[:10]]}

    def _wait_for_text(self, p: dict[str, Any]) -> dict[str, Any]:
        matches = self._need_analyzer().wait_for_text(
            p["text"], p.get("timeout", 10.0), p.get("gone", False), p.get("exact", False))
        return {"count": len(matches), "matches": [m.to_dict() for m in matches[:10]]}

    def _wait_until_stable(self, p: dict[str, Any]) -> dict[str, Any]:
        result = self._need_analyzer().wait_until_stable(
            p.get("stable_for", 0.8), p.get("timeout", 10.0))
        if not result.stable:
            raise ActionError(f"Screen did not settle within {p.get('timeout', 10.0):g}s")
        return {"elapsed": round(result.elapsed, 2), "polls": result.polls}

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
