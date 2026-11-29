"""Accessibility-tree access (the most reliable way to find UI elements).

Design: tree walking and conversion (testable anywhere) are separated from the thin
pyobjc client (macOS only, NOT yet verified on a real Mac). Privacy: the *value* of text
fields is never read, because it may hold a password or other personal text.
"""

from __future__ import annotations

import sys
import time
from abc import ABC, abstractmethod
from collections import deque
from typing import Any, Protocol

from adapters.base import DisplayInfo
from core.errors import BackendError
from perception.elements import UIElement

ROLE_KINDS = {
    "AXButton": "button", "AXMenuButton": "button", "AXPopUpButton": "dropdown",
    "AXComboBox": "text_field", "AXTextField": "text_field", "AXTextArea": "text_field",
    "AXSearchField": "text_field", "AXSecureTextField": "text_field",
    "AXCheckBox": "checkbox", "AXRadioButton": "radio", "AXLink": "link",
    "AXMenuItem": "menu_item", "AXMenuBarItem": "menu_item", "AXTabGroup": "tab",
    "AXStaticText": "text", "AXImage": "image", "AXWindow": "window", "AXSlider": "slider",
    "AXSheet": "dialog",
}
INTERACTIVE_KINDS = {"button", "dropdown", "text_field", "checkbox", "radio", "link", "menu_item", "slider", "tab"}
_NO_VALUE_ROLES = {"AXTextField", "AXTextArea", "AXComboBox", "AXSearchField", "AXSecureTextField"}


class AccessibilityProvider(ABC):
    """Source of accessibility elements for the frontmost application."""

    @abstractmethod
    def available(self) -> bool:
        """True if the tree can be read (permissions granted, platform supported)."""

    @abstractmethod
    def elements(self, display: DisplayInfo) -> list[UIElement]:
        """Visible elements of the frontmost app in logical points."""


class AXClient(Protocol):
    """Minimal surface the traversal needs; the real one wraps pyobjc."""

    def frontmost_root(self) -> Any | None: ...
    def children(self, node: Any) -> list[Any]: ...
    def attributes(self, node: Any) -> dict[str, Any]: ...


def convert_node(attrs: dict[str, Any], element_id: str, display: DisplayInfo) -> UIElement | None:
    """Turn raw AX attributes into a :class:`UIElement`, or None if not useful/visible."""
    role = str(attrs.get("role") or "")
    kind = ROLE_KINDS.get(role)
    pos, size = attrs.get("position"), attrs.get("size")
    if kind is None or not pos or not size:
        return None
    x, y, w, h = round(pos[0]), round(pos[1]), round(size[0]), round(size[1])
    if w <= 0 or h <= 0 or not (display.contains(x + w // 2, y + h // 2)):
        return None
    label = str(attrs.get("title") or attrs.get("description") or attrs.get("placeholder") or "").strip()
    if not label and role not in _NO_VALUE_ROLES and isinstance(attrs.get("value"), str):
        label = attrs["value"].strip()                 # static text etc.; never text-field values
    if not label and kind not in INTERACTIVE_KINDS:
        return None
    enabled = attrs.get("enabled")
    return UIElement(
        element_id, kind, label[:200], (x, y, w, h), "accessibility", 0.95, None, role,
        enabled if isinstance(enabled, bool) else None,
    )


def walk(
    client: AXClient, display: DisplayInfo, max_depth: int = 8, max_elements: int = 400,
    time_budget: float = 2.0,
) -> list[UIElement]:
    """Breadth-first walk of the frontmost app's tree, bounded in depth, size and time."""
    root = client.frontmost_root()
    if root is None:
        return []
    deadline = time.monotonic() + time_budget
    out: list[UIElement] = []
    queue: deque[tuple[Any, int]] = deque([(root, 0)])
    while queue and len(out) < max_elements and time.monotonic() < deadline:
        node, depth = queue.popleft()
        element = convert_node(client.attributes(node), f"ax{len(out) + 1}", display)
        if element:
            out.append(element)
        if depth < max_depth:
            queue.extend((child, depth + 1) for child in client.children(node))
    return out


class StaticAccessibilityProvider(AccessibilityProvider):
    """Fixed elements; used in tests and for dry runs."""

    def __init__(self, elements: list[UIElement]) -> None:
        self._elements = elements

    def available(self) -> bool:
        return True

    def elements(self, display: DisplayInfo) -> list[UIElement]:
        return list(self._elements)


class MacAccessibilityProvider(AccessibilityProvider):
    """macOS AX provider. NOTE: needs verification on a real Mac (``analyze --ax``)."""

    def __init__(self, client: AXClient | None = None) -> None:
        if client is None:
            if sys.platform != "darwin":
                raise BackendError("Accessibility access is only implemented for macOS")
            client = PyObjCAXClient()
        self._client = client

    def available(self) -> bool:
        check = getattr(self._client, "trusted", None)
        return bool(check()) if callable(check) else True

    def elements(self, display: DisplayInfo) -> list[UIElement]:
        return walk(self._client, display)


class PyObjCAXClient:
    """Thin wrapper over ApplicationServices (AXUIElement). Unverified on hardware."""

    def __init__(self) -> None:
        try:
            import ApplicationServices as AS  # type: ignore[import-not-found]
            from AppKit import NSWorkspace  # type: ignore[import-not-found]
        except ImportError as exc:
            raise BackendError(
                "pyobjc is required: `pip install pyobjc-framework-ApplicationServices pyobjc-framework-Cocoa`"
            ) from exc
        self._as, self._workspace = AS, NSWorkspace

    def trusted(self) -> bool:
        return bool(self._as.AXIsProcessTrusted())

    def _attr(self, node: Any, name: str) -> Any:
        err, value = self._as.AXUIElementCopyAttributeValue(node, name, None)
        return value if err == 0 else None

    def frontmost_root(self) -> Any | None:
        app = self._workspace.sharedWorkspace().frontmostApplication()
        return self._as.AXUIElementCreateApplication(app.processIdentifier()) if app else None

    def children(self, node: Any) -> list[Any]:
        return list(self._attr(node, "AXChildren") or [])

    def _point_or_size(self, node: Any, name: str, kind: int) -> tuple[float, float] | None:
        value = self._attr(node, name)
        if value is None:
            return None
        ok, result = self._as.AXValueGetValue(value, kind, None)
        if not ok:
            return None
        a, b = (result.x, result.y) if hasattr(result, "x") else (result.width, result.height)
        return (float(a), float(b))

    def attributes(self, node: Any) -> dict[str, Any]:
        return {
            "role": self._attr(node, "AXRole"),
            "title": self._attr(node, "AXTitle"),
            "description": self._attr(node, "AXDescription"),
            "placeholder": self._attr(node, "AXPlaceholderValue"),
            "value": self._attr(node, "AXValue"),
            "enabled": self._attr(node, "AXEnabled"),
            "position": self._point_or_size(node, "AXPosition", self._as.kAXValueCGPointType),
            "size": self._point_or_size(node, "AXSize", self._as.kAXValueCGSizeType),
        }
