"""Loading scan pages and preparing them for reading."""

import hashlib
import json
import logging
import math
import os
import tempfile
import threading
from collections import OrderedDict
from pathlib import Path

import cv2
import numpy as np
import pymupdf
from PIL import Image, ImageOps

from . import defaults

log = logging.getLogger(__name__)

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}
TIFF_EXTS = {".tif", ".tiff"}

# Large scans are normal here, and the files are the user's own.
Image.MAX_IMAGE_PIXELS = 500_000_000

# Part of the disk cache key. Raise it when the processing changes.
CACHE_VERSION = 1

ORIGINAL_JPEG_QUALITY = 88

# The background estimate never goes below this, so that black scanner borders
# are not amplified into noise.
MIN_BACKGROUND = 24

# The automatic contrast never spreads fewer gray levels than this over the
# full range, so that the paper of a blank page does not turn into noise.
MIN_CONTRAST_RANGE = 64


# --- Loading ----------------------------------------------------------------

_PAGE_CACHE_ITEMS = 8
_PAGE_CACHE_BYTES = 600_000_000
_page_cache: OrderedDict[tuple, np.ndarray] = OrderedDict()
_page_cache_lock = threading.Lock()

# MuPDF must not be used from two threads at the same time.
_pdf_lock = threading.Lock()


def _is_pdf(path: Path) -> bool:
    return path.suffix.lower() == ".pdf"


def _open_pdf(path: Path) -> pymupdf.Document:
    document = pymupdf.open(path)
    if document.needs_pass:
        document.close()
        raise ValueError(f"{path.name} is protected with a password.")
    return document


def count_pages(path: Path) -> int:
    """Pages of a PDF, frames of a TIFF, 1 for any other image."""
    path = Path(path)
    if _is_pdf(path):
        with _pdf_lock, _open_pdf(path) as document:
            return document.page_count
    with Image.open(path) as image:
        if path.suffix.lower() in TIFF_EXTS:
            return getattr(image, "n_frames", 1)
        return 1


def _load_pdf_page(path: Path, page_index: int, dpi: int) -> np.ndarray:
    with _pdf_lock, _open_pdf(path) as document:
        if not 0 <= page_index < document.page_count:
            raise IndexError(f"{path.name} has no page {page_index + 1}.")
        pixmap = document[page_index].get_pixmap(
            dpi=dpi, colorspace=pymupdf.csRGB, alpha=False)
        rgb = np.frombuffer(pixmap.samples, np.uint8).reshape(
            pixmap.height, pixmap.stride)[:, :pixmap.width * 3]
        rgb = rgb.reshape(pixmap.height, pixmap.width, 3)
        return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)


def _high_depth_to_uint8(values: np.ndarray) -> np.ndarray:
    """Scale gray images with more than 8 bits per pixel."""
    values = np.nan_to_num(values.astype(np.float32))
    top = float(values.max(initial=0))
    if values.min(initial=0) < 0 or top > 65535:
        values = cv2.normalize(values, None, 0, 255, cv2.NORM_MINMAX)
    elif top > 255:
        values = values / 257
    elif top <= 1:
        values = values * 255
    return np.rint(values).astype(np.uint8)


def _load_image_page(path: Path, page_index: int) -> np.ndarray:
    with Image.open(path) as image:
        if page_index:
            try:
                image.seek(page_index)
            except EOFError:
                raise IndexError(f"{path.name} has no page {page_index + 1}.") from None
        image = ImageOps.exif_transpose(image)
        if image.mode == "F" or image.mode.startswith("I"):
            return cv2.cvtColor(_high_depth_to_uint8(np.asarray(image)), cv2.COLOR_GRAY2BGR)
        if image.has_transparency_data:
            image = image.convert("RGBA")
            paper = Image.new("RGBA", image.size, "white")
            image = Image.alpha_composite(paper, image)
        return cv2.cvtColor(np.asarray(image.convert("RGB")), cv2.COLOR_RGB2BGR)


def load_page(path: Path, page_index: int = 0, *, pdf_dpi: int = 200) -> np.ndarray:
    """One page as a BGR uint8 array. The array is shared and read-only."""
    path = Path(path)
    stat = path.stat()
    key = (os.path.abspath(path), stat.st_mtime_ns, stat.st_size, page_index,
           pdf_dpi if _is_pdf(path) else 0)
    with _page_cache_lock:
        if key in _page_cache:
            _page_cache.move_to_end(key)
            return _page_cache[key]
    if page_index < 0:
        raise IndexError("The page index cannot be negative.")
    page = (_load_pdf_page(path, page_index, pdf_dpi) if _is_pdf(path)
            else _load_image_page(path, page_index))
    page.flags.writeable = False
    with _page_cache_lock:
        _page_cache[key] = page
        _page_cache.move_to_end(key)
        while len(_page_cache) > 1 and (
                len(_page_cache) > _PAGE_CACHE_ITEMS
                or sum(p.nbytes for p in _page_cache.values()) > _PAGE_CACHE_BYTES):
            _page_cache.popitem(last=False)
    return page


