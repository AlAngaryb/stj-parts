"""Draw labels as images at the printer's resolution.

The same image is used for the on-screen preview, the PDF download and the
Brady printer, so what you see is what prints. Bars are drawn on whole
printer dots so the barcode stays sharp and scannable.
"""
from __future__ import annotations

import io
from dataclasses import dataclass
from functools import lru_cache

import barcode
from PIL import Image, ImageDraw, ImageFont


@dataclass
class LabelContent:
    code: str
    name: str = ""
    location: str = ""


@dataclass
class LabelSize:
    width_in: float
    height_in: float
    show_name: bool = True
    show_location: bool = True


class LabelTooSmall(ValueError):
    pass


QUIET_MODULES = 10  # Code 128 needs blank space either side of the bars


# Description: Loads a font at a given size, trying Arial (Windows) then DejaVu (Linux), and
#     falling back to the built-in font. Results are remembered so each size loads once.
# Parameters:
#     1: size - [int] Height in printer dots.
#     2: bold - [bool] True for the bold version.
# Returns: [ImageFont] The font.
@lru_cache(maxsize=32)
def _font(size: int, bold: bool) -> ImageFont.ImageFont:
    names = (["arialbd.ttf", "DejaVuSans-Bold.ttf"] if bold else ["arial.ttf", "DejaVuSans.ttf"])
    for name in names:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


# Description: Finds the biggest font that lets a line of text fit in a box. If even the
#     smallest size is too wide, the text is shortened and ends with "...".
#     For example, a long part name on a 1.5 in label shrinks to fit.
# Parameters:
#     1: draw - [ImageDraw] The drawing surface (used to measure text).
#     2: text - [str] The text to fit.
#     3: max_w - [int] Box width in dots.
#     4: max_h - [int] Box height in dots (the largest font size tried).
#     5: bold - [bool] Use the bold font.
# Returns: [tuple of (str, ImageFont)] The text (possibly shortened) and the font to draw it with.
def _fit_text(draw: ImageDraw.ImageDraw, text: str, max_w: int, max_h: int, bold: bool) -> tuple[str, ImageFont.ImageFont]:
    size = max(8, max_h)
    while size > 8:
        font = _font(size, bold)
        if draw.textbbox((0, 0), text, font=font)[2] <= max_w:
            return text, font
        size -= 1
    font = _font(8, bold)
    while text and draw.textbbox((0, 0), text + "…", font=font)[2] > max_w:
        text = text[:-1]
    return (text + "…") if text else "", font


