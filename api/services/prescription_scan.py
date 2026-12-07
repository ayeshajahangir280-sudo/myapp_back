"""Reads a photo of a prescription and returns medicines / conditions for the patient to confirm.

Runs fully locally (no API, no internet). OCR engines, tried in order:
  1. RapidOCR  (pip install rapidocr-onnxruntime; nothing else to install)
  2. Tesseract (pytesseract + the Tesseract program), if RapidOCR is not installed

OCR gives raw text; simple rules below pick out medicine lines and diagnoses.
Nothing is saved here. The app shows the result to the patient, who edits and confirms it.
"""
import io
import logging
import re

from PIL import Image, ImageOps

log = logging.getLogger(__name__)

MAX_SIDE = 2000  # px; large enough to keep small print readable

_rapid_engine = None  # created on first use (loading the model takes a second)


class ScanUnavailable(Exception):
    """No OCR engine is installed on the server."""


class ScanFailed(Exception):
    """The upload could not be read as an image."""


def _prepare(image_bytes):
    """Validate the image, fix phone rotation, and shrink very large photos."""
    try:
        img = Image.open(io.BytesIO(image_bytes))
        img = ImageOps.exif_transpose(img).convert("RGB")
    except Exception as exc:
        raise ScanFailed("That file is not a readable image.") from exc
    img.thumbnail((MAX_SIDE, MAX_SIDE))
    return img


# ----------------------------------------------------------------- OCR engines
def _text_rapidocr(img):
    global _rapid_engine
    try:
        import numpy as np
        from rapidocr_onnxruntime import RapidOCR
    except ImportError as exc:
        raise ScanUnavailable("RapidOCR is not installed.") from exc
    if _rapid_engine is None:
        _rapid_engine = RapidOCR()
    result, _ = _rapid_engine(np.array(img))
    if not result:
        return ""
    # Each item: [box (4 corner points), text, confidence]. Rebuild reading order: group boxes that sit
    # on the same visual line, then read each line left to right.
    items = []
    for box, text, _score in result:
        ys = [p[1] for p in box]
        xs = [p[0] for p in box]
        items.append({"y": sum(ys) / 4, "h": max(ys) - min(ys), "x": min(xs), "text": text})
    items.sort(key=lambda i: i["y"])
    lines, current = [], []
    for it in items:
        if current and abs(it["y"] - current[-1]["y"]) > 0.6 * max(it["h"], current[-1]["h"], 1):
            lines.append(current)
            current = []
        current.append(it)
    if current:
        lines.append(current)
    return "\n".join(" ".join(i["text"] for i in sorted(line, key=lambda i: i["x"])) for line in lines)


def _text_tesseract(img):
    try:
        import pytesseract
        return pytesseract.image_to_string(img)
    except Exception as exc:  # module missing, or the Tesseract program is not installed
        raise ScanUnavailable("Tesseract is not installed.") from exc


def read_text(img):
    try:
        return "rapidocr", _text_rapidocr(img)
    except ScanUnavailable:
        pass
    try:
        return "tesseract", _text_tesseract(img)
    except ScanUnavailable:
        raise ScanUnavailable(
            "Prescription scanning needs an OCR engine. In the backend folder run: "
            "pip install rapidocr-onnxruntime   (then restart the server)."
        )


# ----------------------------------------------------------------- reading the text
_DOSE = re.compile(r"\b(\d+(?:\.\d+)?)\s?(mg|mcg|µg|ml|g|iu|%)\b", re.I)
_FORM = re.compile(r"^\s*(tab|tabs|tablet|cap|caps|capsule|syp|syrup|inj|injection|drops|cream|oint|inhaler)\b\.?\s*", re.I)
_FREQ = [
    (re.compile(r"\b(qid|4\s*times|four times)\b", re.I), "four times daily"),
    (re.compile(r"\b(tds|tid|3\s*times|three times|1\s*[+\-]\s*1\s*[+\-]\s*1)\b", re.I), "three times daily"),
    (re.compile(r"\b(bd|bid|b\.d|twice|2\s*times|1\s*[+\-]\s*0\s*[+\-]\s*1)\b", re.I), "twice daily"),
    (re.compile(r"\b(od|o\.d|once|daily|1\s*[+\-]\s*0\s*[+\-]\s*0|0\s*[+\-]\s*0\s*[+\-]\s*1)\b", re.I), "once daily"),
]
_DX = re.compile(r"^\s*(diagnosis|dx|impression|c/o|complaint)s?\s*[:\-]\s*(.+)$", re.I)
_DURATION = re.compile(r"\b(?:x|for)\s*(\d+)\s*(day|days|week|weeks)\b", re.I)


def parse_prescription(text):
    meds, conditions = [], []
    for line in (ln.strip() for ln in text.splitlines()):
        if len(line) < 3:
            continue
        dx = _DX.match(line)
        if dx:
            conditions.append({"condition": dx.group(2).strip()[:200], "notes": ""})
            continue
        dose = _DOSE.search(line)
        form = _FORM.match(line)
        if not (dose or form):
            continue
        name = _FORM.sub("", line)
        name = _DOSE.sub("", name).strip(" -:,./")
        name = re.split(r"\s{2,}|\b(od|bd|tds|qid|daily|twice|once|x\s*\d+)\b", name, flags=re.I)[0].strip(" -:,./")
        if not name:
            continue
        freq = next((label for rx, label in _FREQ if rx.search(line)), "")
        notes = []
        if re.search(r"after (meal|food)", line, re.I):
            notes.append("after meals")
        elif re.search(r"before (meal|food)", line, re.I):
            notes.append("before meals")
        dur = _DURATION.search(line)
        if dur:
            notes.append("%s %s" % (dur.group(1), dur.group(2)))
        meds.append({"name": name[:200], "dosage": dose.group(0) if dose else "", "frequency": freq,
                     "instructions": ", ".join(notes)})
    return meds[:20], conditions[:20]


def scan_prescription(image_bytes):
    img = _prepare(image_bytes)
    engine, text = read_text(img)
    meds, conditions = parse_prescription(text)
    return {
        "engine": engine,
        "readable": bool(text.strip()),
        "medications": meds,
        "conditions": conditions,
        "raw_text": text[:2000],
    }
