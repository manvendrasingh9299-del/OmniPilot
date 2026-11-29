"""Screen understanding: combines accessibility, OCR and shape detection.

Resolution order for "find this text" (cheapest and most reliable first):

1. accessibility tree (if enabled and available),
2. OCR + shape detection on a screenshot.

Later phases add DOM selectors (browser) and a vision-language model after these.
"""

from __future__ import annotations

import hashlib
import logging
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Callable

from PIL import Image

from adapters.accessibility import AccessibilityProvider
from core.errors import ActionError
from perception.elements import (
    Rect, ScreenAnalysis, UIElement, rect_center, rect_contains_point, rect_area,
)
from perception.ocr_engine import OCREngine, TextLine, TextWord
from perception.screenshot import Screenshot, ScreenshotService
from perception.text_matcher import find_phrase
from perception.ui_detector import Shape, UIDetector
from perception.waiting import StableResult, screens_differ, wait_until_stable
from security.emergency_stop import EmergencyStop

log = logging.getLogger(__name__)

TIE_MARGIN = 0.05
MAX_REGION_OCR = 30
LOADING_PHRASES = (
    "loading", "please wait", "connecting", "processing", "downloading", "installing",
    "syncing", "updating", "searching", "working on it",
)


@dataclass(frozen=True)
class DialogInfo:
    """A likely modal dialog (heuristic)."""

    bbox: Rect                       # logical points
    buttons: tuple[str, ...]
    text: str