# Description: Draws a complete label: optional part name on top, the Code 128 barcode, the
#     part number under it, and optional location at the bottom. Bars are drawn on whole
#     printer dots so they print sharp. Small labels automatically drop the name and location
#     so the barcode stays big enough to scan.
#     For example, services.label_image() calls this for the preview, the PDF and the printer.
# Parameters:
#     1: content - [LabelContent] The code, name and location to print.
#     2: size - [LabelSize] Width and height in inches, and whether name/location are wanted.
#     3: dpi - [int] Printer dots per inch (the BMP71 is 300).
# Returns: [PIL.Image.Image] A black-and-white image exactly the label's size in dots.
# Raises: LabelTooSmall if the barcode can't fit and still scan reliably.
def render(content: LabelContent, size: LabelSize, dpi: int = 300) -> Image.Image:
    W, H = round(size.width_in * dpi), round(size.height_in * dpi)
    img = Image.new("1", (W, H), 1)
    draw = ImageDraw.Draw(img)
    margin = round(0.05 * dpi)
    inner_w, inner_h = W - 2 * margin, H - 2 * margin

    # Small labels drop the extras so the barcode stays big enough to scan.
    show_name = size.show_name and bool(content.name) and size.height_in >= 0.7
    show_loc = size.show_location and bool(content.location) and size.height_in >= 0.7

    big = size.height_in >= 1.5
    line_h = round(dpi * (0.15 if big else 0.10 if size.height_in >= 0.7 else 0.085))
    small_h = round(line_h * 0.85)
    gap = max(2, round(dpi * 0.015))

    modules = barcode.get("code128", content.code).build()[0]
    module_px = inner_w // (len(modules) + 2 * QUIET_MODULES)
    if module_px < 2:
        raise LabelTooSmall(
            f"{content.code} is too long to scan reliably on a {size.width_in:g} in wide label. Use a wider label or a shorter number."
        )
    module_px = min(module_px, max(2, round(dpi * 0.02)))  # very wide labels: cap bar width

    fixed = line_h + gap  # the readable code under the bars always prints
    if show_name:
        fixed += line_h + gap
    if show_loc:
        fixed += small_h + gap
    bar_h = inner_h - fixed
    if bar_h < dpi * 0.18:
        raise LabelTooSmall("Not enough room for the barcode. Turn off the name or location, or use a taller label.")
    bar_h = min(bar_h, round(dpi * 0.9))

    block_h = fixed + bar_h
    y = margin + (inner_h - block_h) // 2

    # Description: Draws one line of text centered across the label at the current height,
    #     then moves down for the next line. Only used inside render().
    # Parameters:
    #     1: text - [str] The text to draw.
    #     2: h - [int] Line height in dots.
    #     3: bold - [bool] Use the bold font.
    # Returns: Nothing.
    def centered_text(text, h, bold):
        nonlocal y
        t, font = _fit_text(draw, text, inner_w, h, bold)
        box = draw.textbbox((0, 0), t, font=font)
        draw.text((margin + (inner_w - (box[2] - box[0])) // 2 - box[0], y - box[1] + (h - (box[3] - box[1])) // 2), t, font=font, fill=0)
        y += h + gap

    if show_name:
        centered_text(content.name, line_h, True)

    bars_w = len(modules) * module_px
    x = margin + (inner_w - bars_w) // 2
    for i, bit in enumerate(modules):
        if bit == "1":
            draw.rectangle([x + i * module_px, y, x + (i + 1) * module_px - 1, y + bar_h - 1], fill=0)
    y += bar_h + gap

    centered_text(content.code, line_h, True)
    if show_loc:
        centered_text(content.location, small_h, False)
    return img


# Description: Converts a label image to PNG bytes for the on-screen preview.
# Parameters:
#     1: img - [PIL.Image.Image] The label image from render().
# Returns: [bytes] The PNG file contents.
def to_png(img: Image.Image) -> bytes:
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


# Description: Puts label images into a PDF, one label per page at true size, so labels can
#     be printed from another PC or saved.
#     For example, the print screen's "Download PDF instead" button.
# Parameters:
#     1: images - [list of PIL.Image.Image] One image per label (repeat an image for copies).
#     2: dpi - [int] The resolution the images were drawn at, so the page size comes out right.
# Returns: [bytes] The PDF file contents.
def to_pdf(images: list[Image.Image], dpi: int = 300) -> bytes:
    out = io.BytesIO()
    first, rest = images[0].convert("L"), [i.convert("L") for i in images[1:]]
    first.save(out, "PDF", resolution=dpi, save_all=True, append_images=rest)
    return out.getvalue()


# ======================================================================================
# LABEL SHEETS
# Letter-size pages of labels for an ordinary office printer: Avery sticker sheets, or
# plain paper with cut lines. Used while the shop has no barcode label printer.
# ======================================================================================

# Sheet layouts: label size, how many across and down, and where the first label starts.
# Measurements are in inches, from Avery's templates. "pitch" is the distance from one
# label's left (or top) edge to the next one's.
SHEETS = {
    "avery5160": {"name": "Avery 5160 / 8160 (30 per sheet)", "w": 2.625, "h": 1.0, "cols": 3, "rows": 10,
                  "left": 0.1875, "top": 0.5, "pitch_x": 2.75, "pitch_y": 1.0, "cut_lines": False},
    "avery5163": {"name": "Avery 5163 / 8163 (10 per sheet, 4 x 2 in)", "w": 4.0, "h": 2.0, "cols": 2, "rows": 5,
                  "left": 0.15625, "top": 0.5, "pitch_x": 4.1875, "pitch_y": 2.0, "cut_lines": False},
    "plain30": {"name": "Plain paper with cut lines (30 per sheet)", "w": 2.625, "h": 1.0, "cols": 3, "rows": 10,
                "left": 0.1875, "top": 0.5, "pitch_x": 2.75, "pitch_y": 1.0, "cut_lines": True},
}
PAGE_W, PAGE_H = 8.5, 11.0


# Description: Lays labels out on letter-size pages and returns them as a PDF to print at
#     "Actual size" on any printer. Each label is drawn slightly inside its sticker so a
#     printer that feeds a little off doesn't cut off the barcode. Can start part way down a
#     sheet, so a partly used sticker sheet can go through again.
#     For example, services.label_sheet() calls sheet_pdf(contents, "avery5160") for 30 parts.
# Parameters:
#     1: contents - [list of LabelContent] One entry per label, in order (repeat for copies).
#     2: layout - [str] A key of SHEETS, e.g. "avery5160".
#     3: show_name - [bool] Print part names (when the label is tall enough).
#     4: show_location - [bool] Print locations (when the label is tall enough).
#     5: start_at - [int] How many positions to skip on the first page (0 = top left).
#     6: dpi - [int] Resolution to draw at.
# Returns: [bytes] The PDF file contents.
# Raises: ValueError for an unknown layout or no labels.
def sheet_pdf(contents: list[LabelContent], layout: str, show_name: bool = True, show_location: bool = True,
              start_at: int = 0, dpi: int = 300) -> bytes:
    if layout not in SHEETS:
        raise ValueError(f"Unknown sheet layout {layout!r}.")
    if not contents:
        raise ValueError("Choose at least one label to print.")
    s = SHEETS[layout]
    per_page = s["cols"] * s["rows"]
    inset_x, inset_y = 0.06, 0.04
    size = LabelSize(s["w"] - 2 * inset_x, s["h"] - 2 * inset_y, show_name, show_location)
    slots = [None] * (start_at % per_page) + list(contents)
    pages = []
    for first in range(0, len(slots), per_page):
        page = Image.new("1", (round(PAGE_W * dpi), round(PAGE_H * dpi)), 1)
        draw = ImageDraw.Draw(page)
        for n, content in enumerate(slots[first:first + per_page]):
            col, row = n % s["cols"], n // s["cols"]
            x = s["left"] + col * s["pitch_x"]
            y = s["top"] + row * s["pitch_y"]
            if s["cut_lines"]:
                box = [round(x * dpi), round(y * dpi), round((x + s["w"]) * dpi) - 1, round((y + s["h"]) * dpi) - 1]
                for i in range(box[0], box[2], 12):  # dashed outline to cut along
                    draw.line([(i, box[1]), (min(i + 6, box[2]), box[1])], fill=0)
                    draw.line([(i, box[3]), (min(i + 6, box[2]), box[3])], fill=0)
                for i in range(box[1], box[3], 12):
                    draw.line([(box[0], i), (box[0], min(i + 6, box[3]))], fill=0)
                    draw.line([(box[2], i), (box[2], min(i + 6, box[3]))], fill=0)
            if content is not None:
                page.paste(render(content, size, dpi), (round((x + inset_x) * dpi), round((y + inset_y) * dpi)))
        pages.append(page)
    return to_pdf(pages, dpi)
