"""In-memory desktop used for tests and ``--backend mock`` dry runs.

It records every input event, keeps a virtual clipboard, renders a canvas that
screenshots are taken from, and supports failure injection for recovery testing.
"""

from __future__ import annotations

from typing import Any, Sequence

from PIL import Image, ImageDraw, ImageFont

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
        self.apps = ["Finder", "Safari", "TextEdit"]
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

    @staticmethod
    def _font(size_px: int) -> ImageFont.ImageFont:
        for name in ("DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                     "/System/Library/Fonts/Supplemental/Arial.ttf", "Arial.ttf"):
            try:
                return ImageFont.truetype(name, size_px)
            except OSError:
                continue
        return ImageFont.load_default(size=size_px)

    def _px(self, display: int, *values: float) -> list[int]:
        s = self._displays[display].scale
        return [round(v * s) for v in values]

    def draw_text(self, text: str, x: int, y: int, size: int = 16,
                  fill: tuple[int, int, int] = (20, 20, 20), display: int = 0) -> None:
        """Draw text at a logical position (``size`` in logical points)."""
        px, py, ps = self._px(display, x, y, size)
        ImageDraw.Draw(self._canvas(display)).text((px, py), text, fill=fill, font=self._font(ps))

    def draw_button(self, label: str, x: int, y: int, w: int, h: int, display: int = 0,
                    fill: tuple[int, int, int] = (40, 100, 220)) -> None:
        """Draw a filled, labelled button (logical coordinates)."""
        left, top, width, height = self._px(display, x, y, w, h)
        draw = ImageDraw.Draw(self._canvas(display))
        draw.rounded_rectangle((left, top, left + width, top + height), radius=height // 6, fill=fill)
        font = self._font(round(height * 0.45))
        box = draw.textbbox((0, 0), label, font=font)
        tx = left + (width - (box[2] - box[0])) // 2 - box[0]
        ty = top + (height - (box[3] - box[1])) // 2 - box[1]
        draw.text((tx, ty), label, fill=(255, 255, 255), font=font)

    def draw_text_field(self, x: int, y: int, w: int, h: int, text: str = "", display: int = 0) -> None:
        """Draw a white input box with a dark border and optional text."""
        left, top, width, height = self._px(display, x, y, w, h)
        draw = ImageDraw.Draw(self._canvas(display))
        draw.rectangle((left, top, left + width, top + height), fill=(255, 255, 255), outline=(90, 90, 90), width=2)
        if text:
            font = self._font(round(height * 0.5))
            draw.text((left + height // 4, top + height // 5), text, fill=(30, 30, 30), font=font)

    def draw_checkbox(self, x: int, y: int, size: int = 18, checked: bool = False, display: int = 0) -> None:
        left, top, side = self._px(display, x, y, size)
        draw = ImageDraw.Draw(self._canvas(display))
        draw.rectangle((left, top, left + side, top + side), fill=(255, 255, 255), outline=(90, 90, 90), width=2)
        if checked:
            draw.line((left + side // 5, top + side // 2, left + side * 2 // 5, top + side * 4 // 5), fill=(40, 100, 220), width=3)
            draw.line((left + side * 2 // 5, top + side * 4 // 5, left + side * 4 // 5, top + side // 5), fill=(40, 100, 220), width=3)

    def draw_panel(self, x: int, y: int, w: int, h: int, fill: tuple[int, int, int] = (250, 250, 250),
                   outline: tuple[int, int, int] = (150, 150, 150), display: int = 0) -> None:
        left, top, width, height = self._px(display, x, y, w, h)
        ImageDraw.Draw(self._canvas(display)).rectangle(
            (left, top, left + width, top + height), fill=fill, outline=outline, width=2)

    def fill_screen(self, color: tuple[int, int, int], display: int = 0) -> None:
        self._canvas(display).paste(color, (0, 0, *self._canvas(display).size))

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

    def open_app(self, name: str) -> None:
        self._do("open_app", name)
        self._window = WindowInfo(name, "")
        if name not in self.apps:
            self.apps.append(name)

    def list_apps(self) -> list[str]:
        self._do("list_apps")
        return list(self.apps)

    def open_path(self, path: str) -> None:
        self._do("open_path", path)

    def active_window(self) -> WindowInfo | None:
        return self._window

    def check_permissions(self) -> list[PermissionIssue]:
        return list(self._permission_issues)
