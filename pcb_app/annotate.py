"""Draw detections onto a copy of the photo with Pillow."""
from __future__ import annotations

import colorsys
import hashlib
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

# Unified classes from class_mapping.json get hand-picked colours (none green,
# so boxes stay visible on green solder mask). Any other class name gets a
# hue from a stable hash of the name, so it keeps its colour across images and
# runs; greens are skipped for the same reason.
CLASS_COLOURS = {
    "capacitor": (37, 99, 235),
    "resistor": (220, 38, 38),
    "ic": (250, 204, 21),
    "diode": (147, 51, 234),
    "transistor": (234, 88, 12),
    "mosfet": (8, 145, 178),
    "bga": (229, 231, 235),
}
GREEN_HUES = (75, 165)  # degrees left out of the fallback hue range


def class_colour(name: str) -> tuple[int, int, int]:
    key = name.strip().lower()
    if key in CLASS_COLOURS:
        return CLASS_COLOURS[key]
    digest = hashlib.sha256(key.encode("utf-8")).digest()
    lo, hi = GREEN_HUES
    hue = int.from_bytes(digest[:2], "big") % (360 - (hi - lo))
    if hue >= lo:
        hue += hi - lo
    r, g, b = colorsys.hsv_to_rgb(hue / 360, 0.8, 0.92)
    return round(r * 255), round(g * 255), round(b * 255)


def _text_colour(fill: tuple[int, int, int]) -> tuple[int, int, int]:
    r, g, b = fill
    return (0, 0, 0) if 0.299 * r + 0.587 * g + 0.114 * b > 160 else (255, 255, 255)


def _font(size: int):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow < 10.1 has no sized default font
        return ImageFont.load_default()


def draw_detections(image_path: str | Path, detections: list[dict], out_path: str | Path) -> Path:
    """Write a JPEG copy of image_path with a box and "class 0.87" label per detection."""
    out_path = Path(out_path)
    with Image.open(image_path) as src:
        img = src.convert("RGB")
    draw = ImageDraw.Draw(img)
    scale = max(img.size) / 1000
    width = max(2, round(2.5 * scale))
    font = _font(max(12, round(16 * scale)))
    pad = max(2, round(3 * scale))

    # Lowest confidence first, so the strongest detections end up on top.
    for d in sorted(detections, key=lambda d: float(d["confidence"])):
        colour = class_colour(d["name"])
        x1, y1, x2, y2 = (float(v) for v in d["box"])
        draw.rectangle([x1, y1, x2, y2], outline=colour, width=width)

        label = f"{d['name']} {float(d['confidence']):.2f}"
        left, top, right, bottom = draw.textbbox((0, 0), label, font=font)
        tw, th = right - left, bottom - top
        lx = min(max(0.0, x1), max(0.0, img.width - tw - 2 * pad))
        ly = y1 - th - 2 * pad
        if ly < 0:  # no room above the box: put the label just inside it
            ly = y1
        draw.rectangle([lx, ly, lx + tw + 2 * pad, ly + th + 2 * pad], fill=colour)
        draw.text((lx + pad - left, ly + pad - top), label, fill=_text_colour(colour), font=font)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, format="JPEG", quality=90)
    return out_path
