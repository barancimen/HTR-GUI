import io
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import cv2
import numpy as np
import pymupdf
import pytest
from PIL import Image

from htr import defaults, imaging


@pytest.fixture(autouse=True)
def empty_page_cache():
    imaging._page_cache.clear()
    imaging._layouts.clear()


def halves(left, right, width=40, height=20):
    """An RGB image with a different colour in each half."""
    array = np.zeros((height, width, 3), np.uint8)
    array[:, :width // 2] = left
    array[:, width // 2:] = right
    return Image.fromarray(array)


def decode(data: bytes) -> np.ndarray:
    return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_UNCHANGED)


def notebook_page(height=1000, width=800):
    """Dark and faint strokes on paper that gets darker to the right."""
    light = np.linspace(230, 90, width)[None, :].repeat(height, 0)
    light[:, width * 3 // 4:] *= 0.6
    ink = np.ones((height, width))
    ink[200:204, 50:-50] = 0.2
    ink[400:404, 50:-50] = 0.85
    noise = np.random.default_rng(0).normal(0, 1.5, (height, width))
    gray = (light * ink + noise).clip(0, 255).astype(np.uint8)
    return cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)


# --- Loading ----------------------------------------------------------------

def test_load_rgb_gives_bgr(tmp_path):
    halves((255, 0, 0), (0, 0, 255)).save(tmp_path / "a.png")
    page = imaging.load_page(tmp_path / "a.png")
    assert page.shape == (20, 40, 3) and page.dtype == np.uint8
    assert page[5, 5].tolist() == [0, 0, 255]
    assert page[5, 35].tolist() == [255, 0, 0]
    assert len(imaging.fingerprints(tmp_path / "a.png")) == 1


@pytest.mark.parametrize("suffix", [".png", ".tif"])
def test_load_16_bit(tmp_path, suffix):
    array = np.full((20, 40), 65535, np.uint16)
    array[:, 20:] = 32896
    path = tmp_path / f"deep{suffix}"
    Image.fromarray(array).save(path)
    page = imaging.load_page(path)
    assert page.shape == (20, 40, 3) and page.dtype == np.uint8
    assert page[5, 5].tolist() == [255] * 3
    assert page[5, 35].tolist() == [128] * 3


def test_load_16_bit_colour(tmp_path):
    array = np.zeros((20, 40, 3), np.uint16)
    array[:] = (65535, 32896, 0)
    cv2.imwrite(str(tmp_path / "deep.png"), array)
    assert imaging.load_page(tmp_path / "deep.png")[5, 5].tolist() == [255, 128, 0]


def test_load_rgba_on_white(tmp_path):
    array = np.zeros((20, 40, 4), np.uint8)
    array[:, 20:, 3] = 255
    Image.fromarray(array).save(tmp_path / "a.png")
    page = imaging.load_page(tmp_path / "a.png")
    assert page[5, 5].tolist() == [255] * 3
    assert page[5, 35].tolist() == [0] * 3


def test_load_palette(tmp_path):
    image = halves((255, 0, 0), (0, 0, 255)).quantize(4)
    assert image.mode == "P"
    image.save(tmp_path / "a.png")
    assert imaging.load_page(tmp_path / "a.png")[5, 5].tolist() == [0, 0, 255]
    image.save(tmp_path / "b.png", transparency=image.getpixel((5, 5)))
    page = imaging.load_page(tmp_path / "b.png")
    assert page[5, 5].tolist() == [255] * 3
    assert page[5, 35].tolist() == [255, 0, 0]


@pytest.mark.parametrize("mode", ["L", "1", "LA"])
def test_load_gray_modes(tmp_path, mode):
    halves((255, 255, 255), (0, 0, 0)).convert("L").convert(mode).save(tmp_path / "a.png")
    page = imaging.load_page(tmp_path / "a.png")
    assert page.shape == (20, 40, 3)
    assert page[5, 5].tolist() == [255] * 3 and page[5, 35].tolist() == [0] * 3


def test_load_cmyk_jpeg(tmp_path):
    halves((255, 255, 255), (200, 30, 30)).convert("CMYK").save(tmp_path / "a.jpg", quality=95)
    page = imaging.load_page(tmp_path / "a.jpg")
    assert page.shape == (20, 40, 3)
    assert page[5, 5].min() > 245
    assert np.abs(page[5, 35].astype(int) - [30, 30, 200]).max() < 15


def test_multi_frame_tiff(tmp_path):
    path = tmp_path / "a.tiff"
    frames = [Image.new("RGB", (30 + i, 20), (i * 100, 0, 0)) for i in range(3)]
    frames[0].save(path, save_all=True, append_images=frames[1:])
    assert len(set(imaging.fingerprints(path))) == 3
    for i in range(3):
        page = imaging.load_page(path, i)
        assert page.shape == (20, 30 + i, 3) and page[0, 0].tolist() == [0, 0, i * 100]
    with pytest.raises(IndexError):
        imaging.load_page(path, 3)


def test_pdf(tmp_path):
    path = tmp_path / "a.PDF"
    with pymupdf.open() as document:
        document.new_page(width=144, height=288)
        document.new_page(width=288, height=144).draw_rect((0, 0, 144, 144), fill=(1, 0, 0), color=None)
        document.save(path)
    assert len(set(imaging.fingerprints(path))) == 2
    assert imaging.load_page(path).shape == (800, 400, 3)
    page = imaging.load_page(path, 1, pdf_dpi=72)
    assert page.shape == (144, 288, 3)
    assert page[70, 70].tolist() == [0, 0, 255] and page[70, 200].tolist() == [255] * 3
    for index in (2, -1):
        with pytest.raises(IndexError):
            imaging.load_page(path, index)


def test_pdf_with_password(tmp_path):
    with pymupdf.open() as document:
        document.new_page()
        document.save(tmp_path / "a.pdf", encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="x")
    with pytest.raises(ValueError, match="password"):
        imaging.fingerprints(tmp_path / "a.pdf")


@pytest.mark.parametrize("suffix", [".jpg", ".png", ".tif"])
def test_exif_orientation(tmp_path, suffix):
    exif = Image.Exif()
    exif[0x0112] = 6  # shown after turning 90 degrees clockwise
    path = tmp_path / f"a{suffix}"
    halves((255, 255, 255), (0, 0, 0)).save(path, exif=exif)
    page = imaging.load_page(path)
    assert page.shape == (40, 20, 3)
    assert page[5, 10].min() > 240 and page[35, 10].max() < 15


def test_page_cache(tmp_path, monkeypatch):
    path = tmp_path / "a.png"
    Image.new("RGB", (30, 20), "white").save(path)
    first = imaging.load_page(path)
    assert imaging.load_page(path) is first
    assert not first.flags.writeable
    Image.new("RGB", (31, 20), "black").save(path)
    os.utime(path, (1, 1))
    assert imaging.load_page(path).shape == (20, 31, 3)
    for i in range(12):
        Image.new("RGB", (30, 20)).save(tmp_path / f"{i}.png")
        imaging.load_page(tmp_path / f"{i}.png")
    assert len(imaging._page_cache) == 8
    monkeypatch.setattr(imaging, "_PAGE_CACHE_BYTES", 4000)
    Image.new("RGB", (30, 21)).save(tmp_path / "last.png")
    imaging.load_page(tmp_path / "last.png")
    assert len(imaging._page_cache) == 2


# --- Scanned PDF pages ------------------------------------------------------

A5_INCHES = (148 / 25.4, 210 / 25.4)


def scan_pdf(path, dpi, *, inches=A5_INCHES, turn=0, rotation=0, crop=None):
    """A PDF page filled by one JPEG with a dark top left corner. Returns the image size."""
    width, height = (round(side * dpi) for side in inches)
    image = np.full((height, width, 3), 230, np.uint8)
    image[:height // 4, :width // 4] = 20
    page_size = inches[::-1] if turn in (90, 270) else inches
    with pymupdf.open() as document:
        page = document.new_page(width=page_size[0] * 72, height=page_size[1] * 72)
        page.insert_image(page.rect, stream=imaging.encode_jpeg(image), rotate=turn,
                          keep_proportion=False)
        if crop:
            page.set_cropbox(crop)
        page.set_rotation(rotation)
        document.save(path)
    return width, height


@pytest.mark.parametrize("dpi, width, height", [(300, 1748, 2480), (600, 3496, 4961)])
def test_scan_keeps_its_own_resolution(tmp_path, dpi, width, height):
    path = tmp_path / "a.pdf"
    assert scan_pdf(path, dpi) == (width, height)
    assert imaging._read_layout(path, 0)[2] == pytest.approx((dpi, dpi), rel=0.001)
    page = imaging.load_page(path, pdf_dpi=72)
    assert page.shape == (height, width, 3)
    # The pixels of the scan come through without being resampled.
    assert page[height // 8, width // 8].tolist() == [20] * 3
    assert page[-1, -1].tolist() == [230] * 3
    assert imaging.load_page(path, max_side=320).shape == (320, round(320 * width / height), 3)


@pytest.mark.parametrize("turn", [0, 90])
@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_turned_scan(tmp_path, turn, rotation):
    path = tmp_path / "a.pdf"
    width, height = scan_pdf(path, 150, turn=turn, rotation=rotation)
    sideways = (turn + rotation) % 180 == 90
    assert imaging._read_layout(path, 0)[2] == pytest.approx((150, 150), rel=0.002)
    page = imaging.load_page(path)
    assert page.shape[:2] == ((width, height) if sideways else (height, width))
    corners = [page[y, x].max() < 60 for y, x in ((20, 20), (20, -20), (-20, -20), (-20, 20))]
    assert sum(corners) == 1


@pytest.mark.parametrize("rotation", [0, 90])
def test_scan_with_crop_box(tmp_path, rotation):
    path = tmp_path / "a.pdf"
    scan_pdf(path, 300, rotation=rotation, crop=pymupdf.Rect(36, 36, 360, 540))
    assert imaging._read_layout(path, 0)[2] == pytest.approx((300, 300), rel=0.001)
    shape = (2100, 1350, 3)
    assert imaging.load_page(path).shape == (shape if rotation == 0 else (1350, 2100, 3))


def test_scan_with_margin(tmp_path):
    stream = imaging.encode_jpeg(np.full((900, 600), 200, np.uint8))
    with pymupdf.open() as document:
        nearly = document.new_page(width=152, height=224)
        nearly.insert_image(pymupdf.Rect(4, 4, 148, 220), stream=stream)
        photo = document.new_page(width=300, height=400)
        photo.insert_image(pymupdf.Rect(4, 4, 148, 220), stream=stream)
        document.save(tmp_path / "a.pdf")
    assert imaging._read_layout(tmp_path / "a.pdf", 0)[2] == pytest.approx((300, 300))
    assert imaging._read_layout(tmp_path / "a.pdf", 1)[2] is None


def test_fax_scan_keeps_its_proportions(tmp_path):
    stream = imaging.encode_jpeg(np.full((200, 400), 200, np.uint8))
    with pymupdf.open() as document:
        page = document.new_page(width=144, height=144)
        page.insert_image(page.rect, stream=stream, keep_proportion=False)
        document.save(tmp_path / "a.pdf")
    assert imaging.load_page(tmp_path / "a.pdf").shape == (400, 400, 3)


def test_text_page_uses_pdf_dpi(tmp_path):
    path = tmp_path / "a.pdf"
    with pymupdf.open() as document:
        document.new_page(width=360, height=720).insert_text((72, 72), "Some text")
        document.save(path)
    assert imaging._read_layout(path, 0)[2] is None
    assert imaging.load_page(path).shape == (2000, 1000, 3)
    assert imaging.load_page(path, pdf_dpi=100).shape == (1000, 500, 3)
    assert imaging.load_page(path, max_side=500).shape == (500, 250, 3)
    assert imaging.load_page(path, max_side=4000).shape == (2000, 1000, 3)
    assert imaging.load_page(path, pdf_dpi=1200).shape == (5000, 2500, 3)


def test_largest_size(tmp_path):
    path = tmp_path / "a.pdf"
    scan_pdf(path, 600, inches=(2, 10))
    assert imaging.load_page(path).shape == (5000, 1000, 3)
    assert imaging.load_page(path, max_side=6000).shape == (5000, 1000, 3)


def test_max_side_never_enlarges_a_scan(tmp_path):
    path = tmp_path / "a.pdf"
    width, height = scan_pdf(path, 100)
    assert imaging.load_page(path, max_side=2048).shape == (height, width, 3)
    assert decode(imaging.render_processed(path, 0, None)).shape == (height, width)
    for max_side in (1, 319, 320, 511):
        assert max(imaging.load_page(path, max_side=max_side).shape) == max(max_side, 3)


def test_scan_is_processed_at_the_wanted_size(tmp_path):
    path = tmp_path / "a.pdf"
    width, height = scan_pdf(path, 300)
    assert decode(imaging.render_processed(path, 0, None)).shape == (2048, 1444)
    assert decode(imaging.render_processed(path, 0, {"rotate": 90})).shape == (1444, 2048)
    assert decode(imaging.render_processed(path, 0, {"max_side": 0})).shape == (height, width)
    assert decode(imaging.render_original(path, 0)).shape == (height, width, 3)
    assert decode(imaging.render_original(path, 0, max_side=320, rotate=90)).shape == (226, 320, 3)


def test_pdf_cache_keys(tmp_path):
    cache = tmp_path / "cache"
    scanned, text = tmp_path / "scan.pdf", tmp_path / "text.pdf"
    scan_pdf(scanned, 100)
    with pymupdf.open() as document:
        document.new_page(width=360, height=720)
        document.save(text)

    def files_after(path, **options):
        imaging.render_original(path, 0, cache_dir=cache, **options)
        imaging.render_processed(path, 0, None, cache_dir=cache, pdf_dpi=options.get("pdf_dpi", 200))
        return len(list(cache.rglob("*.jpg")))

    assert files_after(scanned) == 2
    assert files_after(scanned, pdf_dpi=90) == 2
    assert files_after(scanned, max_side=320) == 3
    assert files_after(text) == 5
    assert files_after(text, pdf_dpi=90) == 7
    assert imaging.load_page(scanned) is imaging.load_page(scanned, pdf_dpi=90)
    assert imaging.load_page(scanned) is not imaging.load_page(scanned, max_side=320)
    assert imaging.load_page(text) is not imaging.load_page(text, pdf_dpi=90)

    scan_pdf(scanned, 120)
    os.utime(scanned, (1, 1))
    assert imaging.load_page(scanned).shape == (992, 699, 3)
    assert files_after(scanned) == 9


def test_open_documents(tmp_path, monkeypatch):
    for document in imaging._documents.values():
        document.close()
    imaging._documents.clear()
    path = tmp_path / "a.pdf"
    scan_pdf(path, 50)
    imaging.load_page(path)
    (first,) = imaging._documents.values()
    with monkeypatch.context() as patch:
        patch.setattr(imaging, "_open_pdf", lambda path: pytest.fail("opened again"))
        imaging.load_page(path, max_side=100)
    os.utime(path, (1, 1))
    imaging.load_page(path)
    assert first.is_closed and len(imaging._documents) == 1
    for i in range(6):
        scan_pdf(tmp_path / f"{i}.pdf", 50)
    with ThreadPoolExecutor(8) as pool:
        shapes = set(pool.map(
            lambda i: imaging.load_page(tmp_path / f"{i % 6}.pdf", max_side=100 + i % 2).shape[0],
            range(48)))
    assert shapes == {100, 101}
    assert len(imaging._documents) == imaging._DOCUMENT_ITEMS


# --- Layered PDF pages ------------------------------------------------------

def jpeg(width, height, value=230):
    return imaging.encode_jpeg(np.full((height, width), value, np.uint8))


def png(width, height):
    array = np.zeros((height, width), np.uint8)
    array[::4] = 255
    return cv2.imencode(".png", array)[1].tobytes()


def layered(path, draw, rotation=0):
    """A page of 4 by 6 inches. Returns (resolution, has lines or text)."""
    with pymupdf.open() as document:
        page = document.new_page(width=288, height=432)
        draw(page)
        page.set_rotation(rotation)
        document.save(path)
    return imaging._read_layout(path, 0)[2:]


@pytest.mark.parametrize("rotation", [0, 90])
def test_sharp_mask_over_coarse_layers(tmp_path, rotation):
    def draw(page):
        page.insert_image(page.rect, stream=jpeg(400, 600))
        page.insert_image(page.rect, stream=jpeg(200, 300, 30), mask=png(1200, 1800))
    path = tmp_path / "a.pdf"
    dpi, ink = layered(path, draw, rotation)
    assert dpi == pytest.approx((300, 300)) and not ink
    page = imaging.load_page(path)
    assert sorted(page.shape[:2]) == [1200, 1800]
    # The fine lines of the mask are still there.
    assert np.ptp(page[600, 600:616].astype(int), axis=0).max() > 150 or \
        np.ptp(page[600:616, 600].astype(int), axis=0).max() > 150


def test_sharp_part_of_a_page(tmp_path):
    def draw(part):
        def add(page):
            page.insert_image(page.rect, stream=jpeg(400, 600))
            page.insert_image(part, stream=jpeg(round(part.width * 5), round(part.height * 5), 30))
        return add
    large, logo = pymupdf.Rect(40, 40, 240, 240), pymupdf.Rect(10, 10, 60, 50)
    assert layered(tmp_path / "a.pdf", draw(large))[0] == pytest.approx((360, 360))
    assert layered(tmp_path / "b.pdf", draw(logo))[0] == pytest.approx((100, 100))


def test_scan_in_strips(tmp_path):
    def draw(page):
        for top in range(0, 432, 36):
            page.insert_image(pymupdf.Rect(0, top, 288, top + 36), stream=jpeg(1200, 150),
                              keep_proportion=False)
    assert layered(tmp_path / "a.pdf", draw)[0] == pytest.approx((300, 300))


@pytest.mark.parametrize("add", [
    lambda page: page.draw_line((50, 100), (200, 100)),
    lambda page: page.insert_text((50, 100), "Seen")])
def test_scan_with_lines_or_text_uses_pdf_dpi(tmp_path, add):
    def draw(page):
        page.insert_image(page.rect, stream=jpeg(400, 600))
        add(page)
    path = tmp_path / "a.pdf"
    assert layered(path, draw) == (pytest.approx((100, 100)), True)
    assert imaging.load_page(path, pdf_dpi=200).shape == (1200, 800, 3)
    assert imaging.load_page(path, pdf_dpi=72).shape == (600, 400, 3)


def test_unseen_text_does_not_count(tmp_path):
    def draw(page):
        page.insert_text((50, 100), "Below the scan")
        page.insert_image(page.rect, stream=jpeg(400, 600))
        page.insert_text((50, 100), "Found by OCR", render_mode=3)
    path = tmp_path / "a.pdf"
    assert layered(path, draw) == (pytest.approx((100, 100)), False)
    assert imaging.load_page(path, pdf_dpi=200).shape == (600, 400, 3)


def test_text_below_a_see_through_image_counts(tmp_path):
    def draw(page):
        page.insert_text((50, 100), "Seen")
        page.insert_image(page.rect, stream=jpeg(200, 300), mask=png(200, 300))
    assert layered(tmp_path / "a.pdf", draw)[1]


# --- Damaged PDF pages ------------------------------------------------------

def page_with_changed_stream(path, suffix, change):
    """A scanned page whose image data went through `change`."""
    image = cv2.imencode(suffix, notebook_page(400, 300))[1].tobytes()
    with pymupdf.open() as document:
        page = document.new_page(width=216, height=288)
        page.insert_image(page.rect, stream=image)
        xref = page.get_images()[0][0]
        encoding = document.xref_get_key(xref, "Filter")[1]
        document.update_stream(xref, change(document.xref_stream_raw(xref)), compress=0)
        document.xref_set_key(xref, "Filter", encoding)
        document.save(path)


@pytest.mark.parametrize("suffix", [".jpg", ".png", ".jp2"])
@pytest.mark.parametrize("change", [
    lambda data: data[:len(data) // 2], lambda data: data[:100] + bytes(len(data) // 2), lambda data: b""])
def test_damaged_image_in_a_pdf(tmp_path, suffix, change):
    path = tmp_path / "a.pdf"
    page_with_changed_stream(path, suffix, change)
    for _ in range(2):  # MuPDF keeps images, and then gives no second warning
        with pytest.raises(ValueError, match="page 1 is damaged"):
            imaging.load_page(path)
    with pytest.raises(ValueError, match="page 1 is damaged"):
        imaging.render_processed(path, 0, None, cache_dir=tmp_path / "cache")
    assert not list(tmp_path.rglob("cache/**/*.jpg"))


@pytest.mark.parametrize("suffix, missing", [(".jpg", 2), (".jpg", 1), (".png", 5)])
def test_missing_last_bytes_do_no_harm(tmp_path, suffix, missing):
    path = tmp_path / "a.pdf"
    page_with_changed_stream(path, suffix, lambda data: data[:-missing])
    assert imaging.load_page(path).shape == (400, 300, 3)


def test_pdf_file_that_was_cut_off(tmp_path):
    path = tmp_path / "a.pdf"
    with pymupdf.open() as document:
        for seed in range(4):
            noise = np.random.default_rng(seed).integers(100, 250, (400, 300), np.uint8)
            page = document.new_page(width=216, height=288)
            page.insert_image(page.rect, stream=imaging.encode_jpeg(noise))
        data = document.tobytes()
    path.write_bytes(data[:len(data) * 6 // 10])
    assert imaging.load_page(path, 0).std() > 10
    for index in (2, 3):
        with pytest.raises(ValueError, match=f"page {index + 1} is damaged"):
            imaging.load_page(path, index)


def test_repaired_pdf_is_shown(tmp_path):
    path = tmp_path / "a.pdf"
    with pymupdf.open() as document:
        page = document.new_page(width=216, height=288)
        page.insert_image(page.rect, stream=imaging.encode_jpeg(notebook_page(400, 300)))
        contents = page.get_contents()[0]
        document.update_stream(contents, b"what is this\n" + document.xref_stream(contents) + b"\nQ Q >>")
        document.xref_set_key(page.xref, "Type", "null")
        document.new_page()
        data = document.tobytes()
    path.write_bytes(data[:data.rindex(b"xref")])
    assert imaging.load_page(path, 0).std() > 10
    assert imaging.load_page(path, 1).min() == 255  # an empty page is not damaged


# --- Fingerprints -----------------------------------------------------------

def add_scan(document, seed, rotation=0):
    image = np.random.default_rng(seed).integers(100, 250, (80, 60), np.uint8)
    page = document.new_page(width=60, height=80)
    page.insert_image(page.rect, stream=imaging.encode_jpeg(image))
    page.set_rotation(rotation)


def test_pdf_fingerprints_survive_other_programs(tmp_path):
    path = tmp_path / "a.pdf"
    with pymupdf.open() as document:
        for seed in range(4):
            add_scan(document, seed)
        document.new_page(width=60, height=80)
        document.new_page(width=60, height=80)
        document.new_page(width=70, height=80)
        document.save(path)
    prints = imaging.fingerprints(path)
    assert len(set(prints)) == 6 and prints[4] == prints[5]

    with pymupdf.open(path) as document:
        document.delete_page(0)
        document[1].set_rotation(90)
        document.save(tmp_path / "shorter.pdf", garbage=4, deflate=True)
        with pymupdf.open() as copy:
            copy.insert_pdf(document)
            copy.save(tmp_path / "copy.pdf")
    assert imaging.fingerprints(tmp_path / "shorter.pdf") == prints[1:]
    assert imaging.fingerprints(tmp_path / "copy.pdf") == prints[1:]


def test_fingerprint_of_scans_inside_forms(tmp_path):
    with pymupdf.open() as inner, pymupdf.open() as document:
        for seed in range(2):
            add_scan(inner, seed)
        for seed in range(2):
            page = document.new_page(width=60, height=80)
            page.show_pdf_page(page.rect, inner, seed)
        document.save(tmp_path / "a.pdf")
    assert len(set(imaging.fingerprints(tmp_path / "a.pdf"))) == 2


def test_fingerprint_of_a_mask(tmp_path):
    with pymupdf.open() as document:
        for step in (2, 4):
            mask = np.zeros((80, 60), np.uint8)
            mask[::step] = 255
            page = document.new_page(width=60, height=80)
            page.insert_image(page.rect, stream=jpeg(60, 80), mask=cv2.imencode(".png", mask)[1].tobytes())
        document.save(tmp_path / "a.pdf")
    assert len(set(imaging.fingerprints(tmp_path / "a.pdf"))) == 2


def test_tiff_fingerprints_follow_the_frames(tmp_path):
    frames = [Image.fromarray(np.random.default_rng(i).integers(0, 250, (40, 30), np.uint8)) for i in range(4)]
    for name, chosen in (("a.tif", frames), ("b.tif", frames[:0:-1])):
        chosen[0].save(tmp_path / name, save_all=True, append_images=chosen[1:], compression="tiff_lzw")
    prints = imaging.fingerprints(tmp_path / "a.tif")
    assert len(set(prints)) == 4
    assert imaging.fingerprints(tmp_path / "b.tif") == prints[:0:-1]


# --- Parameters -------------------------------------------------------------

@pytest.mark.parametrize("params", [None, {}, [], "text", 5])
def test_normalize_gives_defaults(params):
    result = imaging.normalize_params(params)
    assert result == defaults.DEFAULT_PREPROCESS
    assert result is not defaults.DEFAULT_PREPROCESS


@pytest.mark.parametrize("key, value, expected", [
    ("rotate", "90", 90), ("rotate", 45, 0), ("rotate", [90], 0),
    ("max_side", -5, 0), ("max_side", "99999", 6000), ("max_side", "1024.0", 1024),
    ("max_side", "abc", 2048), ("max_side", None, 2048), ("max_side", float("nan"), 2048),
    ("max_side", 10 ** 400, 2048), ("max_side", float("inf"), 2048),
    ("flatten_kernel", 52, 53), ("flatten_kernel", 53, 53), ("flatten_kernel", 0, 11),
    ("flatten_kernel", 200, 201), ("flatten_kernel", 999, 201),
    ("binarize_block", 4, 5), ("binarize_block", 150, 151), ("binarize_block", 1, 3),
    ("gamma", 0, 0.2), ("gamma", "1.5", 1.5), ("clip_low", 2, 2.0),
    ("grayscale", "false", False), ("grayscale", 0, False), ("grayscale", "on", True),
    ("grayscale", "maybe", True), ("grayscale", None, True), ("binarize", {}, False),
])
def test_normalize_values(key, value, expected):
    result = imaging.normalize_params({key: value, "unknown": 1})
    assert result == {**defaults.DEFAULT_PREPROCESS, key: expected}
    assert type(result[key]) is type(expected)
    assert imaging.normalize_params(result) == result


# --- Processing -------------------------------------------------------------

ALL_OFF = {"max_side": 0, "grayscale": False, "flatten_background": False,
           "autocontrast": False, "clahe": False}


def test_defaults_even_out_lighting_and_keep_faint_strokes():
    page = notebook_page()
    out = imaging.preprocess(page, None).astype(int)
    assert out.shape == (1000, 800)
    for x in (slice(100, 200), slice(400, 500), slice(650, 740)):
        paper = np.median(out[600:900, x])
        assert paper > 235
        assert out[201:203, x].mean() < 60
        assert paper - out[401:403, x].mean() > 40


def test_blank_page_does_not_turn_into_noise():
    noise = np.random.default_rng(0).normal(220, 2, (600, 400)).clip(0, 255).astype(np.uint8)
    out = imaging.preprocess(cv2.cvtColor(noise, cv2.COLOR_GRAY2BGR), {"clahe": False})
    assert out.mean() > 235 and out.std() < 20


@pytest.mark.parametrize("degrees, corner", [(0, (0, 0)), (90, (0, -1)), (180, (-1, -1)), (270, (-1, 0))])
def test_rotate_clockwise(degrees, corner):
    img = np.zeros((20, 40, 3), np.uint8)
    img[0, 0] = 255
    out = imaging.preprocess(img, {**ALL_OFF, "rotate": degrees})
    assert out.shape == ((40, 20, 3) if degrees in (90, 270) else (20, 40, 3))
    assert out[corner].min() > 240


def test_max_side_only_shrinks():
    img = np.full((200, 400, 3), 128, np.uint8)
    assert imaging.preprocess(img, {"max_side": 100}).shape == (50, 100)
    assert imaging.preprocess(img, {"max_side": 1000}).shape == (200, 400)
    assert imaging.preprocess(img, {"max_side": 0}).shape == (200, 400)


def test_colour_survives():
    page = notebook_page()
    page[600:604, 50:400] = (200, 40, 40)
    out = imaging.preprocess(page, {"grayscale": False})
    assert out.shape == page.shape
    b, _, r = out[601:603, 100:300].reshape(-1, 3).mean(0)
    assert b - r > 50


@pytest.mark.parametrize("grayscale", [True, False])
@pytest.mark.parametrize("block", [30, 31])
def test_binarize_is_black_and_white(grayscale, block):
    out = imaging.preprocess(notebook_page(), {
        "binarize": True, "binarize_block": block, "grayscale": grayscale})
    assert out.ndim == 2 and set(np.unique(out)) == {0, 255}


def test_gamma_direction():
    img = np.full((20, 20, 3), 128, np.uint8)
    values = [imaging.preprocess(img, {**ALL_OFF, "grayscale": True, "gamma": g})[0, 0]
              for g in (0.5, 1, 2)]
    assert values[0] < values[1] == 128 < values[2]


def test_sharpen_and_denoise():
    page = notebook_page(300, 300)
    base = {**ALL_OFF, "grayscale": True}
    plain = imaging.preprocess(page, base)
    assert imaging.preprocess(page, {**base, "sharpen": 1.5}).std() > plain.std()
    noisy = imaging.preprocess(page, {**base, "denoise": 10})
    assert noisy[250:290, 20:60].std() < plain[250:290, 20:60].std()


@pytest.mark.parametrize("shape", [(1, 1), (1, 300), (300, 1), (7, 9)])
@pytest.mark.parametrize("value", [0, 255])
def test_tiny_and_flat_images(shape, value):
    img = np.full((*shape, 3), value, np.uint8)
    for grayscale in (True, False):
        out = imaging.preprocess(img, {"grayscale": grayscale, "denoise": 5, "sharpen": 1,
                                       "flatten_kernel": 201, "binarize": False})
        assert out.shape[:2] == shape and out.dtype == np.uint8
    assert imaging.preprocess(img[..., 0], {"binarize": True}).shape == shape


def test_input_is_not_changed(tmp_path):
    page = notebook_page(200, 150)
    page.flags.writeable = False
    before = page.copy()
    for params in (None, ALL_OFF, {"grayscale": False, "rotate": 90, "sharpen": 1}):
        imaging.preprocess(page, params)
    assert (page == before).all()


# --- Output and disk cache --------------------------------------------------

def test_encode_jpeg():
    page = notebook_page(200, 150)
    small, large = imaging.encode_jpeg(page, 40), imaging.encode_jpeg(page, 95)
    assert len(small) < len(large)
    assert Image.open(io.BytesIO(small)).format == "JPEG"
    assert decode(imaging.encode_jpeg(page[..., 0])).shape == (200, 150)


@pytest.fixture
def scan(tmp_path):
    path = tmp_path / "scan.png"
    cv2.imwrite(str(path), notebook_page(400, 300))
    return path


def test_render_processed_cache(scan, tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    data = imaging.render_processed(scan, 0, None, cache_dir=cache)
    assert data == imaging.render_processed(scan, 0, None)
    assert decode(data).shape == (400, 300)

    with monkeypatch.context() as patch:
        patch.setattr(imaging, "load_page", lambda *a, **k: pytest.fail("not cached"))
        assert imaging.render_processed(scan, 0, {"unknown": 1}, cache_dir=cache) == data

    assert imaging.render_processed(scan, 0, {"gamma": 2}, cache_dir=cache) != data
    assert imaging.render_processed(scan, 0, {"jpeg_quality": 50}, cache_dir=cache) != data
    assert len(list(cache.rglob("*.jpg"))) == 3
    os.utime(scan, (1, 1))
    imaging.render_processed(scan, 0, None, cache_dir=cache)
    assert len(list(cache.rglob("*.jpg"))) == 4


def test_cache_with_simultaneous_requests(scan, tmp_path):
    cache = tmp_path / "cache"
    with ThreadPoolExecutor(8) as pool:
        results = set(pool.map(
            lambda _: imaging.render_processed(scan, 0, None, cache_dir=cache), range(24)))
    assert len(results) == 1
    files = [p for p in cache.rglob("*") if p.is_file()]
    assert len(files) == 1 and files[0].read_bytes() in results


def test_unwritable_cache_still_renders(scan, tmp_path):
    (tmp_path / "file").write_text("")
    data = imaging.render_original(scan, 0, cache_dir=tmp_path / "file" / "cache")
    assert decode(data) is not None


def test_render_original(scan, tmp_path):
    cache = tmp_path / "cache"
    assert decode(imaging.render_original(scan, 0, cache_dir=cache)).shape == (400, 300, 3)
    assert decode(imaging.render_original(scan, 0, max_side=320, rotate=90, cache_dir=cache)).shape == (240, 320, 3)
    assert decode(imaging.render_original(scan, 0, max_side=5000)).shape == (400, 300, 3)
    assert len(list(cache.rglob("*.jpg"))) == 2


def test_missing_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        imaging.render_original(tmp_path / "no.png", 0, cache_dir=tmp_path)


def cache_file(cache, name, size, days):
    path = cache / name[:2] / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(size))
    os.utime(path, (time.time() - days * 86400,) * 2)
    return path


def test_prune_cache_deletes_the_oldest_files(tmp_path):
    cache = tmp_path / "cache"
    old, middle, new = (cache_file(cache, digit * 64 + ".jpg", 100, days)
                        for digit, days in (("a", 9), ("b", 5), ("0", 1)))
    abandoned = cache_file(cache, "tmpab12cd_9.tmp", 10, 2)
    abandoned = abandoned.rename(old.parent / abandoned.name)
    writing = cache_file(cache, "tmpab12cd_8.tmp", 10, 0)
    writing = writing.rename(old.parent / writing.name)
    outside = tmp_path / ("c" * 64 + ".jpg")
    outside.write_bytes(bytes(1000))
    (cache / "cc").symlink_to(tmp_path)
    foreign = [cache_file(cache, name, 1000, 99) for name in (
        "aa-notes.jpg", "b" * 63 + ".jpg", "a" * 64 + ".png")]
    wrong_folder = cache / "aa" / ("d" * 64 + ".jpg")
    wrong_folder.write_bytes(bytes(1000))

    imaging.prune_cache(cache, 300)
    assert old.exists() and not abandoned.exists() and writing.exists()
    imaging.prune_cache(cache, 250)
    assert not old.exists() and middle.exists() and new.exists()
    imaging.prune_cache(cache, 0)
    assert not middle.exists() and not new.exists()
    assert all(path.exists() for path in (*foreign, outside, wrong_folder))
    imaging.prune_cache(tmp_path / "nothing here", 0)


def test_used_cache_file_counts_as_new(scan, tmp_path):
    cache = tmp_path / "cache"
    data = imaging.render_processed(scan, 0, None, cache_dir=cache)
    (path,) = cache.rglob("*.jpg")
    for days, refreshed in ((0.5, False), (3, True)):
        before = time.time() - days * 86400
        os.utime(path, (before, before))
        assert imaging.render_processed(scan, 0, None, cache_dir=cache) == data
        assert (path.stat().st_mtime > before + 1) == refreshed


@pytest.mark.parametrize("value, left", [("", 1), ("0", 0), ("many", 1)])
def test_cache_is_pruned_at_the_start(folders, monkeypatch, value, left):
    from fastapi.testclient import TestClient
    from htr.app import create_app
    monkeypatch.setenv("HTR_CACHE_GB", value)
    cache = folders["data"] / "cache"
    cache_file(cache, "a" * 64 + ".jpg", 100, 1)
    with TestClient(create_app()):
        for thread in threading.enumerate():
            if thread.name == "prune-cache":
                thread.join()
    assert len(list(cache.rglob("*.jpg"))) == left


# --- The image in the browser -----------------------------------------------

def test_browser_gets_a_short_answer_until_the_image_changes(library_client, scans, monkeypatch):
    page_id = library_client.get("/api/pages").json()["pages"][0]["id"]

    def ask(variant, tag=""):
        return library_client.get(f"/api/pages/{page_id}/image", params={"variant": variant},
                                  headers={"If-None-Match": tag})

    tags = {}
    for variant in ("processed", "original", "thumb"):
        answer = ask(variant)
        assert answer.status_code == 200
        assert answer.headers["cache-control"] == "private, no-cache"
        tags[variant] = answer.headers["etag"]
    assert len(set(tags.values())) == 3
    with monkeypatch.context() as patch:
        for name in ("render_processed", "render_original", "_read_layout"):
            patch.setattr(imaging, name, lambda *a, **k: pytest.fail("rendered again"))
        for variant, tag in tags.items():
            answer = ask(variant, f'"other", W/{tag}')
            assert (answer.status_code, answer.content) == (304, b"")
            assert answer.headers["etag"] == tag

    library_client.patch(f"/api/pages/{page_id}", json={"preprocess": {"gamma": 2}})
    assert ask("processed", tags["processed"]).status_code == 200
    assert ask("thumb", tags["thumb"]).status_code == 304
    library_client.patch(f"/api/pages/{page_id}", json={"preprocess": {"rotate": 90}})
    assert ask("thumb", tags["thumb"]).status_code == 200
    library_client.patch(f"/api/pages/{page_id}", json={"preprocess": None})
    assert ask("thumb", tags["thumb"]).status_code == 304
    os.utime(scans / "book.pdf", (1, 1))
    assert ask("thumb", tags["thumb"]).status_code == 200
