"""Mouse control with on-screen bounds checking."""

from __future__ import annotations

from adapters.base import DesktopBackend, MouseButton
from core.errors import ActionError


class Mouse:
    """Reusable mouse operations in global logical points."""

    def __init__(self, backend: DesktopBackend, move_duration: float = 0.2) -> None:
        self._backend = backend
        self._move_duration = move_duration

    def _check_on_screen(self, x: int, y: int) -> None:
        if not any(d.contains(x, y) for d in self._backend.displays()):
            raise ActionError(f"Target ({x}, {y}) is outside every connected display")

    def position(self) -> tuple[int, int]:
        return self._backend.mouse_position()

    def move(self, x: int, y: int, duration: float | None = None) -> None:
        self._check_on_screen(x, y)
        self._backend.move_to(x, y, self._move_duration if duration is None else duration)

    def click(self, x: int, y: int, button: MouseButton = "left") -> None:
        self.move(x, y)
        self._backend.click(x, y, button, 1)

    def double_click(self, x: int, y: int) -> None:
        self.move(x, y)
        self._backend.click(x, y, "left", 2)

    def right_click(self, x: int, y: int) -> None:
        self.move(x, y)
        self._backend.click(x, y, "right", 1)

    def drag(
        self, x: int, y: int, to_x: int, to_y: int, duration: float | None = None,
        button: MouseButton = "left",
    ) -> None:
        self._check_on_screen(x, y)
        self._check_on_screen(to_x, to_y)
        self._backend.drag(x, y, to_x, to_y, 0.4 if duration is None else duration, button)

    def scroll(self, amount: int, x: int | None = None, y: int | None = None) -> None:
        if x is not None and y is not None:
            self._check_on_screen(x, y)
        self._backend.scroll(amount, x, y)
