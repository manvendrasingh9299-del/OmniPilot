"""In-memory desktop used for tests and ``--backend mock`` dry runs.

It records every input event, keeps a virtual clipboard, renders a canvas that
screenshots are taken from, and supports failure injection for recovery testing.
"""

from __future__ import annotations

from typing import Any, Sequence

from PIL import Image, ImageDraw

from adapters.base import (
    DesktopBackend, DisplayInfo, MouseButton, PermissionIssue, WindowInfo,
)
from core.errors import BackendError


class MockBackend(DesktopBackend):
    """A fake desktop. Never touches the real screen, mouse or keyboard."""

    name = "mock"

    def __init__(
        self,
        width: int = 1440,
        height: int = 900,
        scale: float = 2.0,
        active_app: str | None = "MockApp",
        active_title: str = "Untitled",
        displays: list[DisplayInfo] | None = None,
        permission_issues: list[PermissionIssue] | None = None,
    ) -> None:
        self._displays = displays or [DisplayInfo(0, 0, 0, width, height, scale, True)]
        self._canvases: dict[int, Image.Image] = {}
        self._pos = (self._displays[0].width // 2, self._displays[0].height // 2)
        self._window = WindowInfo(active_app, active_title) if active_app else None
        self._permission_issues = permission_issues or []
        self._failures: dict[str, list[Exception]] = {}
        self.events: list[tuple[Any, ...]] = []
        self.clipboard = ""
        self.typed: list[str] = []

    # -- test helpers -------------------------------------------------
    def set_active_window(self, app_name: str | None, title: str = "") -> None:
        self._window = WindowInfo(app_name, title) if app_name else None

    def inject_failure(self, op: str, exc: Exception | None = None, times: int = 1) -> None:
        """Make the next ``times`` calls of ``op`` raise ``exc`` (default BackendError)."""
        self._failures.setdefault(op, []).extend(
            [exc or BackendError(f"injected failure in {op}")] * times
        )

    def draw_button(self, label: str, x: int, y: int, w: int, h: int, display: int = 0) -> None:
        """Draw a labelled rectangle (logical coordinates) onto the virtual screen."""
        info = self._displays[display]
        s = info.scale
        draw = ImageDraw.Draw(self._canvas(display))
        box = (x * s, y * s, (x + w) * s, (y + h) * s)
        draw.rectangle(box, fill=(60, 120, 220), outline=(0, 0, 0))
        draw.text((box[0] + 8, box[1] + 8), label, fill=(255, 255, 255))

    def events_of(self, op: str) -> list[tuple[Any, ...]]:
        return [e for e in self.events if e[0] == op]

    # -- internals ----------------------------------------------------
    def _canvas(self, index: int) -> Image.Image:
        if index not in self._canvases:
            info = self._displays[index]
            size = (round(info.width * info.scale), round(info.height * info.scale))
            self._canvases[index] = Image.new("RGB", size, (235, 235, 235))
        return self._canvases[index]

    def _do(self, op: str, *args: Any) -> None:
        queue = self._failures.get(op)
        if queue:
            raise queue.pop(0)
        self.events.append((op, *args))

    # -- DesktopBackend -----------------------------------------------
    def displays(self) -> list[DisplayInfo]:
        return list(self._displays)

    def capture(self, display_index: int | None = None) -> Image.Image:
        index = 0 if display_index is None else display_index
        if not 0 <= index < len(self._displays):
            raise BackendError(f"No display with index {index}")
        self._do("capture", index)
        return self._canvas(index).copy()

    def mouse_position(self) -> tuple[int, int]:
        return self._pos

    def move_to(self, x: int, y: int, duration: float = 0.0) -> None:
        self._do("move_to", x, y)
        self._pos = (x, y)

    def click(self, x: int, y: int, button: MouseButton = "left", clicks: int = 1) -> None:
        self._do("click", x, y, button, clicks)
        self._pos = (x, y)

    def drag(self, x, y, to_x, to_y, duration=0.3, button="left") -> None:  # type: ignore[no-untyped-def]
        self._do("drag", x, y, to_x, to_y, button)
        self._pos = (to_x, to_y)

    def scroll(self, amount: int, x: int | None = None, y: int | None = None) -> None:
        self._do("scroll", amount, x, y)

    def type_text(self, text: str, interval: float = 0.0) -> None:
        self._do("type_text", text)
        self.typed.append(text)

    def press(self, key: str) -> None:
        self._do("press", key)

    def hotkey(self, keys: Sequence[str]) -> None:
        self._do("hotkey", tuple(keys))

    def get_clipboard(self) -> str:
        self._do("get_clipboard")
        return self.clipboard

    def set_clipboard(self, text: str) -> None:
        self._do("set_clipboard", text)
        self.clipboard = text

    def active_window(self) -> WindowInfo | None:
        return self._window

    def check_permissions(self) -> list[PermissionIssue]:
        return list(self._permission_issues)
