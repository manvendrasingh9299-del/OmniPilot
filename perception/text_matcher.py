"""Find a phrase in OCR output, tolerating small recognition errors."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher

from perception.elements import Rect, rect_union
from perception.ocr_engine import TextLine


@dataclass(frozen=True)
class TextMatch:
    """A phrase found on screen. ``bbox`` covers exactly the matched words (pixels)."""

    text: str
    bbox: Rect
    score: float          # 1.0 = every word identical after normalisation
    line_index: int
    ocr_confidence: float


def _norm(token: str) -> str:
    folded = unicodedata.normalize("NFKC", token).casefold()
    alnum = re.sub(r"[\W_]+", "", folded)
    return alnum or folded.strip()


def tokenize(text: str) -> list[str]:
    """Normalised, non-empty tokens of ``text``."""
    return [t for t in (_norm(p) for p in text.split()) if t]


def token_score(query: str, word: str, exact: bool = False, threshold: float = 0.8) -> float:
    """Similarity of two normalised tokens in 0-1.

    Fuzzy matching is only allowed when *both* tokens have at least 5 characters, so
    short labels like "Save"/"Saved" or "OK"/"Ok." can never be confused with each
    other by an OCR-tolerant match.
    """
    if query == word:
        return 1.0
    if exact or len(query) < 5 or len(word) < 5:
        return 0.0
    ratio = SequenceMatcher(None, query, word).ratio()
    return ratio if ratio >= threshold else 0.0


def find_phrase(
    lines: list[TextLine], query: str, exact: bool = False, threshold: float = 0.8
) -> list[TextMatch]:
    """Return all matches of ``query`` (single OCR line only), best first.

    Ties are ordered top-to-bottom, left-to-right.
    """
    q = tokenize(query)
    if not q:
        return []
    matches: list[TextMatch] = []
    for li, line in enumerate(lines):
        words = line.words
        norm = [_norm(w.text) for w in words]
        for start in range(len(words) - len(q) + 1):
            scores = [token_score(qt, norm[start + k], exact, threshold) for k, qt in enumerate(q)]
            if all(s > 0 for s in scores):
                span = words[start:start + len(q)]
                matches.append(TextMatch(
                    " ".join(w.text for w in span), rect_union(w.bbox for w in span),
                    sum(scores) / len(scores), li, sum(w.confidence for w in span) / len(span),
                ))
    matches.sort(key=lambda m: (-round(m.score, 3), m.bbox[1], m.bbox[0]))
    return matches
