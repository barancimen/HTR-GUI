"""Loading scan pages and preparing them for reading."""

import hashlib
import json
import logging
import math
import os
import re
import tempfile
import threading
import time
from collections import OrderedDict
from contextlib import suppress
from functools import partial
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
CACHE_VERSION = 2

ORIGINAL_JPEG_QUALITY = 88

# No PDF page is rendered with a longer side than this.
MAX_PDF_SIDE = 5000

# A PDF page is a scan when images cover at least this share of it.
SCAN_COVERAGE = 0.8

# A scan is rendered as sharply as the sharpest images that cover this share of
# the page together. A small logo does not count.
SHARP_COVERAGE = 0.1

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

# MuPDF must not be used from two threads at the same time. The lock also
# guards the open documents and the page layouts.
_pdf_lock = threading.Lock()

# Open documents, because opening a large PDF again for every page is slow.
_DOCUMENT_ITEMS = 4
_documents: OrderedDict[tuple, pymupdf.Document] = OrderedDict()

# Width and height of a PDF page in inches, the resolution if it is a scan, and
# whether lines or text can be seen on it.
Layout = tuple[float, float, tuple[float, float] | None, bool]

# The result of _read_layout for each page that was used.
_LAYOUT_ITEMS = 20_000
_layouts: OrderedDict[tuple, Layout] = OrderedDict()


def _is_pdf(path: Path) -> bool:
    return path.suffix.lower() == ".pdf"


def _file_key(path: Path) -> tuple[str, int, int]:
    stat = path.stat()
    return os.path.abspath(path), stat.st_mtime_ns, stat.st_size


def _open_pdf(path: Path) -> pymupdf.Document:
    document = pymupdf.open(path)
    if document.needs_pass:
        document.close()
        raise ValueError(f"{path.name} is protected with a password.")
    return document


# --- Fingerprints -----------------------------------------------------------

# The quickest one. It only has to tell scans apart, not to resist an attack.
_digest = partial(hashlib.sha1, usedforsecurity=False)

_DRAWN = re.compile(rb"/([^\s/\[\]()<>{}%]+)\s+Do\b")
_NAME_ESCAPE = re.compile(rb"#([0-9a-fA-F]{2})")


def fingerprints(path: Path) -> list[str | None]:
    """One for every page of the file. Two pages have the same fingerprint when
    they hold the same scan, also in different files of the same type. None
    stands for a page that cannot be read."""
    path = Path(path)
    if _is_pdf(path):
        return _pdf_fingerprints(path)
    with Image.open(path) as image:  # reads only the header
        frames = getattr(image, "n_frames", 1) if path.suffix.lower() in TIFF_EXTS else 1
        if frames > 1:
            return [_frame_fingerprint(path, image, i) for i in range(frames)]
    with open(path, "rb") as file:
        return [hashlib.file_digest(file, _digest).hexdigest()]


def _frame_fingerprint(path: Path, image: Image.Image, index: int) -> str | None:
    try:
        image.seek(index)
        tags = image.tag_v2
        digest = _digest(repr((image.size, image.mode, tags.get(259))).encode())
        # Where the strips or tiles of the frame are, and how long.
        offsets, sizes = (tags.get(273), tags.get(279)) if 273 in tags else (tags[324], tags[325])
        with open(path, "rb") as file:
            for offset, size in zip(offsets, sizes, strict=True):
                file.seek(offset)
                digest.update(file.read(size))
        return digest.hexdigest()
    except Exception as error:
        log.warning("Frame %s of %s could not be read: %s", index + 1, path.name, error)
        return None


def _pdf_fingerprints(path: Path) -> list[str | None]:
    # The lock is free between two pages, so that other pages can be shown
    # while a large file is read.
    with _pdf_lock:
        document = _open_pdf(path)
        count = document.page_count
    result, known = [], {}
    try:
        for index in range(count):
            with _pdf_lock:
                try:
                    result.append(_pdf_fingerprint(document, index, known))
                except Exception as error:
                    log.warning("Page %s of %s could not be read: %s", index + 1, path.name, error)
                    result.append(None)
    finally:
        with _pdf_lock:
            document.close()
    return result


