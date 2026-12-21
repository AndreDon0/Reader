"""Recognize comic text locally. Coordinates are fractions of the original page."""

from functools import lru_cache
from io import BytesIO
from threading import Lock

from PIL import Image, ImageOps

from models import Language

_lock = Lock()


@lru_cache(maxsize=3)
def _engine(script):
    # Lazy import keeps the model and its native runtime out of normal page loads.
    from rapidocr import LangRec, ModelType, OCRVersion, RapidOCR

    params = {
        "Global.log_level": "warning",
        "EngineConfig.onnxruntime.intra_op_num_threads": 2,
        "EngineConfig.onnxruntime.inter_op_num_threads": 1,
    }
    # The included multilingual model covers Han, kana and Latin scripts.
    if script:
        params.update({
            "Rec.ocr_version": OCRVersion.PPOCRV5, "Rec.model_type": ModelType.MOBILE,
            "Rec.lang_type": LangRec.KOREAN if script == "ko" else LangRec.ESLAV,
        })
    return RapidOCR(params=params)


def _line(text, box, chars, top):
    xs, ys = zip(*box, strict=True)
    x, y = float(min(xs)), float(min(ys))
    w, h = float(max(xs) - x), float(max(ys) - y)
    vertical = h > 1.6 * w and len(text) > 1
    # Character centers account for proportional fonts and OCR's omitted spaces.
    centers = []
    pos = 0
    for char, _, points in chars:
        index = text.find(char, pos)
        if index < 0:
            continue
        coords = [point[int(vertical)] for point in points]
        center = (sum(coords) / len(coords) - (y if vertical else x)) / max(1, h if vertical else w)
        centers.append([index, round(float(center), 4)])
        pos = index + len(char)
    return dict(text=text, x=x, y=y + top, w=w, h=h, vertical=vertical, centers=centers)


def _near(a, b):
    # Based on the manhua reader's bubble grouping. Keep separate balloons
    # apart but allow wider leading between aligned lines of dialogue.
    overlap_x = min(a["x"] + a["w"], b["x"] + b["w"]) - max(a["x"], b["x"])
    overlap_y = min(a["y"] + a["h"], b["y"] + b["h"]) - max(a["y"], b["y"])
    gap = 0.7 * min(a["w"], a["h"], b["w"], b["h"])
    if min(overlap_x, overlap_y) > -gap:
        return True
    return (not a["vertical"] and not b["vertical"]
            and overlap_x >= 0.7 * min(a["w"], b["w"])
            and overlap_y >= -0.9 * min(a["h"], b["h"]))


def group_bubbles(lines, width, height, language):
    groups = []
    for line in sorted(lines, key=lambda row: row["y"]):
        neighbors = [group for group in groups if any(_near(line, row) for row in group)]
        joined = [line]
        for group in neighbors:
            groups.remove(group)
            joined.extend(group)
        groups.append(joined)
    groups.sort(key=lambda group: min(row["y"] for row in group))
    space = "" if language in (Language.CHINESE, Language.JAPANESE) else " "
    bubbles = []
    for group in groups:
        if sum(row["vertical"] for row in group) > len(group) / 2:
            group.sort(key=lambda row: -row["x"])
        else:
            group.sort(key=lambda row: (row["y"], row["x"]))
        text = ""
        for row in group:
            if text:
                text += space
            row["start"] = len(text)
            text += row["text"]
            for key in ("x", "y", "w", "h"):
                row[key] = round(row[key] / (width if key in ("x", "w") else height), 6)
        bubbles.append({"text": text, "lines": group})
    return bubbles


def recognize(data: bytes, language: Language):
    script = language.value if language in (Language.RUSSIAN, Language.KOREAN) else ""
    with _lock, Image.open(BytesIO(data)) as original:
        if original.width * original.height > 48_000_000 or original.height > 48000:
            raise ValueError("This page is too large to scan.")
        image = ImageOps.exif_transpose(original).convert("RGB")
        width, height = image.size
        lines = []
        engine = _engine(script)
        # Webtoons can be very tall. Give each strip a margin, keeping only
        # detections whose centers fall inside it, so no line appears twice.
        step = 1600
        for y in range(0, height, step):
            top, bottom = max(0, y - 120), min(height, y + step + 120)
            tile = image.crop((0, top, width, bottom))
            # The bundled orientation classifier can flip upright Hangul upside down.
            result = engine(tile, use_cls=script != "ko", return_word_box=True, return_single_char_box=True)
            for i, text in enumerate(result.txts or ()):
                if not any(c.isalnum() for c in text) or len(text) > 1000:
                    continue
                chars = result.word_results[i] if result.word_results else ()
                line = _line(text, result.boxes[i], chars, top)
                if y <= line["y"] + line["h"] / 2 < y + step:
                    lines.append(line)
    return {"bubbles": group_bubbles(lines[:500], width, height, language)}
