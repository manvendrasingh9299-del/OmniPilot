"""Executes validated :class:`Action` objects against a desktop backend."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable

from adapters.base import DesktopBackend
from config.settings import Settings
from core.actions import Action, ActionResult, ActionType
from core.errors import ActionError
from perception.elements import UIElement
from perception.screen_analyzer import ScreenAnalyzer
from interaction.clipboard import Clipboard
from interaction.file_ops import FileOps
from interaction.keyboard import Keyboard
from interaction.mouse import Mouse
from interaction.window_manager import WindowManager
from perception.screenshot import ScreenshotService
from security.emergency_stop import EmergencyStop

if TYPE_CHECKING:
    from browser.browser_manager import BrowserManager

APP_SETTLE_SECONDS = 0.8


@dataclass(frozen=True)
class Resolution:
    """A click/fill/key target that has been uniquely identified, ready to be judged and acted on."""

    label: str            # what the safety rules read
    kind: str             # element kind (e.g. password) for the validator
    fingerprint: tuple    # compared again after a human approves
    payload: Any          # what execute_resolved needs


class DesktopController:
    """Single entry point for performing actions. Synchronous and thread-safe to call."""

    def __init__(
        self,
        backend: DesktopBackend,
        settings: Settings,
        stop: EmergencyStop | None = None,
        screenshots: ScreenshotService | None = None,
        analyzer: ScreenAnalyzer | None = None,
        browser: "BrowserManager | None" = None,
        files: FileOps | None = None,
    ) -> None:
        self.backend = backend
        self.analyzer = analyzer
        self.browser = browser
        self.files = files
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
            ActionType.OPEN_APP: self._open_app,
            ActionType.OPEN_PATH: lambda p: self._files().open_path(p["path"]),
            ActionType.LIST_DIR: lambda p: self._files().list_dir(p["path"]),
            ActionType.MAKE_FOLDER: lambda p: self._files().make_folder(p["path"]),
            ActionType.MOVE_PATH: lambda p: self._files().move_path(p["src"], p["dst"]),
            ActionType.BROWSER_GOTO: lambda p: self._browser().goto(p["url"]),
            ActionType.BROWSER_READ: lambda p: self._browser().read(p.get("selector"), p.get("max_chars", 4000)),
            ActionType.BROWSER_TABS: lambda p: self._browser().tabs(p["action"], p.get("index"), p.get("url")),
            ActionType.BROWSER_WAIT: lambda p: self._browser().wait(
                p.get("text"), p.get("selector"), p.get("gone", False), p.get("timeout", 10.0)),
            ActionType.BROWSER_BACK: lambda p: self._browser().back(),
            ActionType.BROWSER_SCREENSHOT: lambda p: self._browser().screenshot(p.get("label", "browser")),
            ActionType.BROWSER_CLOSE: lambda p: self._browser().close(),
        }

    def execute(self, action: Action) -> ActionResult:
        """Run one action; raises on failure (never returns ``ok=False``).

        This is the unchecked low level: callers that need the safety layer go through the
        orchestrator. Actions that act on a resolved target resolve it here when run directly.
        """
        if self.stop:
            self.stop.check()
        started = time.perf_counter()
        if action.type in self._HANDLERS_NEEDING_TARGET:
            resolution = self.resolve(action)
            if resolution is not None:
                return self.execute_resolved(action, resolution)
        data = self._handlers[action.type](dict(action.params)) or {}
        return ActionResult(True, data, (time.perf_counter() - started) * 1000)

    # -- resolved targets ---------------------------------------------
    _HANDLERS_NEEDING_TARGET = frozenset({
        ActionType.CLICK_TEXT, ActionType.BROWSER_CLICK, ActionType.BROWSER_FILL, ActionType.BROWSER_PRESS,
    })

    def resolve(self, action: Action) -> Resolution | None:
        """Identify the single target of a click/fill/Enter without acting; None if none is needed."""
        kind, params = action.type, dict(action.params)
        if kind is ActionType.CLICK_TEXT:
            element = self.resolve_target(action)
            return Resolution(element.label, "", ("center", *element.center), element)
        if kind in {ActionType.BROWSER_CLICK, ActionType.BROWSER_FILL}:
            # For a fill, "text" is what to TYPE, so it can never name the element.
            keys = ("id", "text", "selector") if kind is ActionType.BROWSER_CLICK else ("id", "label", "selector")
            by = next(k for k in keys if k in params)
            found = self._browser().resolve(params, by)
            return Resolution(found.risk_label, found.kind, ("dom", *found.fingerprint), found)
        if kind is ActionType.BROWSER_PRESS and params["key"].strip().lower() in {"enter", "return"}:
            label = self._browser().enter_label()
            return Resolution(label, "", ("enter", label), None)
        return None

    @staticmethod
    def same_target(a: Resolution, b: Resolution) -> bool:
        """True if two resolutions point at the same thing (screen points may drift a few pixels)."""
        if a.fingerprint[0] == "center" and b.fingerprint[0] == "center":
            return all(abs(x - y) <= 5 for x, y in zip(a.fingerprint[1:], b.fingerprint[1:]))
        return a.fingerprint == b.fingerprint

    def execute_resolved(self, action: Action, resolution: Resolution) -> ActionResult:
        """Act on exactly the target that was judged (and, if needed, approved)."""
        if self.stop:
            self.stop.check()
        started = time.perf_counter()
        kind, params = action.type, dict(action.params)
        if kind is ActionType.CLICK_TEXT:
            data = self.click_resolved(resolution.payload, params)
        elif kind is ActionType.BROWSER_CLICK:
            data = self._browser().click(resolution.payload, bool(params.get("download")))
        elif kind is ActionType.BROWSER_FILL:
            data = self._browser().fill(resolution.payload, params["text"])
        else:
            data = self._browser().press(params["key"])
        return ActionResult(True, data, (time.perf_counter() - started) * 1000)

    def _browser(self) -> "BrowserManager":
        if self.browser is None:
            raise ActionError("Browser automation is not configured for this controller")
        return self.browser

    def _files(self) -> FileOps:
        if self.files is None:
            raise ActionError("File operations are not configured for this controller")
        return self.files

    def _open_app(self, p: dict[str, Any]) -> dict[str, Any]:
        self.backend.open_app(p["name"])
        self._wait(APP_SETTLE_SECONDS)                       # let the app come to the front
        window = self.windows.active_window()
        return {"opened": p["name"], "frontmost": window.app_name if window else None}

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
