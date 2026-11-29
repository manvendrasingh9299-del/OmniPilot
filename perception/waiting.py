"""Change detection and state-based waiting (instead of fixed sleeps)."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable

import numpy as np
from PIL import Image

from security.emergency_stop import EmergencyStop

_THUMB = (160, 100)


def _thumb(image: Image.Image) -> np.ndarray:
    return np.asarray(image.convert("L").resize(_THUMB, Image.BILINEAR), dtype=np.int16)


def screens_differ(a: Image.Image, b: Image.Image, pixel_threshold: int = 16, min_fraction: float = 0.002) -> bool:
    """True if at least ``min_fraction`` of the (downscaled) pixels changed noticeably.

    A fraction rather than a mean is used so that a small dialog appearing in a big
    screen still counts as a change.
    """
    if a.size != b.size:
        return True
    diff = np.abs(_thumb(a) - _thumb(b))
    return float((diff > pixel_threshold).mean()) >= min_fraction


@dataclass(frozen=True)
class StableResult:
    """Outcome of :func:`wait_until_stable`."""

    stable: bool
    elapsed: float
    polls: int


def wait_until_stable(
    capture: Callable[[], Image.Image],
    stable_for: float = 0.8,
    timeout: float = 10.0,
    poll: float = 0.2,
    stop: EmergencyStop | None = None,
) -> StableResult:
    """Poll until the screen has not changed for ``stable_for`` seconds, or ``timeout``."""
    start = time.monotonic()
    previous = capture()
    stable_since = start
    polls = 1
    while True:
        if stop:
            stop.check()
        now = time.monotonic()
        if now - stable_since >= stable_for:
            return StableResult(True, now - start, polls)
        if now - start >= timeout:
            return StableResult(False, now - start, polls)
        time.sleep(poll)
        current = capture()
        polls += 1
        if screens_differ(previous, current):
            stable_since = time.monotonic()
        previous = current
