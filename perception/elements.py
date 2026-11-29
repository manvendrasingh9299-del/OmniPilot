"""Shared data types for screen understanding.

Pixel rectangles (``bbox_px``) are in the screenshot's physical pixels; logical
rectangles (``bbox``) are in global desktop points, the space mouse actions use. Every
rectangle is ``(left, top, width, height)``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Iterable, Literal

if TYPE_CHECKING:
    from perception.ocr_engine import TextLine
    from perception.screenshot import Screenshot

Rect = tuple[int, int, int, int]
Source = Literal["accessibility", "ocr", "shapes"]


def rect_center(r: Rect) -> tuple[int, int]:
    return (r[0] + r[2] // 2, r[1] + r[3] // 2)


def rect_area(r: Rect) -> int:
    return max(0, r[2]) * max(0, r[3])


def rect_union(rects: Iterable[Rect]) -> Rect:
    rs = list(rects)
    left = min(r[0] for r in rs)
    top = min(r[1] for r in rs)
    right = max(r[0] + r[2] for r in rs)
    bottom = max(r[1] + r[3] for r in rs)
    return (left, top, right - left, bottom - top)


def rect_intersection_area(a: Rect, b: Rect) -> int:
    w = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    h = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
    return max(0, w) * max(0, h)


def rect_iou(a: Rect, b: Rect) -> float:
    inter = rect_intersection_area(a, b)
    union = rect_area(a) + rect_area(b) - inter
    return inter / union if union else 0.0


def rect_contains_point(r: Rect, x: int, y: int) -> bool:
    return r[0] <= x < r[0] + r[2] and r[1] <= y < r[1] + r[3]


def rect_mostly_inside(inner: Rect, outer: Rect, fraction: float = 0.8) -> bool:
    """True if at least ``fraction`` of ``inner``'s area lies inside ``outer``."""
    area = rect_area(inner)
    return bool(area) and rect_intersection_area(inner, outer) / area >= fraction


@dataclass(frozen=True)
class UIElement:
    """Something on screen the operator may interact with or read.

    Attributes:
        id: Stable within one analysis (``e1``, ``e2``...), for referring to it in plans.
        kind: ``button``, ``text_field``, ``checkbox``, ``radio``, ``text``, ``link``,
            ``menu_item``, ``icon``, ``panel``, ``dropdown``, ``tab``, ``image``, ``window``...
        label: Visible or accessible text; may be empty (e.g. an unlabeled icon).
        bbox: Logical-point rectangle, ready for mouse actions.
        source: Which perception layer produced it. ``accessibility`` is the most reliable,
            ``shapes`` (pure computer vision) the least.
        confidence: 0-1. Treat ``shapes`` kinds as hints, not facts.
        bbox_px: The same rectangle in screenshot pixels (None for accessibility).
        role: Raw platform role (e.g. ``AXButton``) when known.
        enabled: Whether the element is enabled, when the platform reports it.
    """

    id: str
    kind: str
    label: str
    bbox: Rect
    source: Source
    confidence: float
    bbox_px: Rect | None = None
    role: str = ""
    enabled: bool | None = None

    @property
    def center(self) -> tuple[int, int]:
        """Logical point to click to hit this element."""
        return rect_center(self.bbox)

    def to_dict(self) -> dict:
        return {
            "id": self.id, "kind": self.kind, "label": self.label, "bbox": list(self.bbox),
            "center": list(self.center), "source": self.source,
            "confidence": round(self.confidence, 2), "role": self.role, "enabled": self.enabled,
        }


@dataclass
class ScreenAnalysis:
    """Result of analysing one screenshot."""

    screenshot: "Screenshot"
    elements: list[UIElement]
    lines: list["TextLine"]
    sources: list[str]
    duration_ms: float = 0.0
    notes: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        """All recognised text, one OCR line per row, in reading order."""
        return "\n".join(line.text for line in self.lines)

    def by_kind(self, kind: str) -> list[UIElement]:
        return [e for e in self.elements if e.kind == kind]

    def to_dict(self) -> dict:
        return {
            "sources": self.sources, "duration_ms": round(self.duration_ms, 1),
            "text_lines": len(self.lines), "elements": [e.to_dict() for e in self.elements],
            "notes": self.notes,
        }
