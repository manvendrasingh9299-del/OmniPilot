"""Draw what the analyzer sees on top of a screenshot, for human verification."""

from __future__ import annotations

from PIL import Image, ImageDraw, ImageFont

from perception.elements import ScreenAnalysis, UIElement

COLORS = {"accessibility": (0, 160, 0), "ocr": (220, 40, 40), "shapes": (30, 110, 255)}


def _font(size: int) -> ImageFont.ImageFont:
    for name in ("DejaVuSans.ttf", "/System/Library/Fonts/Supplemental/Arial.ttf", "Arial.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def annotate(analysis: ScreenAnalysis, highlight: list[UIElement] | None = None) -> Image.Image:
    """Return a copy of the screenshot with every element boxed and labelled.

    Colours: green = accessibility, red = OCR text, blue = detected shapes. Elements in
    ``highlight`` (e.g. find results) are drawn in thick magenta.
    """
    shot = analysis.screenshot
    image = shot.image.convert("RGB").copy()
    draw = ImageDraw.Draw(image)
    s = max(1, round(shot.scale_x))
    font = _font(10 * s)
    marked = {id(e) for e in highlight or []}
    for e in list(analysis.elements) + list(highlight or []):
        x0, y0 = shot.logical_to_pixel(e.bbox[0], e.bbox[1])
        x1, y1 = shot.logical_to_pixel(e.bbox[0] + e.bbox[2], e.bbox[1] + e.bbox[3])
        hot = id(e) in marked
        color = (230, 0, 200) if hot else COLORS.get(e.source, (0, 0, 0))
        draw.rectangle((x0, y0, x1, y1), outline=color, width=(4 if hot else 2) * (s if hot else 1))
        tag = f"{e.id} {e.kind}" + (f": {e.label[:24]}" if e.label else "")
        tw = draw.textlength(tag, font=font)
        top = max(0, y0 - 11 * s)
        draw.rectangle((x0, top, x0 + tw + 4, top + 11 * s), fill=color)
        draw.text((x0 + 2, top), tag, fill=(255, 255, 255), font=font)
    return image