def _pdf_fingerprint(document: pymupdf.Document, index: int, known: dict[int, bytes]) -> str:
    """From the content, the images it draws and the size of the page, without
    decoding an image. Names and numbers inside the file do not count, because
    programs change them when they save it. `known` keeps what an object gave."""
    # The key is the form that draws the object, 0 for the page, and its name.
    images = {(item[9], item[7].encode()): item for item in document.get_page_images(index, full=True)}
    forms = {(item[2], item[1].encode()): item[0] for item in document.get_page_xobjects(index)}

    def image(xref: int) -> bytes:
        if xref not in known:
            known[xref] = _digest(document.xref_stream_raw(xref)).digest()
        return known[xref]

    def content(owner: int, data: bytes, above: tuple[int, ...]) -> bytes:
        def drawn(match: re.Match) -> bytes:
            name = _NAME_ESCAPE.sub(lambda code: bytes([int(code[1], 16)]), match[1])
            if item := images.get((owner, name)):
                return image(item[0]) + (image(item[1]) if item[1] else b"")
            form = forms.get((owner, name))
            if form and form not in above:
                return content(form, document.xref_stream(form) or b"", (*above, form))
            return match[0]
        return _digest(_DRAWN.sub(drawn, data)).digest()

    page = document[index]
    box = [round(value, 1) for value in (*page.mediabox, *page.cropbox)]
    return _digest(content(0, page.read_contents(), ()) + repr(box).encode()).hexdigest()


# --- PDF pages --------------------------------------------------------------

def _get_pdf_page(path: Path, page_index: int) -> pymupdf.Page:
    """A page of a document that stays open. The caller holds _pdf_lock."""
    key = _file_key(path)
    if key not in _documents:
        document = _open_pdf(path)
        for old in [k for k in _documents if k[0] == key[0]]:
            _documents.pop(old).close()
        _documents[key] = document
        while len(_documents) > _DOCUMENT_ITEMS:
            _documents.popitem(last=False)[1].close()
    _documents.move_to_end(key)
    document = _documents[key]
    if not 0 <= page_index < document.page_count:
        raise IndexError(f"{path.name} has no page {page_index + 1}.")
    return document[page_index]


def _mask_sizes(page: pymupdf.Page) -> dict[tuple[int, int], tuple[int, int]]:
    """{size of an image: size of its mask} for the images on a page."""
    sizes = {}
    for _, mask, width, height, *_ in page.get_images(full=True):
        if mask:
            found = [page.parent.xref_get_key(mask, key) for key in ("Width", "Height")]
            if all(kind == "int" for kind, _ in found):
                size = tuple(int(value) for _, value in found)
                sizes[width, height] = max(size, sizes.get((width, height), size))
    return sizes


def _image_dpi(size: tuple[int, int], matrix: pymupdf.Matrix) -> tuple[float, float]:
    """The horizontal and vertical resolution of an image on the page."""
    # The first two and the next two numbers are the image's width and
    # height as they lie on the page, also when the image is turned.
    a, b, c, d = tuple(matrix)[:4]
    across = size[0] * 72 / math.hypot(a, b)
    down = size[1] * 72 / math.hypot(c, d)
    dpi = (down, across) if abs(b) > abs(a) else (across, down)
    # Fax scans have fewer lines than columns. They keep their proportions.
    return (max(dpi), max(dpi)) if max(dpi) > 1.01 * min(dpi) else dpi


def _scan_dpi(page: pymupdf.Page) -> tuple[tuple[float, float] | None, bool]:
    """The resolution of a scanned page, None for other pages, and whether
    lines or text can be seen on the page."""
    # MuPDF gives the positions of images before the page's own rotation.
    turn = page.rotation_matrix
    infos = page.get_image_info()
    masks = _mask_sizes(page) if any(info["has-mask"] for info in infos) else {}
    shares, images = [], []
    for info in infos:
        covered = pymupdf.Rect(info["bbox"]) * turn & page.rect
        share = 0 if covered.is_empty else covered.get_area() / page.rect.get_area()
        shares.append(share)
        if share:
            size = (info["width"], info["height"])
            matrix = pymupdf.Matrix(info["transform"]) * turn
            dpi = _image_dpi(size, matrix)
            # Some scanners store the ink as a sharp mask over a coarse colour.
            if info["has-mask"] and size in masks:
                dpi = max(dpi, _image_dpi(masks[size], matrix), key=max)
            images.append((dpi, share))

    ink, position = False, 0
    for kind, box in page.get_bboxlog():
        if kind in ("fill-image", "fill-imgmask"):
            # Text below the scan itself cannot be seen.
            if (position < len(infos) and shares[position] >= SCAN_COVERAGE
                    and kind == "fill-image" and not infos[position]["has-mask"]):
                ink = False
            position += 1
        elif kind in ("fill-path", "stroke-path", "fill-text", "stroke-text", "fill-shade"):
            # A straight line has no area, so it gets a margin.
            ink = ink or ((pymupdf.Rect(box) + (-1, -1, 1, 1)) * turn).intersects(page.rect)

    if sum(shares) < SCAN_COVERAGE:
        return None, ink
    covered = 0
    for dpi, share in sorted(images, key=lambda image: max(image[0]), reverse=True):
        covered += share
        if covered >= SHARP_COVERAGE:
            break
    return dpi, ink