class ScreenAnalyzer:
    """Turns screenshots into elements and resolves text to click targets."""

    def __init__(
        self,
        screenshots: ScreenshotService,
        ocr_factory: Callable[[], OCREngine],
        detector: UIDetector | None = None,
        accessibility: AccessibilityProvider | None = None,
        display_index: int = 0,
        match_threshold: float = 0.8,
        cache_size: int = 2,
        stop: EmergencyStop | None = None,
    ) -> None:
        self._screenshots = screenshots
        self._ocr_factory = ocr_factory
        self._ocr: OCREngine | None = None
        self._detector = detector or UIDetector()
        self._ax = accessibility
        self._display = display_index
        self._threshold = match_threshold
        self._cache: "OrderedDict[str, ScreenAnalysis]" = OrderedDict()
        self._cache_size = cache_size
        self._stop = stop

    @property
    def ocr(self) -> OCREngine:
        """The OCR engine, created on first use (so tasks without OCR need no Tesseract)."""
        if self._ocr is None:
            self._ocr = self._ocr_factory()
        return self._ocr

    # ------------------------------------------------------------------ analysis
    def analyze(self, shot: Screenshot | None = None, use_accessibility: bool = True) -> ScreenAnalysis:
        """Analyse the screen (capturing it if no screenshot is given). Results are cached
        by exact pixel content, so repeated calls on an unchanged screen cost nothing."""
        shot = shot or self._screenshots.capture(self._display)
        key = hashlib.blake2b(shot.image.tobytes(), digest_size=16).hexdigest() + f":{use_accessibility}"
        if key in self._cache:
            self._cache.move_to_end(key)
            cached = self._cache[key]
            return ScreenAnalysis(shot, cached.elements, cached.lines, cached.sources, 0.0, cached.notes + ["cached"])
        started = time.perf_counter()
        notes: list[str] = []
        sources = ["ocr", "shapes"]

        shapes = self._detector.detect(shot.image, shot.scale_x)
        lines = self._run_ocr(shot.image, shapes)
        shapes = self._drop_glyph_icons(shapes, lines)
        elements = self._build_elements(shot, lines, shapes)

        if use_accessibility and self._ax is not None:
            try:
                if self._ax.available():
                    ax = self._ax.elements(shot.display)
                    elements = ax + [e for e in elements if not self._covered_by(e, ax)]
                    sources.insert(0, "accessibility")
                else:
                    notes.append("accessibility not available (permission?)")
            except Exception as exc:  # noqa: BLE001 - AX is best-effort
                log.warning("Accessibility failed, continuing with OCR/shapes: %s", exc)
                notes.append(f"accessibility error: {exc}")
        analysis = ScreenAnalysis(shot, self._renumber(elements), lines, sources,
                                  (time.perf_counter() - started) * 1000, notes)
        self._cache[key] = analysis
        while len(self._cache) > self._cache_size:
            self._cache.popitem(last=False)
        return analysis

    def _run_ocr(self, image: Image.Image, shapes: list[Shape]) -> list[TextLine]:
        lines = list(self.ocr.recognize(image))
        # Full-screen OCR skips text inside solid-colour controls: OCR each such shape alone.
        todo = [
            s for s in shapes
            if s.kind in {"button", "box"} and not any(
                rect_contains_point(s.bbox_px, *rect_center(ln.bbox)) for ln in lines)
        ]
        todo.sort(key=lambda s: -s.confidence)
        for shape in todo[:MAX_REGION_OCR]:
            inset = max(2, round(0.08 * shape.bbox_px[3]))
            for ln in self.ocr.recognize_region(image, shape.bbox_px, -inset):
                if not any(_overlap(ln.bbox, e.bbox) > 0.5 for e in lines):
                    lines.append(ln)
        lines.sort(key=lambda ln: (ln.bbox[1] // 10, ln.bbox[0]))
        return lines

    @staticmethod
    def _drop_glyph_icons(shapes: list[Shape], lines: list[TextLine]) -> list[Shape]:
        """Letters and punctuation often look like small rectangles; discard those 'icons'."""
        holders = [s for s in shapes if s.kind in {"button", "box", "text_field"}]
        keep = []
        for s in shapes:
            if s.kind == "icon" and (
                any(_overlap(s.bbox_px, ln.bbox) > 0.5 for ln in lines)
                or any(h is not s and _overlap(s.bbox_px, h.bbox_px) > 0.9 for h in holders)
            ):
                continue
            keep.append(s)
        return keep

    # ------------------------------------------------------------------ elements
    def _build_elements(self, shot: Screenshot, lines: list[TextLine], shapes: list[Shape]) -> list[UIElement]:
        def logical(r: Rect) -> Rect:
            x0, y0 = shot.pixel_to_logical(r[0], r[1])
            x1, y1 = shot.pixel_to_logical(r[0] + r[2], r[1] + r[3])
            return (x0, y0, x1 - x0, y1 - y0)

        used: set[int] = set()
        elements: list[UIElement] = []
        for shape in sorted(shapes, key=lambda s: -rect_area(s.bbox_px)):
            inside = [i for i, ln in enumerate(lines)
                      if rect_contains_point(shape.bbox_px, *rect_center(ln.bbox)) and i not in used]
            kind, conf, label = shape.kind, shape.confidence, ""
            if kind in {"button", "box", "checkbox", "icon"}:
                label = " ".join(lines[i].text for i in inside)
                used.update(inside)
                if kind == "box" and label and _is_centered(lines, inside, shape.bbox_px):
                    kind, conf = "button", 0.5
                if kind == "button" and not label:
                    conf *= 0.6
            elif kind == "text_field":
                label = self._field_label(shot, shape, lines, inside) or " ".join(lines[i].text for i in inside)
                used.update(inside)
            elements.append(UIElement("", kind, label, logical(shape.bbox_px), "shapes", conf, shape.bbox_px))
        for i, ln in enumerate(lines):
            if i not in used:
                elements.append(UIElement("", "text", ln.text, logical(ln.bbox), "ocr",
                                          ln.confidence / 100.0, ln.bbox))
        return elements

    @staticmethod
    def _field_label(shot: Screenshot, shape: Shape, lines: list[TextLine], inside: list[int]) -> str:
        """Label for a text field from the nearest caption to its left or directly above."""
        fx, fy, fw, fh = shape.bbox_px
        s = shot.scale_x
        best: tuple[float, str] | None = None
        for i, ln in enumerate(lines):
            if i in inside:
                continue
            lx, ly, lw, lh = ln.bbox
            overlap = min(fy + fh, ly + lh) - max(fy, ly)
            if overlap >= 0.5 * min(fh, lh) and lx + lw <= fx + 4 and fx - (lx + lw) <= 150 * s:
                dist = fx - (lx + lw)
            elif ly + lh <= fy + 4 and fy - (ly + lh) <= 40 * s and abs(lx - fx) <= 40 * s:
                dist = fy - (ly + lh)
            else:
                continue
            if best is None or dist < best[0]:
                best = (dist, ln.text)
        return best[1] if best else ""

    @staticmethod
    def _covered_by(e: UIElement, ax: list[UIElement]) -> bool:
        return any(_overlap(e.bbox, a.bbox) > 0.5 for a in ax)

    @staticmethod
    def _renumber(elements: list[UIElement]) -> list[UIElement]:
        ordered = sorted(elements, key=lambda e: (e.bbox[1] // 10, e.bbox[0]))
        return [UIElement(f"e{i}", e.kind, e.label, e.bbox, e.source, e.confidence, e.bbox_px, e.role, e.enabled)
                for i, e in enumerate(ordered, start=1)]

    # ------------------------------------------------------------------ finding text
    def find_text(
        self, query: str, exact: bool = False, region: Rect | None = None,
        analysis: ScreenAnalysis | None = None,
    ) -> list[UIElement]:
        """All on-screen matches for ``query``, best first. Never clicks anything."""
        analysis = analysis or self.analyze()
        found: list[UIElement] = []
        if "accessibility" in analysis.sources:
            found = self._match_labels(
                [e for e in analysis.elements if e.source == "accessibility" and e.label], query, exact)
        if not found:
            found = self._match_ocr(analysis, query, exact)
        if region is not None:
            found = [e for e in found if rect_contains_point(region, *e.center)]
        return found

    def _match_labels(self, elements: list[UIElement], query: str, exact: bool) -> list[UIElement]:
        out: list[tuple[float, UIElement]] = []
        for e in elements:
            words = tuple(TextWord(t, e.bbox, 100.0) for t in e.label.split())
            if not words:
                continue
            ms = find_phrase([TextLine(words)], query, exact, self._threshold)
            if ms:
                out.append((ms[0].score, e))
        out.sort(key=lambda p: (-round(p[0], 3), p[1].bbox[1], p[1].bbox[0]))
        return [UIElement(e.id, e.kind, e.label, e.bbox, e.source, e.confidence * s, None, e.role, e.enabled)
                for s, e in out]

    def _match_ocr(self, analysis: ScreenAnalysis, query: str, exact: bool) -> list[UIElement]:
        shot = analysis.screenshot
        containers = [e for e in analysis.elements
                      if e.source == "shapes" and e.kind in {"button", "box", "checkbox"}]
        results: list[UIElement] = []
        for m in find_phrase(analysis.lines, query, exact, self._threshold):
            cx, cy = rect_center(m.bbox)
            lx, ly = shot.pixel_to_logical(cx, cy)
            box = next((c for c in sorted(containers, key=lambda c: rect_area(c.bbox))
                        if rect_contains_point(c.bbox, lx, ly)), None)
            conf = m.score * (m.ocr_confidence / 100.0)
            if box:
                results.append(UIElement("", box.kind, m.text, box.bbox, "ocr", conf, box.bbox_px))
            else:
                x0, y0 = shot.pixel_to_logical(m.bbox[0], m.bbox[1])
                x1, y1 = shot.pixel_to_logical(m.bbox[0] + m.bbox[2], m.bbox[1] + m.bbox[3])
                results.append(UIElement("", "text", m.text, (x0, y0, x1 - x0, y1 - y0), "ocr", conf, m.bbox))
        return [UIElement(f"m{i}", e.kind, e.label, e.bbox, e.source, e.confidence, e.bbox_px)
                for i, e in enumerate(results, start=1)]

    def resolve_text(
        self, query: str, exact: bool = False, nth: int | None = None, region: Rect | None = None,
    ) -> UIElement:
        """Pick exactly one element for ``query`` or raise :class:`ActionError`.

        Ambiguity is an error, not a guess: if several equally good matches exist you must
        say which one with ``nth`` (1-based, reading order among the tied matches).
        """
        matches = self.find_text(query, exact, region)
        if not matches:
            raise ActionError(f"Text {query!r} was not found on screen")
        best = matches[0].confidence
        tied = [m for m in matches if m.confidence >= best - TIE_MARGIN]
        tied.sort(key=lambda m: (m.bbox[1] // 10, m.bbox[0]))
        if nth is not None:
            if not 1 <= nth <= len(tied):
                raise ActionError(f"nth={nth} out of range: {len(tied)} match(es) for {query!r}")
            return tied[nth - 1]
        if len(tied) > 1:
            where = ", ".join(f"#{i} at {m.center}" for i, m in enumerate(tied, start=1))
            raise ActionError(f"{len(tied)} matches for {query!r} ({where}); specify nth to choose one")
        return tied[0]

    # ------------------------------------------------------------------ hints
    def find_dialog(self, analysis: ScreenAnalysis) -> DialogInfo | None:
        """Heuristic: a centred panel holding at least one button and some text.

        Experimental: it can miss dialogs without a visible border and cannot tell a modal
        dialog from an ordinary centred card. Use it as a hint, not a guarantee.
        """
        shot = analysis.screenshot
        dw, dh = shot.display.width, shot.display.height
        screen_area = dw * dh
        cx0, cy0 = shot.display.left + dw // 2, shot.display.top + dh // 2
        best: tuple[int, UIElement] | None = None
        for panel in (e for e in analysis.elements if e.kind == "panel"):
            frac = rect_area(panel.bbox) / screen_area
            px, py = rect_center(panel.bbox)
            if not 0.04 <= frac <= 0.6 or abs(px - cx0) > 0.2 * dw or abs(py - cy0) > 0.2 * dh:
                continue
            inside = [e for e in analysis.elements if e is not panel and e.kind != "panel"
                      and rect_contains_point(panel.bbox, *e.center)]
            if any(e.kind == "button" and e.label for e in inside) and any(e.kind == "text" for e in inside):
                if best is None or rect_area(panel.bbox) < best[0]:
                    best = (rect_area(panel.bbox), panel)
        if best is None:
            return None
        panel = best[1]
        inside = [e for e in analysis.elements if e is not panel and rect_contains_point(panel.bbox, *e.center)]
        return DialogInfo(
            panel.bbox,
            tuple(e.label for e in inside if e.kind == "button" and e.label),
            " ".join(e.label for e in inside if e.kind == "text"),
        )

    @staticmethod
    def loading_hint(analysis: ScreenAnalysis) -> str | None:
        """Return the matching phrase if on-screen text looks like a loading message.

        Keyword-based only: it cannot see spinners, and ordinary UI text can contain these
        words. Prefer :meth:`wait_until_stable` to decide when a screen has settled.
        """
        text = analysis.text.casefold()
        return next((p for p in LOADING_PHRASES if p in text), None)

    # ------------------------------------------------------------------ waiting
    def wait_until_stable(self, stable_for: float = 0.8, timeout: float = 10.0, poll: float = 0.2) -> StableResult:
        """Block until the screen stops changing."""
        return wait_until_stable(lambda: self._screenshots.capture(self._display).image,
                                 stable_for, timeout, poll, self._stop)

    def wait_for_text(
        self, query: str, timeout: float = 10.0, gone: bool = False, exact: bool = False,
        poll: float = 0.7,
    ) -> list[UIElement]:
        """Wait until ``query`` appears (or, with ``gone``, disappears).

        OCR only runs when the screen actually changed since the last poll.
        """
        deadline = time.monotonic() + timeout
        previous: Image.Image | None = None
        matches: list[UIElement] = []
        while True:
            if self._stop:
                self._stop.check()
            shot = self._screenshots.capture(self._display)
            if previous is None or screens_differ(previous, shot.image):
                matches = self.find_text(query, exact, analysis=self.analyze(shot))
            previous = shot.image
            if bool(matches) != gone:
                return [] if gone else matches
            if time.monotonic() >= deadline:
                what = "disappear" if gone else "appear"
                raise ActionError(f"Timed out after {timeout:g}s waiting for {query!r} to {what}")
            time.sleep(poll)


def _overlap(a: Rect, b: Rect) -> float:
    """Fraction of the smaller rectangle covered by the other."""
    from perception.elements import rect_intersection_area

    smaller = min(rect_area(a), rect_area(b))
    return rect_intersection_area(a, b) / smaller if smaller else 0.0


def _is_centered(lines: list[TextLine], idx: list[int], box: Rect) -> bool:
    if not idx:
        return False
    left = min(lines[i].bbox[0] for i in idx)
    right = max(lines[i].bbox[0] + lines[i].bbox[2] for i in idx)
    return abs((left + right) / 2 - (box[0] + box[2] / 2)) <= 0.2 * box[2]