# --- Parameters -------------------------------------------------------------

_ODD_PARAMS = {"flatten_kernel", "binarize_block"}
_TRUE_WORDS = {"true", "1", "yes", "on"}
_FALSE_WORDS = {"false", "0", "no", "off", ""}


def _to_bool(value) -> bool:
    if isinstance(value, str):
        word = value.strip().lower()
        if word in _TRUE_WORDS:
            return True
        if word in _FALSE_WORDS:
            return False
    elif isinstance(value, (bool, int, float)):
        return bool(value)
    raise ValueError(value)


def _coerce(spec: dict, value):
    if spec["type"] == "bool":
        return _to_bool(value)
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(value)
    if spec["type"] == "choice":
        if number not in spec["choices"]:
            raise ValueError(value)
        return int(number)
    number = min(max(number, spec["min"]), spec["max"])
    if spec["type"] == "float":
        return float(number)
    number = round(number)
    if spec["key"] in _ODD_PARAMS and number % 2 == 0:
        number += 1 if number < spec["max"] else -1
    return number


def normalize_params(params: dict | None) -> dict:
    """A complete, valid parameter set. Bad values become the default."""
    result = dict(defaults.DEFAULT_PREPROCESS)
    if isinstance(params, dict):
        for spec in defaults.PREPROCESS_SPEC:
            key = spec["key"]
            if key in params:
                try:
                    result[key] = _coerce(spec, params[key])
                except (TypeError, ValueError, OverflowError):
                    pass
    return result


# --- Processing steps -------------------------------------------------------

_ROTATIONS = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180,
              270: cv2.ROTATE_90_COUNTERCLOCKWISE}


def _rotate(img: np.ndarray, degrees: int) -> np.ndarray:
    return cv2.rotate(img, _ROTATIONS[degrees]) if degrees in _ROTATIONS else img


def _shrink(img: np.ndarray, max_side: int) -> np.ndarray:
    height, width = img.shape[:2]
    if max_side <= 0 or max(height, width) <= max_side:
        return img
    scale = max_side / max(height, width)
    size = (max(1, round(width * scale)), max(1, round(height * scale)))
    return cv2.resize(img, size, interpolation=cv2.INTER_AREA)