def _read_layout(path: Path, page_index: int) -> Layout:
    key = (*_file_key(path), page_index)
    # Without the lock, so that an image in the cache does not wait for a page
    # that is being rendered.
    layout = _layouts.get(key)
    if layout is None:
        with _pdf_lock:
            page = _get_pdf_page(path, page_index)
            layout = (page.rect.width / 72, page.rect.height / 72, *_scan_dpi(page))
            _layouts[key] = layout
            while len(_layouts) > _LAYOUT_ITEMS:
                _layouts.popitem(last=False)
    return layout


def _render_size(path: Path, page_index: int, pdf_dpi: int, max_side: int) -> tuple[int, int] | None:
    """Width and height in pixels at which to render a PDF page, None for image files.

    Scans are never enlarged, and other pages never go above pdf_dpi. A scan
    that also has lines or text is rendered in pdf_dpi at least.
    """
    if not _is_pdf(path):
        return None
    width, height, scan_dpi, ink = _read_layout(path, page_index)
    dpi_x, dpi_y = scan_dpi or (pdf_dpi, pdf_dpi)
    if ink and max(dpi_x, dpi_y) < pdf_dpi:
        dpi_x = dpi_y = pdf_dpi
    width, height = width * dpi_x, height * dpi_y
    limit = min(max_side, MAX_PDF_SIDE) if max_side > 0 else MAX_PDF_SIDE
    scale = min(1, limit / max(width, height))
    return max(1, round(width * scale)), max(1, round(height * scale))


# Messages of MuPDF after which a part of the page is missing.
_LOST_PART = re.compile(r"cannot load content stream|JPX|cannot (complete|decode) jbig2"
                        r"|cannot (decode|render) image")
# Messages that also come when only the last bytes of an image are missing,
# which is common and does no harm.
_CUT_IMAGE = re.compile(r"padding truncated image|premature end|read error|ignoring zlib error")
# Messages that matter when nothing at all was drawn.
_NOT_DRAWN = re.compile(r"^(syntax error|non-page object|premature end|format error: object is not)",
                        re.MULTILINE)

# An image may lack this share of its rows before the page counts as damaged.
_CUT_SHARE = 0.02


def _has_cut_image(page: pymupdf.Page) -> bool:
    """Whether the data of an image on the page ends well before its last row."""
    document = page.parent
    channels = {(info["width"], info["height"]): info["colorspace"] for info in page.get_image_info()}
    for xref, mask, width, height, depth, colour, _, _, encoding, *_ in page.get_images(full=True):
        count = 1 if colour == "Indexed" else channels.get((width, height)) or 1
        row = (width * depth * count + 7) // 8
        data = document.xref_stream(xref) or b""
        if "JPX" in encoding:
            continue  # comes as it is stored, and has messages of its own
        if len(data) < (1 - _CUT_SHARE) * row * height:
            return True
        if "DCT" in encoding:
            # The JPEG decoder fills the rows it has no data for with medium gray.
            end = np.frombuffer(data, np.uint8)[-math.ceil(_CUT_SHARE * height) * row:]
            if end.min(initial=127) >= 127 and end.max(initial=128) <= 128:
                return True
    return False


def _check_page(page: pymupdf.Page, pixels: np.ndarray, messages: str) -> None:
    """Raise when MuPDF could not draw all of the page. It only gives warnings
    and leaves the missing part white, gray or black."""
    if (_LOST_PART.search(messages)
            or _CUT_IMAGE.search(messages) and _has_cut_image(page)
            or _NOT_DRAWN.search(messages) and pixels.min() == pixels.max()):
        # Otherwise the half-read image would be used without a message next time.
        pymupdf.TOOLS.store_shrink(100)
        raise ValueError(f"page {page.number + 1} is damaged. Replace the file with an intact copy.")


def _load_pdf_page(path: Path, page_index: int, size: tuple[int, int]) -> np.ndarray:
    width, height = size
    with _pdf_lock:
        pymupdf.TOOLS.mupdf_warnings()  # also forgets the messages so far
        page = _get_pdf_page(path, page_index)
        # Whole pixels in both directions keep the pixels of a scan as they are.
        matrix = pymupdf.Matrix(width / page.rect.width, height / page.rect.height)
        pixmap = page.get_pixmap(matrix=matrix, colorspace=pymupdf.csRGB, alpha=False)
        rgb = np.frombuffer(pixmap.samples, np.uint8).reshape(
            pixmap.height, pixmap.stride)[:, :pixmap.width * 3]
        rgb = rgb.reshape(pixmap.height, pixmap.width, 3)
        messages = pymupdf.TOOLS.mupdf_warnings()
        if messages:
            _check_page(page, rgb, messages)
        # A rounding error in MuPDF can add a row or a column.
        return cv2.cvtColor(rgb[:height, :width], cv2.COLOR_RGB2BGR)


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


