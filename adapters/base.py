"""Abstract desktop backend.

All OS-specific behaviour lives behind :class:`DesktopBackend`. The rest of the
application only ever talks to this interface, so Windows/Linux/macOS support and the
mock backend used in tests are interchangeable.

Coordinate convention: every x/y exchanged with a backend is in *logical points* in a
global desktop space (what PyAutoGUI uses). Screenshots are returned in *physical
pixels*; on a Retina display that is ``scale`` (usually 2.0) times larger. Use
:class:`perception.screenshot.Screenshot` to convert between the two.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Literal, Sequence

from PIL import Image

MouseButton = Literal["left", "right", "middle"]


@dataclass(frozen=True)
class DisplayInfo:
    """A connected monitor, in logical points."""

    index: int
    left: int
    top: int
    width: int
    height: int
    scale: float = 1.0
    primary: bool = False

    def contains(self, x: int, y: int) -> bool:
        """True if the logical point lies on this display."""
        return self.left <= x < self.left + self.width and self.top <= y < self.top + self.height


@dataclass(frozen=True)
class WindowInfo:
    """The frontmost window/application."""

    app_name: str
    title: str = ""


@dataclass(frozen=True)
class PermissionIssue:
    """A missing OS permission or dependency, with instructions to fix it."""

    name: str
    message: str
    fix: str = ""


class DesktopBackend(ABC):
    """Everything the operator needs from an operating system."""

    name: str = "abstract"

    @abstractmethod
    def displays(self) -> list[DisplayInfo]:
        """Return connected displays; the primary display comes first."""

    @abstractmethod
    def capture(self, display_index: int | None = None) -> Image.Image:
        """Capture a display at full physical-pixel resolution."""

    @abstractmethod
    def mouse_position(self) -> tuple[int, int]:
        """Current pointer position in logical points."""

    @abstractmethod
    def move_to(self, x: int, y: int, duration: float = 0.0) -> None: ...

    @abstractmethod
    def click(self, x: int, y: int, button: MouseButton = "left", clicks: int = 1) -> None: ...

    @abstractmethod
    def drag(
        self, x: int, y: int, to_x: int, to_y: int, duration: float = 0.3,
        button: MouseButton = "left",
    ) -> None: ...

    @abstractmethod
    def scroll(self, amount: int, x: int | None = None, y: int | None = None) -> None:
        """Scroll vertically; positive scrolls up, negative scrolls down."""

    @abstractmethod
    def type_text(self, text: str, interval: float = 0.0) -> None: ...

    @abstractmethod
    def press(self, key: str) -> None: ...

    @abstractmethod
    def hotkey(self, keys: Sequence[str]) -> None: ...

    @abstractmethod
    def get_clipboard(self) -> str: ...

    @abstractmethod
    def set_clipboard(self, text: str) -> None: ...

    def active_window(self) -> WindowInfo | None:
        """Frontmost window, or ``None`` if this platform cannot report it."""
        return None

    def open_app(self, name: str) -> None:
        """Launch an application or bring it to the front."""
        from core.errors import BackendError

        raise BackendError("Opening applications by name is not supported on this platform yet")

    def list_apps(self) -> list[str]:
        """Names of running, visible applications."""
        from core.errors import BackendError

        raise BackendError("Listing applications is not supported on this platform yet")

    def open_path(self, path: str) -> None:
        """Open a file or folder with its default application."""
        from core.errors import BackendError

        raise BackendError("Opening files is not supported on this platform yet")

    def check_permissions(self) -> list[PermissionIssue]:
        """Return problems that will stop the backend working (empty list = healthy)."""
        return []
