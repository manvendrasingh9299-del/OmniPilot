"""Detect control-like rectangles with OpenCV.

This is the *fallback* perception layer, used when accessibility data is unavailable.
It finds rectangles (buttons, text fields, checkboxes, panels, small icons) from edges and
colour, then guesses a kind from size, aspect ratio and fill. The guesses are heuristics:
treat kinds as hints and confirm with OCR text or a vision model before risky actions.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np
from PIL import Image

from perception.elements import Rect, rect_area, rect_iou


@dataclass(frozen=True)
class Shape:
    """A candidate control found in a screenshot (pixel coordinates)."""

    bbox_px: Rect
    kind: str            # button | text_field | checkbox | icon | panel | box
    confidence: float
    fill_luma: float     # mean brightness of the interior, 0-255


class UIDetector:
    """Rectangle-based control detector. Sizes are in logical points, so it is scale-aware."""

    def __init__(self, min_size_pt: float = 10.0, max_shapes: int = 250) -> None:
        self._min = min_size_pt
        self._max_shapes = max_shapes

    def detect(self, image: Image.Image, scale: float = 1.0) -> list[Shape]:
        """Return shapes sorted top-to-bottom, left-to-right."""
        rgb = np.asarray(image.convert("RGB"))
        height, width = rgb.shape[:2]
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)

        # Edges between flat colour regions (filled buttons) and thin borders (fields).
        edges = cv2.Canny(gray, 20, 60)
        edges = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
        contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)

        min_px = self._min * scale
        candidates: list[Rect] = []
        for c in contours:
            x, y, w, h = cv2.boundingRect(c)
            if w < min_px or h < min_px:
                continue
            if w > 0.95 * width and h > 0.95 * height:        # the whole screen/window
                continue
            if cv2.contourArea(c) / float(w * h) < 0.82:      # not rectangular enough
                continue
            candidates.append((x, y, w, h))

        # Remove near-duplicates (outer + inner contour of the same border).
        candidates.sort(key=lambda r: -rect_area(r))
        kept: list[Rect] = []
        for r in candidates:
            if all(rect_iou(r, k) < 0.8 for k in kept):
                kept.append(r)
            if len(kept) >= self._max_shapes * 2:
                break

        shapes = [s for r in kept if (s := self._classify(gray, rgb, r, scale, width, height))]
        shapes = shapes[: self._max_shapes]
        shapes.sort(key=lambda s: (s.bbox_px[1], s.bbox_px[0]))
        return shapes

    @staticmethod
    def _classify(gray: np.ndarray, rgb: np.ndarray, r: Rect, scale: float, sw: int, sh: int) -> Shape | None:
        x, y, w, h = r
        wp, hp = w / scale, h / scale
        inset_x, inset_y = max(2, w // 8), max(2, h // 8)
        inner = gray[y + inset_y: y + h - inset_y, x + inset_x: x + w - inset_x]
        if inner.size == 0:
            return None
        fill = float(np.median(inner))
        std = float(inner.std())
        ring = 6
        ox0, oy0 = max(0, x - ring), max(0, y - ring)
        ox1, oy1 = min(sw, x + w + ring), min(sh, y + h + ring)
        outer = gray[oy0:oy1, ox0:ox1].astype(np.float32)
        mask = np.ones_like(outer, dtype=bool)
        mask[y - oy0: y - oy0 + h, x - ox0: x - ox0 + w] = False
        surround = float(np.median(outer[mask])) if mask.any() else fill
        contrast = abs(fill - surround)
        aspect = wp / hp

        area_frac = (w * h) / float(sw * sh)
        if area_frac >= 0.03:
            return Shape(r, "panel", 0.6, fill)
        if 10 <= wp <= 32 and 10 <= hp <= 32 and 0.8 <= aspect <= 1.25:
            if fill >= 200 and std < 40:
                return Shape(r, "checkbox", 0.55, fill)
            return Shape(r, "icon", 0.4, fill)
        if 3 <= aspect and 20 <= hp <= 64 and fill >= 195 and contrast >= 5:
            return Shape(r, "text_field", 0.6, fill)
        if 1.3 <= aspect <= 12 and 18 <= hp <= 72 and contrast >= 35:
            return Shape(r, "button", 0.65, fill)
        if hp >= 18 and wp >= 40 and contrast >= 8:
            return Shape(r, "box", 0.3, fill)
        return None