def _flatten_background(gray: np.ndarray, kernel: int) -> np.ndarray:
    """Divide by an estimate of the empty paper.

    The closing removes strokes narrower than the kernel, and the median
    smooths what is left without blurring the edge of a shadow. Lighting
    changes slowly, so the estimate is made on a smaller copy.
    """
    height, width = gray.shape
    factor = max(1, min(4, kernel // 10))
    small = cv2.resize(gray, (max(1, width // factor), max(1, height // factor)),
                       interpolation=cv2.INTER_AREA)
    size = max(3, round(kernel / factor)) | 1
    # The margin keeps a shadow that ends at the edge of the page from leaving a smudge.
    small = cv2.copyMakeBorder(small, size, size, size, size, cv2.BORDER_REPLICATE)
    background = cv2.morphologyEx(
        small, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size)))
    background = cv2.medianBlur(background, size)[size:-size, size:-size]
    background = cv2.resize(background, (width, height), interpolation=cv2.INTER_LINEAR)
    return cv2.divide(gray, np.maximum(background, MIN_BACKGROUND), scale=255)


def _autocontrast(gray: np.ndarray, clip_low: float, clip_high: float) -> np.ndarray:
    share = np.cumsum(np.bincount(gray.ravel(), minlength=256)) * (100.0 / gray.size)
    low = int(np.searchsorted(share, clip_low, side="right"))
    high = int(np.searchsorted(share, 100.0 - clip_high))
    if high - low < MIN_CONTRAST_RANGE:
        low = max(0, high - MIN_CONTRAST_RANGE)
        high = low + MIN_CONTRAST_RANGE
    table = (np.arange(256) - low) * (255.0 / (high - low))
    return cv2.LUT(gray, np.rint(np.clip(table, 0, 255)).astype(np.uint8))


def _gamma(gray: np.ndarray, gamma: float) -> np.ndarray:
    table = (np.arange(256) / 255.0) ** (1.0 / gamma) * 255.0
    return cv2.LUT(gray, np.rint(table).astype(np.uint8))


def _sharpen(gray: np.ndarray, amount: float, sigma: float) -> np.ndarray:
    blurred = cv2.GaussianBlur(gray, (0, 0), sigma)
    return cv2.addWeighted(gray, 1 + amount, blurred, -amount, 0)


def _adjust_tone(gray: np.ndarray, p: dict) -> np.ndarray:
    if p["flatten_background"]:
        gray = _flatten_background(gray, p["flatten_kernel"])
    if p["denoise"]:
        gray = cv2.fastNlMeansDenoising(gray, None, h=p["denoise"])
    if p["autocontrast"]:
        gray = _autocontrast(gray, p["clip_low"], p["clip_high"])
    if p["clahe"]:
        gray = cv2.createCLAHE(p["clahe_clip"], (p["clahe_grid"], p["clahe_grid"])).apply(gray)
    if p["gamma"] != 1:
        gray = _gamma(gray, p["gamma"])
    if p["sharpen"]:
        gray = _sharpen(gray, p["sharpen"], p["sharpen_radius"])
    return gray


def preprocess(img: np.ndarray, params: dict | None) -> np.ndarray:
    """Run the steps in the order of defaults.PREPROCESS_SPEC."""
    p = normalize_params(params)
    img = _shrink(_rotate(img, p["rotate"]), p["max_side"])
    if p["grayscale"] or img.ndim == 2:
        gray = img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        result = _adjust_tone(gray, p)
    else:
        lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)
        lightness = _adjust_tone(cv2.extractChannel(lab, 0), p)
        if p["binarize"]:
            result = lightness
        else:
            result = cv2.cvtColor(cv2.insertChannel(lightness, lab, 0), cv2.COLOR_LAB2BGR)
    if p["binarize"]:
        result = cv2.adaptiveThreshold(
            result, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY,
            p["binarize_block"], p["binarize_c"])
    return result


# --- Output -----------------------------------------------------------------

def encode_jpeg(img: np.ndarray, quality: int = 90) -> bytes:
    ok, data = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, int(quality)])
    if not ok:
        raise ValueError("The image could not be written as a JPEG.")
    return data.tobytes()


def _cached(cache_dir: Path | None, path: Path, key: dict, render) -> bytes:
    """Return the cached bytes for `key`, or call `render` and store them."""
    if cache_dir is None:
        return render()
    stat = path.stat()
    key = {"version": CACHE_VERSION, "path": os.path.abspath(path),
           "mtime": stat.st_mtime_ns, "size": stat.st_size, **key}
    name = hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()
    target = Path(cache_dir) / name[:2] / f"{name}.jpg"
    try:
        return target.read_bytes()
    except OSError:
        pass
    data = render()
    # Another request may be writing the same file, so each writes its own
    # temporary file and the finished one is moved into place.
    temporary = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".tmp", delete=False) as file:
            temporary = file.name
            file.write(data)
        os.replace(temporary, target)
    except OSError as error:
        # The image itself is fine, for example when the disk is full.
        log.warning("Could not write to the image cache: %s", error)
        if temporary:
            Path(temporary).unlink(missing_ok=True)
    return data


def render_processed(path: Path, page_index: int, params: dict | None, *,
                     pdf_dpi: int = 200, cache_dir: Path | None = None) -> bytes:
    """The processed page as JPEG bytes."""
    path = Path(path)
    p = normalize_params(params)
    return _cached(
        cache_dir, path,
        {"kind": "processed", "index": page_index, "dpi": pdf_dpi, "params": p},
        lambda: encode_jpeg(preprocess(load_page(path, page_index, pdf_dpi=pdf_dpi), p),
                            p["jpeg_quality"]))


def render_original(path: Path, page_index: int, *, pdf_dpi: int = 200,
                    max_side: int = 0, rotate: int = 0,
                    cache_dir: Path | None = None) -> bytes:
    """The untouched page as JPEG bytes, optionally rotated and shrunk."""
    path = Path(path)
    return _cached(
        cache_dir, path,
        {"kind": "original", "index": page_index, "dpi": pdf_dpi,
         "max_side": max_side, "rotate": rotate},
        lambda: encode_jpeg(
            _rotate(_shrink(load_page(path, page_index, pdf_dpi=pdf_dpi), max_side), rotate),
            ORIGINAL_JPEG_QUALITY))
