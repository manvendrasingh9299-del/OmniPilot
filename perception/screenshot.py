"""Screenshot capture with logical <-> pixel coordinate conversion."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from adapters.base import DesktopBackend, DisplayInfo
from core.errors import BackendError


@dataclass
class Screenshot:
    """A captured display plus everything needed to map pixels back to clicks."""

    image: Image.Image
    display: DisplayInfo
    captured_at: float
    path: Path | None = None

    @property
    def scale_x(self) -> float:
        """Measured physical pixels per logical point (horizontal)."""
        return self.image.width / self.display.width

    @property
    def scale_y(self) -> float:
        """Measured physical pixels per logical point (vertical)."""
        return self.image.height / self.display.height

    def pixel_to_logical(self, px: float, py: float) -> tuple[int, int]:
        """Convert a pixel in this screenshot to a global logical point to click."""
        return (
            round(self.display.left + px / self.scale_x),
            round(self.display.top + py / self.scale_y),
        )

    def logical_to_pixel(self, x: float, y: float) -> tuple[int, int]:
        """Convert a global logical point to a pixel in this screenshot."""
        return (
            round((x - self.display.left) * self.scale_x),
            round((y - self.display.top) * self.scale_y),
        )


class ScreenshotService:
    """Captures screenshots on demand. Nothing is captured unless asked for."""

    def __init__(self, backend: DesktopBackend, directory: Path) -> None:
        self._backend = backend
        self._directory = Path(directory)
        self.last: Screenshot | None = None

    def capture(
        self, display_index: int | None = None, save: bool = False, label: str = "screenshot"
    ) -> Screenshot:
        """Capture a display, optionally saving it as a PNG in the screenshot directory."""
        displays = self._backend.displays()
        index = 0 if display_index is None else display_index
        if not 0 <= index < len(displays):
            raise BackendError(f"No display with index {index} (have {len(displays)})")
        shot = Screenshot(self._backend.capture(index), displays[index], time.time())
        if save:
            shot.path = self._save(shot.image, label)
        self.last = shot
        return shot

    def _save(self, image: Image.Image, label: str) -> Path:
        self._directory.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", label).strip("_") or "screenshot"
        path = self._directory / f"{int(time.time() * 1000)}_{safe}.png"
        image.save(path, format="PNG")
        return path
