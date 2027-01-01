"""Builds a small sample library of fake notebook scans for testing the app.

Usage: python make_samples.py <output folder>
"""

import random
import sys
from pathlib import Path

import numpy as np
import pymupdf
from PIL import Image, ImageDraw, ImageFilter, ImageFont

FONT = "/usr/share/fonts/truetype/liberation/LiberationSerif-Italic.ttf"
W, H = 1240, 1754  # A4 at 150 dpi
# Grothendieck's 1971 "Hexenküche" sketch, public domain, from Wikimedia Commons.
SCAN = Path(__file__).with_name("hexenkueche-1971.jpg")

PAGES = [
    ("12 March 2019", [
        (0, "Went to the market with Anna in the morning"),
        (1, "bought tomatoes, cheese and some recieve paper"),
        (1, "the old man at the stall says hello"),
        (2, "he remembers my grandfather"),
        (0, "Idea for the garden shed"),
        (1, "roof should slope to the north side"),
    ], "house"),
    ("14 March 2019", [
        (0, "Raining all day, stayed in and read"),
        (1, "finished the book about lighthouses"),
        (0, "Call the plumber tomorow"),
        (1, "ask about the kitchen tap"),
        (2, "and the noise in the pipes"),
    ], None),
    ("Saturday, 16 March", [
        (0, "Tea with the neighbours, very nice"),
        (0, "Sketch of their cat sleeping on the wall"),
        (1, "it is called Snowy"),
    ], "cat"),
    ("20 March 2019", [
        (0, "Notes from the lecture"),
        (1, "three kinds of clouds"),
        (2, "cumulus"),
        (2, "stratus"),
        (2, "cirrus"),
        (0, "diagram of the water cycle below"),
    ], "cycle"),
]


def draw_text(draw, xy, text, font, fill, rng):
    x, y = xy
    for ch in text:
        dy = rng.uniform(-2.5, 2.5)
        draw.text((x, y + dy), ch, font=font, fill=fill)
        x += draw.textlength(ch, font=font) + rng.uniform(-0.8, 1.2)


def drawing(draw, kind, box, fill):
    x0, y0, x1, y1 = box
    if kind == "house":
        draw.rectangle((x0, y0 + 90, x1, y1), outline=fill, width=4)
        draw.polygon(((x0 - 20, y0 + 90), ((x0 + x1) // 2, y0), (x1 + 20, y0 + 90)), outline=fill)
        draw.rectangle((x0 + 40, y1 - 90, x0 + 90, y1), outline=fill, width=3)
    elif kind == "cat":
        draw.ellipse((x0, y0 + 60, x1, y1), outline=fill, width=4)
        draw.ellipse((x0 - 50, y0 + 40, x0 + 50, y0 + 130), outline=fill, width=4)
        draw.polygon(((x0 - 40, y0 + 55), (x0 - 30, y0 + 10), (x0 - 5, y0 + 45)), outline=fill)
        draw.polygon(((x0 + 40, y0 + 55), (x0 + 30, y0 + 10), (x0 + 5, y0 + 45)), outline=fill)
    else:
        draw.arc((x0, y0, x1, y1), 200, 520, fill=fill, width=4)
        draw.line((x0 + 30, y0 + 40, x0 + 60, y0 + 20), fill=fill, width=4)
        draw.ellipse((x0 + 90, y0 + 70, x0 + 170, y0 + 120), outline=fill, width=3)


def make_page(index, ink=(35, 35, 60), light=True, seed=0):
    rng = random.Random(seed * 100 + index)
    title, lines, picture = PAGES[index % len(PAGES)]
    img = Image.new("RGB", (W, H), (236, 230, 214))
    draw = ImageDraw.Draw(img)
    title_font = ImageFont.truetype(FONT, 58)
    body_font = ImageFont.truetype(FONT, 42)
    draw_text(draw, (110, 120), title, title_font, ink, rng)
    draw.line((110, 195, 110 + 26 * len(title), 198), fill=ink, width=3)
    y = 260
    for level, text in lines:
        x = 130 + level * 80
        draw.ellipse((x - 26, y + 22, x - 14, y + 34), fill=ink)
        draw_text(draw, (x, y), text, body_font, ink, rng)
        y += 86
    if picture:
        drawing(draw, picture, (420, y + 60, 760, y + 320), ink)
    img = img.filter(ImageFilter.GaussianBlur(0.7))
    arr = np.asarray(img).astype(np.float32)
    if light:
        # Uneven lighting: darker toward the bottom right, plus a soft shadow.
        yy, xx = np.mgrid[0:H, 0:W]
        shade = 1.0 - 0.45 * (xx / W) * (yy / H)
        shade -= 0.18 * np.exp(-(((xx - 250) / 260) ** 2 + ((yy - 1300) / 300) ** 2))
        arr *= shade[..., None]
    arr += np.random.default_rng(seed + index).normal(0, 4, arr.shape)
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))


def main(out):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)

    pdf = pymupdf.open()
    tmp = out / "_tmp.jpg"
    for i in range(4):
        if i == 0:
            scan = Image.open(SCAN)
            page = pdf.new_page(width=595, height=595 * scan.height / scan.width)
            page.insert_image(page.rect, filename=str(SCAN))
        else:
            page = pdf.new_page(width=595, height=842)
            make_page(i, seed=1).save(tmp, quality=85)
            page.insert_image(page.rect, filename=str(tmp))
    pdf.save(out / "notebook-2019.pdf")
    tmp.unlink()

    loose = out / "loose-pages"
    loose.mkdir(exist_ok=True)
    for i in range(5):
        make_page(i + 1, seed=2).save(loose / f"page{i + 1:02d}.jpg", quality=85)

    pencil = out / "pencil-notes"
    pencil.mkdir(exist_ok=True)
    for i in range(3):
        make_page(i + 2, ink=(150, 150, 150), seed=3).save(pencil / f"scan_{i + 1}.png")
    print("wrote", sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()))


if __name__ == "__main__":
    main(sys.argv[1])
