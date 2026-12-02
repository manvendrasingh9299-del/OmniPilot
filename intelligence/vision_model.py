"""Screenshot encoding for vision-capable models (optional; off by default).

Privacy: with a cloud provider, enabling ``llm_use_vision`` sends an image of your screen to
that provider. Text patterns can be redacted from OCR text but NOT from pixels.
"""

from __future__ import annotations

import base64
import io

from PIL import Image


def encode_screenshot(image: Image.Image, max_side: int = 1280) -> tuple[str, str]:
    """Return ``(media_type, base64_png)``, downscaled so the longest side is ``max_side``."""
    img = image.convert("RGB")
    scale = max_side / max(img.size)
    if scale < 1:
        img = img.resize((round(img.width * scale), round(img.height * scale)), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return "image/png", base64.b64encode(buf.getvalue()).decode("ascii")