def load_page(path: Path, page_index: int = 0, *, pdf_dpi: int = 200,
              max_side: int = 0) -> np.ndarray:
    """One page as a BGR uint8 array. The array is shared and read-only.

    A scanned PDF page comes in the resolution of the scan, any other PDF page
    in pdf_dpi. With max_side, a PDF page is rendered with its longest side at
    most that long. Image files always come in full size.
    """
    path = Path(path)
    if page_index < 0:
        raise IndexError("The page index cannot be negative.")
    size = _render_size(path, page_index, pdf_dpi, max_side)
    key = (*_file_key(path), page_index, size)
    with _page_cache_lock:
        if key in _page_cache:
            _page_cache.move_to_end(key)
            return _page_cache[key]
    page = _load_pdf_page(path, page_index, size) if size else _load_image_page(path, page_index)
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


_DAY = 24 * 60 * 60
_CACHE_FOLDER = re.compile(r"[0-9a-f]{2}")
_CACHE_FILE = re.compile(r"[0-9a-f]{64}\.jpg")
_CACHE_LEFTOVER = re.compile(r"tmp[a-z0-9_]{8}\.tmp")


def prune_cache(cache_dir: Path, limit: int) -> None:
    """Delete the files that were not used for the longest time until the rest
    has at most `limit` bytes, and what an interrupted write left behind. Files
    that the cache did not make stay."""
    files = []
    for folder in _entries(cache_dir):
        if not (_CACHE_FOLDER.fullmatch(folder.name) and folder.is_dir(follow_symlinks=False)):
            continue
        for entry in _entries(folder.path):
            leftover = _CACHE_LEFTOVER.fullmatch(entry.name)
            if not leftover and not (_CACHE_FILE.fullmatch(entry.name) and entry.name[:2] == folder.name):
                continue
            try:
                if not entry.is_file(follow_symlinks=False):
                    continue
                stat = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if not leftover:
                files.append((stat.st_mtime, stat.st_size, entry.path))
            elif time.time() - stat.st_mtime > _DAY:  # a newer one may still be written
                _delete(entry.path)
    total = sum(size for _, size, _ in files)
    for _, size, path in sorted(files):
        if total <= limit:
            break
        _delete(path)
        total -= size


def _entries(folder) -> list[os.DirEntry]:
    try:
        with os.scandir(folder) as entries:
            return list(entries)
    except OSError:
        return []


def _delete(path: str) -> None:
    try:
        os.unlink(path)
    except OSError as error:
        log.warning("Could not delete a file from the image cache: %s", error)


def image_tag(path: Path, page_index: int, **options) -> str:
    """Changes whenever the file or the options do. Reads nothing but the
    file's size and time, so it never waits for a page that is being rendered."""
    key = [CACHE_VERSION, *_file_key(Path(path)), page_index, options]
    return hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()[:32]


def _cached(cache_dir: Path | None, path: Path, key: dict, render) -> bytes:
    """Return the cached bytes for `key`, or call `render` and store them."""
    if cache_dir is None:
        return render()
    name, mtime, size = _file_key(path)
    key = {"version": CACHE_VERSION, "path": name, "mtime": mtime, "size": size, **key}
    name = hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()
    target = Path(cache_dir) / name[:2] / f"{name}.jpg"
    try:
        data = target.read_bytes()
    except OSError:
        data = None
    if data is not None:
        # The modification time says when the file was last used, to the day.
        with suppress(OSError):
            if time.time() - target.stat().st_mtime > _DAY:
                os.utime(target)
        return data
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
        {"kind": "processed", "index": page_index, "params": p,
         "render": _render_size(path, page_index, pdf_dpi, p["max_side"])},
        lambda: encode_jpeg(
            preprocess(load_page(path, page_index, pdf_dpi=pdf_dpi, max_side=p["max_side"]), p),
            p["jpeg_quality"]))


def render_original(path: Path, page_index: int, *, pdf_dpi: int = 200,
                    max_side: int = 0, rotate: int = 0,
                    cache_dir: Path | None = None) -> bytes:
    """The untouched page as JPEG bytes, optionally rotated and shrunk."""
    path = Path(path)
    return _cached(
        cache_dir, path,
        {"kind": "original", "index": page_index, "max_side": max_side, "rotate": rotate,
         "render": _render_size(path, page_index, pdf_dpi, max_side)},
        lambda: encode_jpeg(
            _rotate(_shrink(load_page(path, page_index, pdf_dpi=pdf_dpi, max_side=max_side),
                            max_side), rotate),
            ORIGINAL_JPEG_QUALITY))
