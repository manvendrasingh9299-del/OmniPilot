"""OCR engines behind one interface.

* :class:`TesseractEngine` - portable, verified in automated tests.
* :class:`AppleVisionEngine` - macOS Vision framework via pyobjc (fast and accurate on Apple
  Silicon). Written but NOT yet verified on a real Mac; select it explicitly with
  ``ocr_engine: vision`` once you have checked it with ``python main.py analyze``.
"""

from __future__ import annotations

import io
import logging
import shutil
import sys
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from PIL import Image

from core.errors import BackendError
from perception.elements import Rect, rect_union

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class TextWord:
    """One recognised word with its pixel box and 0-100 confidence."""

    text: str
    bbox: Rect
    confidence: float


@dataclass(frozen=True)
class TextLine:
    """A run of words on one visual line."""

    words: tuple[TextWord, ...]

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)

    @property
    def bbox(self) -> Rect:
        return rect_union(w.bbox for w in self.words)

    @property
    def confidence(self) -> float:
        return sum(w.confidence for w in self.words) / len(self.words)


class OCREngine(ABC):
    """Turns an image into text lines with pixel coordinates."""

    name = "abstract"

    @abstractmethod
    def recognize(self, image: Image.Image) -> list[TextLine]:
        """Return lines sorted top-to-bottom, then left-to-right."""

    def recognize_region(self, image: Image.Image, rect: Rect, padding: int = -4) -> list[TextLine]:
        """OCR one rectangle and return lines in *full-image* pixel coordinates.

        ``padding`` grows the crop; a negative value insets it. Insetting matters: a crop that
        includes the light surroundings of a coloured button makes Tesseract merge the
        button's white label with the background.

        Full-screen OCR skips text inside solid-colour controls (e.g. white on a blue
        button); recognising each control on its own is far more reliable.
        """
        left, top, w, h = rect
        box = (max(0, left - padding), max(0, top - padding),
               min(image.width, left + w + padding), min(image.height, top + h + padding))
        if box[2] <= box[0] or box[3] <= box[1]:
            return []
        return _offset_lines(self._recognize_crop(image.crop(box)), box[0], box[1])

    def _recognize_crop(self, crop: Image.Image) -> list[TextLine]:
        return self.recognize(crop)


def _offset_lines(lines: list[TextLine], dx: int, dy: int) -> list[TextLine]:
    return [
        TextLine(tuple(
            TextWord(w.text, (w.bbox[0] + dx, w.bbox[1] + dy, w.bbox[2], w.bbox[3]), w.confidence)
            for w in line.words
        ))
        for line in lines
    ]


def _sort_lines(lines: list[TextLine]) -> list[TextLine]:
    return sorted(lines, key=lambda ln: (ln.bbox[1] // 10, ln.bbox[0]))


class TesseractEngine(OCREngine):
    """Tesseract via pytesseract. Needs the ``tesseract`` binary (``brew install tesseract``)."""

    name = "tesseract"

    def __init__(self, language: str = "eng", min_confidence: float = 40.0, psm: int = 11) -> None:
        if shutil.which("tesseract") is None:
            raise BackendError(
                "Tesseract is not installed. macOS: `brew install tesseract`; "
                "Debian/Ubuntu: `sudo apt install tesseract-ocr`."
            )
        try:
            import pytesseract
        except ImportError as exc:
            raise BackendError("pytesseract is not installed: `pip install pytesseract`") from exc
        self._pt: Any = pytesseract
        self._language = language
        self._min_conf = min_confidence
        self._psm = psm

    def recognize(self, image: Image.Image) -> list[TextLine]:
        return self._run(image, self._psm)

    def _recognize_crop(self, crop: Image.Image) -> list[TextLine]:
        # psm 7: treat the crop as a single line of text. Tight crops pick up stray edge
        # marks ("|", "."), so punctuation-only tokens are dropped when real words exist.
        lines = self._run(crop, 7)
        has_words = any(any(c.isalnum() for c in w.text) for ln in lines for w in ln.words)
        if not has_words:
            return lines
        cleaned = []
        for ln in lines:
            kept = tuple(w for w in ln.words if any(c.isalnum() for c in w.text))
            if kept:
                cleaned.append(TextLine(kept))
        return cleaned

    def _run(self, image: Image.Image, psm: int) -> list[TextLine]:
        data = self._pt.image_to_data(
            image.convert("RGB"), lang=self._language, config=f"--psm {psm}",
            output_type=self._pt.Output.DICT,
        )
        groups: dict[tuple[int, int, int], list[TextWord]] = {}
        for i, raw in enumerate(data["text"]):
            text = (raw or "").strip()
            conf = float(data["conf"][i])
            if not text or conf < self._min_conf:
                continue
            word = TextWord(
                text, (int(data["left"][i]), int(data["top"][i]),
                       int(data["width"][i]), int(data["height"][i])), conf,
            )
            key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
            groups.setdefault(key, []).append(word)
        lines = [TextLine(tuple(sorted(ws, key=lambda w: w.bbox[0]))) for ws in groups.values()]
        return _sort_lines(lines)


def vision_box_to_pixel_rect(box: tuple[float, float, float, float], width: int, height: int) -> Rect:
    """Convert a Vision normalised box (origin bottom-left) to a pixel rect (origin top-left)."""
    x, y, w, h = box
    return (round(x * width), round((1.0 - y - h) * height), round(w * width), round(h * height))


def split_line_into_words(text: str, rect: Rect, confidence: float) -> tuple[TextWord, ...]:
    """Approximate word boxes by dividing a line's box proportionally to word length."""
    tokens = text.split()
    if not tokens:
        return ()
    total = sum(len(t) for t in tokens) + (len(tokens) - 1)
    left, top, width, height = rect
    words, cursor = [], 0
    for t in tokens:
        x0 = left + round(width * cursor / total)
        x1 = left + round(width * (cursor + len(t)) / total)
        words.append(TextWord(t, (x0, top, max(1, x1 - x0), height), confidence))
        cursor += len(t) + 1
    return tuple(words)


class AppleVisionEngine(OCREngine):
    """macOS Vision text recognition (line-level boxes; word boxes are approximated)."""

    name = "vision"

    def __init__(self, min_confidence: float = 40.0) -> None:
        if sys.platform != "darwin":
            raise BackendError("The Apple Vision engine only works on macOS")
        try:
            import Vision  # type: ignore[import-not-found]
        except ImportError as exc:
            raise BackendError(
                "Apple Vision needs pyobjc: `pip install pyobjc-framework-Vision`"
            ) from exc
        self._vision: Any = Vision
        self._min_conf = min_confidence

    def recognize(self, image: Image.Image) -> list[TextLine]:
        from Foundation import NSData  # type: ignore[import-not-found]

        buf = io.BytesIO()
        image.convert("RGB").save(buf, format="PNG")
        data = NSData.dataWithBytes_length_(buf.getvalue(), len(buf.getvalue()))
        handler = self._vision.VNImageRequestHandler.alloc().initWithData_options_(data, None)
        request = self._vision.VNRecognizeTextRequest.alloc().init()
        request.setRecognitionLevel_(self._vision.VNRequestTextRecognitionLevelAccurate)
        request.setUsesLanguageCorrection_(False)  # UI text is not prose
        ok, error = handler.performRequests_error_([request], None)
        if not ok:
            raise BackendError(f"Apple Vision failed: {error}")
        lines: list[TextLine] = []
        for obs in request.results() or []:
            candidates = obs.topCandidates_(1)
            if not candidates:
                continue
            conf = float(candidates[0].confidence()) * 100
            if conf < self._min_conf:
                continue
            box = obs.boundingBox()
            rect = vision_box_to_pixel_rect(
                (box.origin.x, box.origin.y, box.size.width, box.size.height),
                image.width, image.height,
            )
            words = split_line_into_words(str(candidates[0].string()), rect, conf)
            if words:
                lines.append(TextLine(words))
        return _sort_lines(lines)


def create_ocr_engine(name: str = "auto", language: str = "eng", min_confidence: float = 40.0) -> OCREngine:
    """Build an OCR engine. ``auto`` prefers Tesseract (verified), then Apple Vision."""
    if name == "tesseract":
        return TesseractEngine(language, min_confidence)
    if name == "vision":
        return AppleVisionEngine(min_confidence)
    if name != "auto":
        raise BackendError(f"Unknown OCR engine: {name!r}")
    try:
        return TesseractEngine(language, min_confidence)
    except BackendError as tess_error:
        if sys.platform == "darwin":
            try:
                log.warning("Tesseract unavailable (%s); falling back to Apple Vision", tess_error)
                return AppleVisionEngine(min_confidence)
            except BackendError:
                pass
        raise tess_error
