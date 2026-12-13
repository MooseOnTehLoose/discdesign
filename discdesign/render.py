"""PDF rendering of jewel-case inserts, Avery 8692 disc labels and art for
printing straight onto printable discs (Canon disc tray).

All piece geometry is in millimetres; reportlab works in points (1/72 in).
Each piece is drawn in its own coordinate system whose origin is the bottom-left
corner of the trim box. Background art extends into the bleed.
"""
from __future__ import annotations

import io
import math
from dataclasses import dataclass
from functools import lru_cache
from typing import Callable

from PIL import Image, ImageOps
from reportlab.lib.colors import Color, HexColor
from reportlab.lib.units import inch, mm
from reportlab.lib.utils import ImageReader, simpleSplit
from reportlab.pdfbase.pdfmetrics import stringWidth as _rl_stringWidth
from reportlab.pdfgen.canvas import FILL_EVEN_ODD
from reportlab.pdfgen.canvas import Canvas as _RLCanvas

from . import fonts
from .model import Disc, Project, fmt_time

# ------------------------------------------------------------------ geometry (mm)

PAPER = {"letter": (215.9, 279.4), "a4": (210.0, 297.0)}

FRONT_W = FRONT_H = 120.0          # standard & slim front insert panel
TRAY_W, TRAY_H = 151.0, 118.0      # standard tray card (back insert) incl. spines
TRAY_SPINE = 6.5                   # each spine flap
SLIM_W, SLIM_H = 240.0, 120.0      # slim case: back panel + front panel, folded

# Avery 8692 (and the same-layout 5931/8931/8962): US Letter, 2 discs per sheet
AVERY_DIAMETER = 4.65 * 25.4       # 118.1 mm printed face
AVERY_HOLE = 41.0                  # centre hole cut, ~1.61 in
AVERY_CENTERS = [(4.25 * 25.4, 2.84 * 25.4), (4.25 * 25.4, 8.16 * 25.4)]  # (x, y from top)
AVERY_BLEED = 1.5                  # print-to-the-edge overprint, mm

# Printing straight onto a printable disc in a Canon disc tray (TS700 series
# "multi-purpose tray", other PIXMAs' disc trays): the printer takes a
# 120 x 120 mm page (IPP media-source/media-type "disc", 0.1 mm margins) and
# centres it on the disc. Nothing is printed past the printable ring: ink
# outside the disc lands on the tray.
DISC_PAGE = 120.0
DISC_OUTER_RANGE = (80.0, 120.0)   # printable diameter limits accepted, mm
DISC_INNER_RANGE = (15.0, 50.0)    # hub (non-printable centre) diameter limits, mm
DISC_SPINDLE = 15.0                # the disc's real centre hole

# How a Canon TS702a prints on inkjet-printable discs (High quality), per
# channel, measured from a 600 dpi scan against the design with the disc's
# own white as 255: printed = floor + (255 - floor) * (value / 255) ** gamma.
# The floor is the darkest the disc coating shows, whatever ink goes down.
DISC_RESPONSE = ((69.0, 1.15), (69.0, 1.20), (68.5, 1.34))   # R, G, B: (floor, gamma)
DISC_TONE_KNEE = 130.0             # design values above this are aimed at exactly
DISC_RASTER_DPI = 600

PIECES = {
    "standard_front": "Standard case - front insert",
    "standard_tray": "Standard case - tray card (back)",
    "slim": "Slim case - folded insert",
    "disc_labels": "Avery 8692 disc labels",
}


# ------------------------------------------------------------------ helpers

def stringWidth(text, font, size):
    return sum(_rl_stringWidth(seg, f, size) for seg, f in fonts.runs(text, font))


class Canvas(_RLCanvas):
    """Canvas that draws each run of a string in a font that has its glyphs
    (e.g. Japanese track titles fall back to a CJK font)."""

    def _runs_draw(self, x, y, text, anchor, **kw):
        font, size = self._fontname, self._fontsize
        parts = fonts.runs(text, font)
        if len(parts) == 1 and parts[0][1] == font:
            draw = {"l": super().drawString, "r": super().drawRightString,
                    "c": super().drawCentredString}[anchor]
            return draw(x, y, text, **kw)
        total = sum(_rl_stringWidth(seg, f, size) for seg, f in parts)
        x0 = x - (total if anchor == "r" else total / 2 if anchor == "c" else 0)
        for seg, f in parts:
            self.setFont(f, size)
            super().drawString(x0, y, seg)
            x0 += _rl_stringWidth(seg, f, size)
        self.setFont(font, size)

    def drawString(self, x, y, text, *a, **kw):
        return self._runs_draw(x, y, text, "l")

    def drawRightString(self, x, y, text, *a, **kw):
        return self._runs_draw(x, y, text, "r")

    def drawCentredString(self, x, y, text, *a, **kw):
        return self._runs_draw(x, y, text, "c")


def _col(hexstr: str, alpha: float = 1.0) -> Color:
    try:
        c = HexColor(hexstr)
    except Exception:
        c = HexColor("#000000")
    return Color(c.red, c.green, c.blue, alpha)


@lru_cache(maxsize=32)
def _load_image(path: str) -> Image.Image | None:
    if not path:
        return None
    try:
        im = Image.open(path)
        im = ImageOps.exif_transpose(im)
        if im.mode in ("RGBA", "LA", "P"):
            im = im.convert("RGBA")
            bg = Image.new("RGB", im.size, (255, 255, 255))
            bg.paste(im, mask=im.split()[-1])
            im = bg
        else:
            im = im.convert("RGB")
        return im
    except Exception:
        return None


@lru_cache(maxsize=64)
def _cover_crop(path: str, w_mm: float, h_mm: float, dpi: int = 300, fade=None):
    """Centre-crop the image to the box aspect and cap resolution; returns ImageReader.
    fade = (rgb, max_alpha, height_fraction) blends a smooth gradient into the bottom."""
    im = _load_image(path)
    if im is None:
        return None
    target = w_mm / h_mm
    iw, ih = im.size
    if iw / ih > target:
        nw = int(ih * target)
        im = im.crop(((iw - nw) // 2, 0, (iw - nw) // 2 + nw, ih))
    else:
        nh = int(iw / target)
        im = im.crop((0, (ih - nh) // 2, iw, (ih - nh) // 2 + nh))
    max_px = int(w_mm / 25.4 * dpi)
    if im.width > max_px:
        im = im.resize((max_px, max(1, int(max_px / target))), Image.LANCZOS)
    if fade:
        rgb, amax, frac, floor_px = fade
        band = max(1, int(im.height * frac))
        start = im.height - band
        mask = Image.new("L", (1, im.height), 0)
        for yy in range(start, im.height):
            t = min(1.0, (yy - start) / max(1, band - floor_px))
            mask.putpixel((0, yy), int(255 * amax * (t ** 1.3)))
        im = Image.composite(Image.new("RGB", im.size, rgb), im, mask.resize(im.size))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=92)
    buf.seek(0)
    return ImageReader(buf)


def draw_image_cover(c: Canvas, path: str, x, y, w, h, fade=None) -> bool:
    """Fill the box (points) with the image, cropping to fit. Returns False if no image."""
    img = _cover_crop(path, round(w / mm, 1), round(h / mm, 1), fade=fade)
    if img is None:
        return False
    c.drawImage(img, x, y, w, h)
    return True


def fit_size(text, font, max_size, width, min_size=4.0) -> float:
    if not text:
        return max_size
    w = stringWidth(text, font, max_size)
    if w <= width:
        return max_size
    return max(min_size, max_size * width / w)


def ellipsize(text, font, size, width) -> str:
    if stringWidth(text, font, size) <= width:
        return text
    while text and stringWidth(text + "…", font, size) > width:
        text = text[:-1]
    return text.rstrip() + "…"


class Ctx:
    """Fonts and colours for the current project."""

    def __init__(self, proj: Project):
        self.p = proj
        s = proj.style
        self.reg, self.bold, self.ital, self.boldital = fonts.family(s.font)
        self.bg, self.fg, self.accent = _col(s.background), _col(s.text), _col(s.accent)
        self.muted = Color(self.fg.red, self.fg.green, self.fg.blue, 0.72)
        self.bleed = proj.output.bleed_mm * mm

    def veil(self, alpha=None):
        a = self.p.style.image_dim if alpha is None else alpha
        return Color(self.bg.red, self.bg.green, self.bg.blue, max(0.0, min(1.0, a)))


# ------------------------------------------------------------------ track list

@dataclass
class _Item:
    kind: str           # header | track | credit
    text: str = ""
    num: str = ""
    dur: str = ""
    artist: str = ""


def _tracklist_items(ctx: Ctx, discs: list[Disc], with_credits: bool,
                     headers: bool = True) -> list[_Item]:
    items = []
    multi = len(ctx.p.discs) > 1 and headers
    for d in discs:
        if multi:
            head = f"Disc {d.number}" + (f" · {d.title}" if d.title else "")
            if ctx.p.style.show_durations and d.total_seconds:
                head += f"  ({fmt_time(d.total_seconds)})"
            items.append(_Item("header", head))
        for t in d.tracks:
            items.append(_Item("track", t.title or "Untitled", f"{t.number}.",
                               fmt_time(t.duration) if (t.duration and ctx.p.style.show_durations) else "",
                               t.artist))
            if with_credits and t.credits and ctx.p.style.show_track_credits:
                items.append(_Item("credit", t.credits))
    return items


def _item_h(it: _Item, s: float) -> float:
    return {"header": s * 1.75, "track": s * 1.32, "credit": s * 1.12}[it.kind]


def _split_columns(items, s, ncols):
    if ncols == 1:
        return [items]
    total = sum(_item_h(i, s) for i in items)
    cols, cur, acc = [], [], 0.0
    target = total / ncols
    for i, it in enumerate(items):
        nxt = items[i + 1] if i + 1 < len(items) else None
        cur.append(it)
        acc += _item_h(it, s)
        # break after a track/credit group, never right after a header
        if (len(cols) < ncols - 1 and acc >= target - s * 0.6 and it.kind != "header"
                and (nxt is None or nxt.kind != "credit")):
            cols.append(cur)
            cur, acc = [], 0.0
    cols.append(cur)
    return [c for c in cols if c] or [[]]


def draw_tracklist(c: Canvas, ctx: Ctx, discs, x, y_top, w, h, max_size=10.5,
                   min_size=4.5, with_credits=True, align_center=False, headers=True):
    """Draw the track list inside the box (points), shrinking / splitting to fit."""
    items = _tracklist_items(ctx, discs, with_credits, headers)
    if not items:
        return
    gutter = 5 * mm

    def fits(s, ncols):
        cols = _split_columns(items, s, ncols)
        return max(sum(_item_h(i, s) for i in col) for col in cols) <= h

    sizes = [max_size - 0.25 * k for k in range(int((max_size - min_size) / 0.25) + 1)]
    one = next((s for s in sizes if fits(s, 1)), None)
    two = next((s for s in sizes if s <= 9.5 and fits(s, 2)), None) if w > 60 * mm else None
    if one is not None and (two is None or one >= 7 or one + 1.5 > two):
        plan = (one, 1)
    elif two is not None:
        plan = (two, 2)
    else:
        plan = (min_size, 2 if w > 60 * mm else 1)
    s, ncols = plan
    cols = _split_columns(items, s, ncols)
    col_w = (w - gutter * (ncols - 1)) / ncols
    num_w = max(stringWidth(i.num, ctx.reg, s) for i in items if i.kind == "track") if any(
        i.kind == "track" for i in items) else 0
    dur_w = max([stringWidth(i.dur, ctx.reg, s) for i in items if i.dur] or [0])

    if align_center and ncols == 1:  # centre a short list vertically
        used = sum(_item_h(i, s) for i in cols[0])
        y_top -= max(0, (h - used) / 2)

    for ci, col in enumerate(cols):
        cx = x + ci * (col_w + gutter)
        y = y_top
        for it in col:
            ih = _item_h(it, s)
            if y - ih < y_top - h - 0.5:
                break
            if it.kind == "header":
                y -= ih
                c.setFillColor(ctx.accent)
                c.setFont(ctx.bold, s * 1.02)
                c.drawString(cx, y + s * 0.35, ellipsize(it.text, ctx.bold, s * 1.02, col_w))
            elif it.kind == "track":
                y -= ih
                base = y + s * 0.3
                c.setFillColor(ctx.accent)
                c.setFont(ctx.reg, s)
                c.drawRightString(cx + num_w, base, it.num)
                c.setFillColor(ctx.fg)
                tx = cx + num_w + s * 0.55
                avail = col_w - (tx - cx) - (dur_w + s * 0.8 if dur_w else 0)
                title = ellipsize(it.text, ctx.reg, s, avail)
                c.drawString(tx, base, title)
                if it.artist:
                    used = stringWidth(title + "  ", ctx.reg, s)
                    if avail - used > s * 3:
                        c.setFillColor(ctx.muted)
                        c.setFont(ctx.ital, s * 0.88)
                        c.drawString(tx + used, base, ellipsize(it.artist, ctx.ital, s * 0.88, avail - used))
                if it.dur:
                    c.setFillColor(ctx.muted)
                    c.setFont(ctx.reg, s)
                    c.drawRightString(cx + col_w, base, it.dur)
            else:
                y -= ih
                c.setFillColor(ctx.muted)
                fs = s * 0.76
                c.setFont(ctx.ital, fs)
                c.drawString(cx + num_w + s * 0.55, y + s * 0.3,
                             ellipsize(it.text, ctx.ital, fs, col_w - num_w - s * 0.55))


def draw_paragraphs(c: Canvas, ctx: Ctx, lines: list[str], x, y_top, w, h,
                    max_size=9.0, min_size=5.0, font=None, color=None, leading=1.3,
                    center=False) -> float:
    """Wrap and draw text lines, shrinking to fit. Returns height used (points)."""
    font = font or ctx.reg
    lines = [ln for ln in lines if ln is not None]
    if not lines:
        return 0
    s = max_size
    while True:
        wrapped = []
        for ln in lines:
            wrapped += simpleSplit(ln, font, s, w) if ln.strip() else [""]
        need = len(wrapped) * s * leading
        if need <= h or s <= min_size:
            break
        s -= 0.25
    c.setFillColor(color or ctx.fg)
    c.setFont(font, s)
    y = y_top
    for ln in wrapped:
        y -= s * leading
        if y < y_top - h:
            break
        if center:
            c.drawCentredString(x + w / 2, y + s * 0.3, ln)
        else:
            c.drawString(x, y + s * 0.3, ln)
    return y_top - y


def _bleed_box(ctx: Ctx, x, y, w, h, edges):
    """Grow a box into the bleed on the given (left, bottom, right, top) edges."""
    b = ctx.bleed
    l, bo, r, t = (b if e else 0 for e in edges)
    return x - l, y - bo, w + l + r, h + bo + t


def _art_background(c: Canvas, ctx: Ctx, image, x, y, w, h, edges, dim):
    if not image:
        return
    bx, by, bw, bh = _bleed_box(ctx, x, y, w, h, edges)
    if draw_image_cover(c, image, bx, by, bw, bh):
        c.setFillColor(ctx.veil(dim))
        c.rect(bx, by, bw, bh, stroke=0, fill=1)


def _fill_bg(c: Canvas, ctx: Ctx, w, h, image=""):
    b = ctx.bleed
    c.setFillColor(ctx.bg)
    c.rect(-b, -b, w + 2 * b, h + 2 * b, stroke=0, fill=1)
    if image:
        return draw_image_cover(c, image, -b, -b, w + 2 * b, h + 2 * b)
    return False


def _footer_line(p: Project) -> str:
    bits = []
    if p.year or p.label:
        bits.append("℗ " + " ".join(x for x in (p.year, p.label) if x))
    if p.catalog:
        bits.append(p.catalog)
    total = sum(d.total_seconds for d in p.discs)
    if total and p.style.show_durations:
        bits.append(f"Total time {fmt_time(total)}")
    return "   ·   ".join(bits)


# ------------------------------------------------------------------ panels
# Each panel function draws in a box (x, y, w, h) in points within the piece.

def panel_front(c: Canvas, ctx: Ctx, x, y, w, h, bleed_edges=(True, True, True, True)):
    """Front cover. bleed_edges = (left, bottom, right, top) extend art into bleed."""
    p = ctx.p
    b = ctx.bleed
    bx = x - (b if bleed_edges[0] else 0)
    by = y - (b if bleed_edges[1] else 0)
    bw = w + (b if bleed_edges[0] else 0) + (b if bleed_edges[2] else 0)
    bh = h + (b if bleed_edges[1] else 0) + (b if bleed_edges[3] else 0)
    c.setFillColor(ctx.bg)
    c.rect(bx, by, bw, bh, stroke=0, fill=1)
    fade = None
    if p.style.title_on_front:
        bgc = ctx.bg
        rgb = (int(bgc.red * 255), int(bgc.green * 255), int(bgc.blue * 255))
        fade = (rgb, min(0.88, p.style.image_dim + 0.4), (34 * mm + (y - by)) / bh, 0)
    has_img = bool(p.images.front) and draw_image_cover(c, p.images.front, bx, by, bw, bh, fade=fade)
    m = 8 * mm
    if not has_img:
        # typographic cover
        c.setFillColor(ctx.accent)
        c.rect(x + m, y + h - m - 1.2 * mm, 18 * mm, 1.2 * mm, stroke=0, fill=1)
        tw = w - 2 * m
        artist = (p.artist or "").upper()
        s = fit_size(artist, ctx.bold, 15, tw)
        c.setFillColor(ctx.fg)
        c.setFont(ctx.bold, s)
        c.drawString(x + m, y + h - m - 9 * mm, artist)
        title_lines = simpleSplit(p.title or "Untitled", ctx.bold, 30, tw)
        ts = 30
        while len(title_lines) > 3 and ts > 14:
            ts -= 1
            title_lines = simpleSplit(p.title or "Untitled", ctx.bold, ts, tw)
        c.setFillColor(ctx.accent)
        c.setFont(ctx.bold, ts)
        ty = y + m + (len(title_lines) - 1) * ts * 1.08 + 4 * mm
        for ln in title_lines:
            c.drawString(x + m, ty, ln)
            ty -= ts * 1.08
        if p.year:
            c.setFillColor(ctx.muted)
            c.setFont(ctx.reg, 8)
            c.drawRightString(x + w - m, y + h - m - 9 * mm, p.year)
        return
    if p.style.title_on_front:
        tw = w - 2 * m
        ts = fit_size(p.title, ctx.bold, 20, tw, 9)
        c.setFillColor(ctx.fg)
        c.setFont(ctx.bold, ts)
        c.drawString(x + m, y + m + 6 * mm, p.title)
        c.setFillColor(ctx.accent)
        as_ = fit_size(p.artist, ctx.reg, 11, tw, 7)
        c.setFont(ctx.reg, as_)
        c.drawString(x + m, y + m, p.artist)


def panel_back_info(c: Canvas, ctx: Ctx, x, y, w, h, image="", tracklist=True,
                    credits=False, header=True, edges=(True, True, True, True)):
    """A back-of-case style panel: header, track list, footer."""
    p = ctx.p
    m = 7 * mm
    _art_background(c, ctx, image, x, y, w, h, edges, max(p.style.image_dim, 0.55))
    top = y + h - m
    if header:
        s = fit_size(p.artist, ctx.bold, 12, w - 2 * m)
        c.setFillColor(ctx.accent)
        c.setFont(ctx.bold, s)
        c.drawString(x + m, top - s, p.artist)
        top -= s * 1.25
        ts = fit_size(p.title, ctx.reg, 10, w - 2 * m)
        c.setFillColor(ctx.fg)
        c.setFont(ctx.reg, ts)
        c.drawString(x + m, top - ts, p.title)
        top -= ts * 1.3 + 2.5 * mm
        c.setStrokeColor(ctx.accent)
        c.setLineWidth(0.6)
        c.line(x + m, top, x + w - m, top)
        top -= 3 * mm
    footer = _footer_line(p)
    bottom = y + m
    if footer:
        fs = fit_size(footer, ctx.reg, 6.5, w - 2 * m, 4)
        c.setFillColor(ctx.muted)
        c.setFont(ctx.reg, fs)
        c.drawString(x + m, bottom, footer)
        bottom += fs * 2
    if credits and p.credits:
        ch = min((top - bottom) * 0.3, 22 * mm)
        draw_paragraphs(c, ctx, p.credits, x + m, bottom + ch, w - 2 * m, ch,
                        max_size=6.5, min_size=4.5, color=ctx.muted, leading=1.25)
        bottom += ch + 2 * mm
    if tracklist:
        draw_tracklist(c, ctx, p.discs, x + m, top, w - 2 * m, top - bottom,
                       with_credits=not credits)


def panel_credits(c: Canvas, ctx: Ctx, x, y, w, h, image="", edges=(False, True, True, True)):
    """Booklet panel with album credits and liner notes."""
    p = ctx.p
    m = 9 * mm
    _art_background(c, ctx, image, x, y, w, h, edges, max(p.style.image_dim, 0.6))
    top = y + h - m
    c.setFillColor(ctx.accent)
    c.setFont(ctx.bold, 9)
    lines_avail = h - 2 * m
    if p.credits:
        c.drawString(x + m, top - 9, "CREDITS")
        top -= 9 * 1.8
        share = 0.55 if p.notes else 1.0
        used = draw_paragraphs(c, ctx, p.credits, x + m, top, w - 2 * m,
                               lines_avail * share - 16, max_size=8, min_size=4.5, leading=1.35)
        top -= used + 5 * mm
    if p.notes:
        c.setFillColor(ctx.accent)
        c.setFont(ctx.bold, 9)
        c.drawString(x + m, top - 9, "NOTES")
        top -= 9 * 1.8
        draw_paragraphs(c, ctx, p.notes.splitlines(), x + m, top, w - 2 * m, top - (y + m),
                        max_size=8, min_size=4.5, leading=1.35)
    if not p.credits and not p.notes:
        c.setFillColor(ctx.muted)
        c.setFont(ctx.ital, 9)
        c.drawCentredString(x + w / 2, y + h / 2, p.title or "")


def panel_booklet_back(c: Canvas, ctx: Ctx, x, y, w, h):
    """Outside back of the booklet (left half of the outside spread)."""
    p = ctx.p
    _art_background(c, ctx, p.images.inside or p.images.back, x, y, w, h,
                    (True, True, False, True), max(p.style.image_dim, 0.4))
    m = 9 * mm
    c.setFillColor(ctx.fg)
    s = fit_size(p.artist, ctx.bold, 11, w - 2 * m)
    c.setFont(ctx.bold, s)
    c.drawCentredString(x + w / 2, y + h / 2 + 2 * mm, p.artist)
    c.setFillColor(ctx.accent)
    s = fit_size(p.title, ctx.reg, 9, w - 2 * m)
    c.setFont(ctx.reg, s)
    c.drawCentredString(x + w / 2, y + h / 2 - 3 * mm, p.title)
    footer = _footer_line(p)
    if footer:
        c.setFillColor(ctx.muted)
        fs = fit_size(footer, ctx.reg, 6, w - 2 * m, 4)
        c.setFont(ctx.reg, fs)
        c.drawCentredString(x + w / 2, y + m, footer)


def _spine(c: Canvas, ctx: Ctx, x, y, w, h, angle):
    """Spine strip (trim box x, y, w, h); angle 90 reads bottom-to-top, -90 top-to-bottom.
    The background extends into the bleed on the outer side."""
    p = ctx.p
    b = ctx.bleed
    c.setFillColor(ctx.bg)
    c.rect(x - (b if angle > 0 else 0), y - b, w + b, h + 2 * b, stroke=0, fill=1)
    c.saveState()
    c.translate(x + w / 2, y + h / 2)
    c.rotate(angle)
    length = h - 8 * mm
    parts = [p.artist.upper() if p.artist else "", p.title]
    if p.multi_disc:
        parts.append(f"{len(p.discs)} CDs")
    text = "  ·  ".join(x for x in parts if x)
    cat_w = stringWidth(p.catalog, ctx.reg, 5.5) + 3 * mm if p.catalog else 0
    s = fit_size(text, ctx.bold, min(8.5, w * 0.55), length - 2 * cat_w, 4)
    c.setFillColor(ctx.fg)
    c.setFont(ctx.bold, s)
    c.drawCentredString(0, -s * 0.35, text)
    if p.catalog:
        c.setFillColor(ctx.accent)
        c.setFont(ctx.reg, 5.5)
        c.drawRightString(h / 2 - 3 * mm, -2, p.catalog)
    c.restoreState()


# ------------------------------------------------------------------ pieces
# A piece = (width_mm, height_mm, draw(c, ctx), fold_positions_mm, double-sided pages)

@dataclass
class Piece:
    key: str
    title: str
    w: float
    h: float
    draw: Callable
    folds: tuple = ()             # x positions (mm) of vertical fold lines
    note: str = ""
    side2: bool = False           # back side of a two-sided piece


def piece_front_single(ctx):
    def draw(c):
        panel_front(c, ctx, 0, 0, FRONT_W * mm, FRONT_H * mm)
    return Piece("standard_front", f"Front card: {_album_name(ctx.p)}", FRONT_W, FRONT_H, draw)


def piece_single_back(ctx):
    """Back of the single front card: seen through the lid when the case is open."""
    def draw(c):
        p = ctx.p
        _fill_bg(c, ctx, FRONT_W * mm, FRONT_H * mm)
        panel_back_info(c, ctx, 0, 0, FRONT_W * mm, FRONT_H * mm, image=p.images.inside,
                        tracklist=True, credits=bool(p.credits))
    return Piece("standard_front", f"Card back: {_album_name(ctx.p)}", FRONT_W, FRONT_H, draw, side2=True)


def _album_name(p: Project) -> str:
    return " - ".join(x for x in (p.artist, p.title) if x) or "Untitled"


def piece_booklet_outside(ctx):
    def draw(c):
        _fill_bg(c, ctx, 2 * FRONT_W * mm, FRONT_H * mm)
        panel_booklet_back(c, ctx, 0, 0, FRONT_W * mm, FRONT_H * mm)
        panel_front(c, ctx, FRONT_W * mm, 0, FRONT_W * mm, FRONT_H * mm,
                    bleed_edges=(False, True, True, True))
    return Piece("standard_front", "Standard case booklet - OUTSIDE (240 × 120 mm, fold in half)",
                 2 * FRONT_W, FRONT_H, draw, folds=(FRONT_W,),
                 note="Print the INSIDE page on the back: auto duplex = flip on short edge; manual duplex = see Duplex test.")


def piece_booklet_inside(ctx):
    def draw(c):
        p = ctx.p
        _fill_bg(c, ctx, 2 * FRONT_W * mm, FRONT_H * mm)
        panel_back_info(c, ctx, 0, 0, FRONT_W * mm, FRONT_H * mm, tracklist=True,
                        edges=(True, True, False, True))
        panel_credits(c, ctx, FRONT_W * mm, 0, FRONT_W * mm, FRONT_H * mm,
                      image=p.images.inside)
    return Piece("standard_front", "Standard case booklet - INSIDE (print on the back of the OUTSIDE page)",
                 2 * FRONT_W, FRONT_H, draw, folds=(FRONT_W,), side2=True)


def piece_tray(ctx):
    def draw(c):
        p = ctx.p
        W, H, S = TRAY_W * mm, TRAY_H * mm, TRAY_SPINE * mm
        _fill_bg(c, ctx, W, H)
        panel_back_info(c, ctx, S, 0, W - 2 * S, H, image=p.images.back,
                        credits=not p.style.show_track_credits and bool(p.credits),
                        edges=(False, True, False, True))
        _spine(c, ctx, 0, 0, S, H, 90)
        _spine(c, ctx, W - S, 0, S, H, -90)
        # no lines at the folds: the score marks them, and crop marks show them otherwise
    return Piece("standard_tray",
                 f"Tray card (151 × 118 mm, fold the 6.5 mm spines): {_album_name(ctx.p)}",
                 TRAY_W, TRAY_H, draw, folds=(TRAY_SPINE, TRAY_W - TRAY_SPINE))


def piece_slim(ctx):
    def draw(c):
        p = ctx.p
        _fill_bg(c, ctx, SLIM_W * mm, SLIM_H * mm)
        panel_back_info(c, ctx, 0, 0, FRONT_W * mm, FRONT_H * mm, image=p.images.back,
                        credits=bool(p.credits), edges=(True, True, False, True))
        panel_front(c, ctx, FRONT_W * mm, 0, FRONT_W * mm, FRONT_H * mm,
                    bleed_edges=(False, True, True, True))
    return Piece("slim", f"Slim case insert (240 × 120 mm), back | front, fold in half: {_album_name(ctx.p)}",
                 SLIM_W, SLIM_H, draw, folds=(FRONT_W,),
                 note="Fold so the front faces out; the back panel shows through the clear tray.")


def insert_pieces(ctx: Ctx, keys: list[str]) -> list[Piece]:
    """Booklet, tray card and slim insert. (Single front cards are laid out
    separately by layout_cards, two albums to a sheet.)"""
    out = []
    p = ctx.p
    if "standard_front" in keys and p.output.standard_front != "single":
        out += [piece_booklet_outside(ctx), piece_booklet_inside(ctx)]
    if "standard_tray" in keys:
        out.append(piece_tray(ctx))
    if "slim" in keys:
        out.append(piece_slim(ctx))
    return out


# ------------------------------------------------------------------ page layout

def _crop_marks(c: Canvas, x, y, w, h, bleed, folds=(), top=True, bottom=True):
    """Trim marks outside the bleed. top/bottom=False leaves out the vertical
    marks on that edge (used where two cards are stacked close together)."""
    L = 5 * mm
    off = bleed + 1.5 * mm
    c.setStrokeColor(Color(0, 0, 0))
    c.setLineWidth(0.25)
    for cx in (x, x + w):
        if bottom:
            c.line(cx, y - off, cx, y - off - L)
        if top:
            c.line(cx, y + h + off, cx, y + h + off + L)
    for cy in (y, y + h):
        c.line(x - off, cy, x - off - L, cy)
        c.line(x + w + off, cy, x + w + off + L, cy)
    c.setDash(1.5, 1.5)
    for f in folds:
        fx = x + f * mm
        if bottom:
            c.line(fx, y - off, fx, y - off - L)
        if top:
            c.line(fx, y + h + off, fx, y + h + off + L)
    c.setDash()


def _draw_piece_at(c: Canvas, ctx: Ctx, piece: Piece, x, y, crop=True, top=True, bottom=True):
    w, h, b = piece.w * mm, piece.h * mm, ctx.bleed
    c.saveState()
    c.translate(x, y)
    path = c.beginPath()
    path.rect(-b, -b, w + 2 * b, h + 2 * b)
    c.clipPath(path, stroke=0, fill=0)
    piece.draw(c)
    c.restoreState()
    log = getattr(c, "_dd_log", None)
    if log is not None and not piece.side2:  # remember where it went, for the cutter
        log.append({"page": c.getPageNumber(), "size": tuple(c._pagesize), "piece": piece,
                    "x": x, "y": y})
    if getattr(c, "_dd_cut", False):
        return  # print & cut: the cutter trims; no crop marks or outlines to show at the edges
    if crop:
        _crop_marks(c, x, y, w, h, b, piece.folds, top, bottom)
    else:  # thin trim outline instead
        c.setStrokeColor(Color(0.6, 0.6, 0.6))
        c.setLineWidth(0.3)
        c.setDash(2, 2)
        c.rect(x, y, w, h)
        c.setDash()


def _caption(c: Canvas, x, y, text):
    if getattr(c, "_dd_cut", False):
        return  # keep the registration-mark corners clear; _cut_page labels the page
    c.setFillColor(Color(0.35, 0.35, 0.35))
    c.setFont("Helvetica", 7)
    c.drawString(x, y, text)


def _cut_page(c: Canvas, W, H, label: str):
    """Print & cut: Silhouette registration marks plus a short page label."""
    if not getattr(c, "_dd_cut", False):
        return
    from .cutter import draw_regmarks
    draw_regmarks(c, W, H)
    c.setFillColor(Color(0.35, 0.35, 0.35))
    c.setFont("Helvetica", 7)
    text = f"Page {c.getPageNumber()} · {label} · Print & Cut: black square at top-left on the mat"
    while c.stringWidth(text, "Helvetica", 7) > (W - 70) * mm and len(text) > 20:
        text = text[:-2]
    # 10 mm down: inside the G620's top margin for photo paper (up to 8 mm), level
    # with the marks and above the pieces
    c.drawCentredString(W / 2 * mm, (H - 10) * mm, text)


def _rotate_page(c: Canvas, W, H):
    c.translate(W * mm, H * mm)
    c.rotate(180)


def layout_inserts(c: Canvas, ctx: Ctx, pieces: list[Piece]):
    """Place pieces on pages, stacking two per page when they fit, one page per
    booklet side so duplex printing lines up."""
    pw, ph = PAPER.get(ctx.p.output.paper, PAPER["letter"])
    crop = ctx.p.output.crop_marks
    cut = getattr(c, "_dd_cut", False)
    if cut:
        # print & cut: no crop marks, so stack pieces like the single cards (bleeds
        # meeting) and only keep clear of the registration marks around the page
        margin = 15.0
        gap = max(2 * ctx.p.output.bleed_mm, 2.0)
        spare = 0.0
    else:
        margin = ctx.p.output.bleed_mm + 9  # room for crop marks
        gap = 2 * margin
        spare = 12.0
    i = 0
    while i < len(pieces):
        a = pieces[i]
        group = [a]
        booklet = "booklet" in a.title.lower()
        if not booklet and i + 1 < len(pieces) and "booklet" not in pieces[i + 1].title.lower():
            b = pieces[i + 1]
            if max(a.w, b.w) + 2 * margin <= pw and a.h + b.h + gap + 2 * margin <= ph - spare:
                group.append(b)
        landscape = any(pc.w + 2 * margin > pw for pc in group)
        W, H = (ph, pw) if landscape else (pw, ph)
        c.setPageSize((W * mm, H * mm))
        if ctx.p.output.inside_rotate_180 and any(pc.side2 for pc in group):
            _rotate_page(c, W, H)
        total_h = sum(pc.h for pc in group) + gap * (len(group) - 1)
        y = (H - total_h) / 2 + total_h
        for pc in group:
            y -= pc.h
            x = (W - pc.w) / 2
            if cut:
                x = _clear_of_marks(x, y, pc, W, H, ctx.p.output.bleed_mm)
            _draw_piece_at(c, ctx, pc, x * mm, y * mm, crop)
            mark = ctx.p.output.bleed_mm + (7.5 if crop else 1)  # clear of the crop marks
            _caption(c, (x + 8) * mm, (y + pc.h + mark - 2.5) * mm, pc.title)
            if pc.note:
                _caption(c, (x + 8) * mm, (y - mark) * mm, pc.note)
            y -= gap
        if not any(pc.side2 for pc in group):
            _cut_page(c, W, H, " + ".join(pc.title.split(" (")[0].split(":")[0] for pc in group))
        c.showPage()
        i += len(group)


def _clear_of_marks(x, y, pc, W, H, bleed):
    """Nudge a piece (x, y = bottom-left in mm) sideways so its bleed stays out
    of the registration marks' keep-clear corners: the top-right L pushes it
    left, the bottom-left L pushes it right."""
    from .cutter import REG_ARM, REG_INSET
    zone = REG_INSET + REG_ARM + 2.0          # corner square the L marks need clear
    top, bottom = y + pc.h + bleed, y - bleed  # bleed box, mm from the bottom
    if top > H - zone:                        # reaches down into the top-right corner
        x = min(x, W - zone - pc.w - bleed - 0.5)
    if bottom < zone:                         # reaches up into the bottom-left corner
        x = max(x, zone + bleed + 0.5)
    return x


def card_slots(out, n: int) -> tuple[float, float, list[float], float]:
    """Page size and card positions (mm from the bottom) for n (1 or 2) stacked
    single cards. The cards are centred left-right, so the back page lines up
    with the front when the sheet is turned over left-right."""
    pw, ph = PAPER.get(out.paper, PAPER["letter"])
    gap = max(2 * out.bleed_mm, 2.0)  # bleeds just meet: two straight cuts between cards
    total = n * FRONT_H + (n - 1) * gap
    top = (ph + total) / 2
    ys = [top - (i + 1) * FRONT_H - i * gap for i in range(n)]
    return pw, ph, ys, (pw - FRONT_W) / 2


def cards_per_sheet(out) -> int:
    pw, ph = PAPER.get(out.paper, PAPER["letter"])
    need = 2 * FRONT_H + max(2 * out.bleed_mm, 2.0) + 2 * (out.bleed_mm + 6.5 + 1)
    return 2 if need <= ph else 1


def layout_cards(c: Canvas, ctxs: list[Ctx], which=("front", "back")):
    """Single front cards, up to two albums per sheet. With 'Track list on back'
    each front page is followed by its back page, ready for duplex."""
    out = ctxs[0].p.output
    crop = out.crop_marks
    per = cards_per_sheet(out)
    with_back = out.single_back and "back" in which
    for start in range(0, len(ctxs), per):
        group = ctxs[start:start + per]
        pw, ph, ys, x = card_slots(out, len(group))
        sides = []
        if "front" in which:
            sides.append(("front", [piece_front_single(cx) for cx in group]))
        if with_back:
            sides.append(("back", [piece_single_back(cx) for cx in group]))
        for side, pieces in sides:
            c.setPageSize((pw * mm, ph * mm))
            if side == "back" and out.card_back_rotate_180:
                _rotate_page(c, pw, ph)
            for i, (pc, y) in enumerate(zip(pieces, ys)):
                _draw_piece_at(c, group[i], pc, x * mm, y * mm, crop,
                               top=(i == 0), bottom=(i == len(pieces) - 1))
            mark = out.bleed_mm + (7.5 if crop else 1)
            names = "  |  ".join(_album_name(cx.p) for cx in group)
            if side == "front":
                head = f"Front cards (120 × 120 mm): {names}"
                foot = ("Next page is the track-list side: print it on the back of this sheet "
                        "(auto duplex = flip on long edge; manual = see the card duplex test)."
                        if with_back else "")
            else:
                head = f"Card backs (track list), print on the back of the previous sheet: {names}"
                foot = "Turn the sheet over left-right: each back sits behind its own front."
            if ys[0] + FRONT_H + mark + 3 < ph - 3:  # above the crop marks, inside the printable area
                _caption(c, (x - 20) * mm, (ys[0] + FRONT_H + mark) * mm, head)
            if foot and ys[-1] - mark - 2 > 2:
                _caption(c, (x - 20) * mm, (ys[-1] - mark) * mm, foot)
            if side == "front":
                _cut_page(c, pw, ph, "Front cards")
            c.showPage()


# ------------------------------------------------------------------ disc labels

def _arc_text(c: Canvas, text, font, size, cx, cy, radius, top=True):
    """Draw text centred on the top (or bottom) of a circle, upright to the reader."""
    if not text:
        return
    widths = [stringWidth(ch, font, size) for ch in text]
    total = sum(widths) / radius  # radians
    max_ang = math.radians(150)
    if total > max_ang:  # shrink to fit the arc
        size *= max_ang / total
        widths = [w * max_ang / total for w in widths]
        total = max_ang
    c.setFont(font, size)
    ang = math.pi / 2 + total / 2 if top else -math.pi / 2 - total / 2
    for ch, w in zip(text, widths):
        half = w / 2 / radius
        a = ang - half if top else ang + half
        px, py = cx + radius * math.cos(a), cy + radius * math.sin(a)
        c.saveState()
        c.translate(px, py)
        c.rotate(math.degrees(a) - 90 if top else math.degrees(a) + 90)
        c.drawCentredString(0, 0, ch)
        c.restoreState()
        ang = ang - 2 * half if top else ang + 2 * half


def draw_disc_label(c: Canvas, ctx: Ctx, disc: Disc, cx, cy,
                    diameter=AVERY_DIAMETER, hole=AVERY_HOLE, bleed=AVERY_BLEED):
    """One disc face centred at (cx, cy) points: a ring *diameter* across
    with a *hole* in the middle (mm), the art running *bleed* mm past both."""
    p = ctx.p
    R = diameter / 2 * mm
    Rb = R + bleed * mm
    r_hole = hole / 2 * mm
    c.saveState()
    path = c.beginPath()
    path.circle(cx, cy, Rb)
    path.circle(cx, cy, max(0, r_hole - bleed * mm))
    c.clipPath(path, stroke=0, fill=0, fillMode=FILL_EVEN_ODD)  # ring
    c.setFillColor(ctx.bg)
    c.rect(cx - Rb, cy - Rb, 2 * Rb, 2 * Rb, stroke=0, fill=1)
    img = p.images.disc or p.images.front
    if img and draw_image_cover(c, img, cx - Rb, cy - Rb, 2 * Rb, 2 * Rb):
        dim = p.style.image_dim
        if not p.images.disc:
            dim = max(dim, 0.3)
        c.setFillColor(ctx.veil(dim))
        c.rect(cx - Rb, cy - Rb, 2 * Rb, 2 * Rb, stroke=0, fill=1)
    # accent ring around the hub
    c.setStrokeColor(ctx.accent)
    c.setLineWidth(0.8)
    c.circle(cx, cy, r_hole + 3 * mm, stroke=1, fill=0)

    multi = p.multi_disc
    c.setFillColor(ctx.fg)
    if p.style.disc_text_curved:
        _arc_text(c, p.title or "", ctx.bold, 13, cx, cy, R - 10 * mm, top=True)
        c.setFillColor(ctx.accent)
        _arc_text(c, (p.artist or "").upper(), ctx.reg, 9.5, cx, cy, R - 6 * mm, top=False)
    else:
        tw = 2 * math.sqrt(R ** 2 - (r_hole + 16 * mm) ** 2)
        s = fit_size(p.title, ctx.bold, 13, tw * 0.9)
        c.setFont(ctx.bold, s)
        c.drawCentredString(cx, cy + r_hole + 11 * mm, p.title)
        c.setFillColor(ctx.accent)
        s = fit_size(p.artist, ctx.reg, 9.5, tw * 0.9)
        c.setFont(ctx.reg, s)
        c.drawCentredString(cx, cy + r_hole + 5 * mm, p.artist)

    # side text: disc number, year, total time
    side = []
    if multi:
        side.append(f"DISC {disc.number}/{len(p.discs)}")
    if p.year:
        side.append(p.year)
    if disc.total_seconds and p.style.show_durations:
        side.append(fmt_time(disc.total_seconds))
    c.setFillColor(ctx.fg)
    c.setFont(ctx.bold if multi else ctx.reg, 7)
    for i, t in enumerate(side[:3]):
        c.drawRightString(cx - r_hole - 5 * mm, cy + 4 - i * 9, t)
    if disc.title:
        c.setFont(ctx.ital, 7)
        c.drawString(cx + r_hole + 5 * mm, cy - 2, ellipsize(disc.title, ctx.ital, 7, R - r_hole - 12 * mm))

    if p.style.disc_show_tracks and disc.tracks:
        top = cy - r_hole - 5 * mm
        h = 20 * mm if p.style.disc_text_curved else 30 * mm
        w = 66 * mm
        draw_tracklist(c, ctx, [disc], cx - w / 2, top, w, h, max_size=6, min_size=3.5,
                       with_credits=False, headers=False)
    c.restoreState()


def label_slots(ctxs: list[Ctx]) -> list[list[tuple[Ctx, Disc]]]:
    """Discs of every album in order, two per Avery sheet; a lone last label
    is repeated so the sheet isn't half wasted."""
    slots = [(cx, d) for cx in ctxs for d in (cx.p.discs or [Disc()])]
    if len(slots) % 2:
        slots.append(slots[-1])
    return [slots[i:i + 2] for i in range(0, len(slots), 2)]


def layout_disc_labels(c: Canvas, ctxs, outline=False, copies=None):
    ctxs = ctxs if isinstance(ctxs, list) else [ctxs]
    out = ctxs[0].p.output
    pw, ph = PAPER["letter"]  # Avery 8692 is a US Letter sheet
    ox, oy = out.label_offset_x_mm, out.label_offset_y_mm
    for _ in range(max(1, out.label_copies if copies is None else copies)):
        for sheet in label_slots(ctxs):
            c.setPageSize((pw * mm, ph * mm))
            for (cx_, disc), (x, y_top) in zip(sheet, AVERY_CENTERS):
                cx, cy = (x + ox) * mm, (ph - y_top - oy) * mm
                draw_disc_label(c, cx_, disc, cx, cy)
                if outline:
                    _label_outline(c, cx, cy)
            c.showPage()


def _label_outline(c: Canvas, cx, cy):
    c.setStrokeColor(Color(0.5, 0.5, 0.5))
    c.setLineWidth(0.3)
    c.setDash(2, 2)
    c.circle(cx, cy, AVERY_DIAMETER / 2 * mm)
    c.circle(cx, cy, AVERY_HOLE / 2 * mm)
    c.setDash()


# ------------------------------------------------------------------ printable discs (Canon disc tray)

def disc_geometry(out) -> tuple[float, float, float, float]:
    """(outer, inner, offset x, offset y) in mm, clamped to what can work."""
    outer = min(max(out.disc_outer_mm, DISC_OUTER_RANGE[0]), DISC_OUTER_RANGE[1])
    inner = min(max(out.disc_inner_mm, DISC_INNER_RANGE[0]), DISC_INNER_RANGE[1], outer - 20)
    return outer, inner, out.disc_offset_x_mm, out.disc_offset_y_mm


def _disc_centre(ox, oy):
    """Where the disc's centre is printed on the 120 mm page, in points
    (+x right, +y down as the printed disc is read)."""
    return (DISC_PAGE / 2 + ox) * mm, (DISC_PAGE / 2 - oy) * mm


def _disc_outline(c: Canvas):
    """The physical disc and its spindle hole (at the page centre, where the
    tray holds it), for previews."""
    c.saveState()
    c.setStrokeColor(Color(0.5, 0.5, 0.5))
    c.setLineWidth(0.3)
    c.setDash(2, 2)
    m = DISC_PAGE / 2 * mm
    c.circle(m, m, DISC_PAGE / 2 * mm - 0.3)
    c.circle(m, m, DISC_SPINDLE / 2 * mm)
    c.restoreState()


def disc_slots(ctxs: list[Ctx]) -> list[tuple[Ctx, Disc]]:
    """Every disc of every album in order: one page (one printed disc) each."""
    return [(cx, d) for cx in ctxs for d in (cx.p.discs or [Disc()])]


def layout_disc_prints(c: Canvas, ctxs, outline=False, copies=None):
    ctxs = ctxs if isinstance(ctxs, list) else [ctxs]
    out = ctxs[0].p.output
    outer, inner, ox, oy = disc_geometry(out)
    cx, cy = _disc_centre(ox, oy)
    for _ in range(max(1, out.disc_copies if copies is None else copies)):
        for cx_, disc in disc_slots(ctxs):
            c.setPageSize((DISC_PAGE * mm, DISC_PAGE * mm))
            if outline:     # preview: show the bare tray around the disc
                c.setFillColor(Color(0.85, 0.85, 0.85))
                c.rect(0, 0, DISC_PAGE * mm, DISC_PAGE * mm, stroke=0, fill=1)
                c.setFillColor(Color(0.96, 0.96, 0.96))
                c.circle(DISC_PAGE / 2 * mm, DISC_PAGE / 2 * mm, DISC_PAGE / 2 * mm, stroke=0, fill=1)
            draw_disc_label(c, cx_, disc, cx, cy, diameter=outer, hole=inner, bleed=0)
            if outline:
                _disc_outline(c)
            c.showPage()


def disc_test_page(path_or_buf, out):
    """Alignment test for the disc tray: rings at the printable outer and
    inner diameters, a cross through the centre, 1 mm ticks along it, and a
    dot on the up arm. Scan it and discalign.measure finds the offsets."""
    outer, inner, ox, oy = disc_geometry(out)
    c = Canvas(path_or_buf, pagesize=(DISC_PAGE * mm, DISC_PAGE * mm))
    c.setTitle("Disc tray alignment test")
    c.setAuthor("discdesign")
    cx, cy = _disc_centre(ox, oy)
    R, r = outer / 2 * mm, inner / 2 * mm
    c.setStrokeColor(Color(0, 0, 0))
    c.setLineWidth(0.35)
    c.circle(cx, cy, R)
    c.circle(cx, cy, r)
    for sx, sy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        c.line(cx + sx * r, cy + sy * r, cx + sx * R, cy + sy * R)
        # ticks 1 mm apart inward from the outer ring; every 5th longer
        for k in range(0, 11):
            d = R - k * mm
            ln = (2.2 if k % 5 == 0 else 1.2) * mm
            px, py = cx + sx * d, cy + sy * d
            if sx:
                c.line(px, py - ln / 2, px, py + ln / 2)
            else:
                c.line(px - ln / 2, py, px + ln / 2, py)
    c.setFillColor(Color(0, 0, 0))
    c.circle(cx, cy + (R + r) / 2, 2 * mm, stroke=0, fill=1)   # up marker, for discalign
    c.setFont("Helvetica-Bold", 9)
    c.drawString(cx + 2 * mm, cy + R - 16 * mm, "TOP")
    c.setFont("Helvetica", 6)
    for i, t in enumerate([f"outer {outer:g} mm, inner {inner:g} mm",
                           f"offset x {ox:+g} mm, y {oy:+g} mm",
                           "ticks: 1 mm in from the outer ring",
                           "gaps to the disc edge should match"]):
        c.drawString(cx + 2 * mm, cy - r - 8 * mm - i * 8, t)
    c.showPage()
    c.save()


def disc_tone_lut(strength: float) -> list[int]:
    """A 768-entry RGB table that pre-compensates the disc's response
    (DISC_RESPONSE): above DISC_TONE_KNEE the print is aimed at the design
    value itself; below it the aim eases down to the disc's floor, so the
    shadows keep their detail instead of all clipping to the floor.
    *strength* 0..1 blends from no change to the full correction."""
    strength = min(max(strength, 0.0), 1.0)
    lut = []
    for floor, gamma in DISC_RESPONSE:
        k = DISC_TONE_KNEE
        p = k / (k - floor)               # slope 1 at the knee
        for v in range(256):
            aim = v if v >= k else floor + (k - floor) * (v / k) ** p
            x = 255 * max(0.0, (aim - floor) / (255 - floor)) ** (1 / gamma)
            lut.append(int(round(v + strength * (x - v))))
        lut[-1] = 255                     # unprinted stays unprinted
    return lut


def _tone_corrected(pdf_bytes: bytes, out, strength: float, title: str, ring=None):
    """Rasterise each page and apply disc_tone_lut, as a new PDF of images.
    ring = (cx, cy, outer, inner) in points: paint only inside it, so JPEG
    ringing at the art's edge can't put faint ink on the rim or the hub."""
    import pypdfium2 as pdfium
    lut = disc_tone_lut(strength)
    src = pdfium.PdfDocument(pdf_bytes)
    c = Canvas(out, pagesize=(DISC_PAGE * mm, DISC_PAGE * mm))
    c.setTitle(title)
    c.setAuthor("discdesign")
    try:
        for page in src:
            w, h = page.get_size()
            img = page.render(scale=DISC_RASTER_DPI / 72).to_pil().convert("RGB").point(lut)
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=95, subsampling=0, dpi=(DISC_RASTER_DPI,) * 2)
            buf.seek(0)
            c.setPageSize((w, h))
            c.saveState()
            if ring:
                cx, cy, ro, ri = ring
                path = c.beginPath()
                path.circle(cx, cy, ro)
                path.circle(cx, cy, ri)
                c.clipPath(path, stroke=0, fill=0, fillMode=FILL_EVEN_ODD)
            c.drawImage(ImageReader(buf), 0, 0, w, h)
            c.restoreState()
            c.showPage()
    finally:
        src.close()
    c.save()


def render_disc_pdf(projects, out, outlines=False, tone: float | None = None):
    """One 120 x 120 mm page per disc, to print in the disc tray. tone
    (0..1, default: the project's disc_tone) pre-compensates the disc's
    light, flat print; the page is then sent as a 600 dpi image."""
    projs = _batch(projects)
    ctxs = [Ctx(p) for p in projs]
    title = "  +  ".join(_album_name(p) for p in projs) or "Printable disc"
    tone = projs[0].output.disc_tone if tone is None else tone
    target = io.BytesIO() if tone > 0 else out
    c = Canvas(target, pagesize=(DISC_PAGE * mm, DISC_PAGE * mm))
    c.setTitle(title)
    c.setAuthor("discdesign")
    layout_disc_prints(c, ctxs, outline=outlines)
    c.save()
    if tone > 0:
        outer, inner, ox, oy = disc_geometry(projs[0].output)
        cx, cy = _disc_centre(ox, oy)
        _tone_corrected(target.getvalue(), out, tone, title,
                        ring=(cx, cy, outer / 2 * mm, inner / 2 * mm))


def calibration_page(path_or_buf, offset_x=0.0, offset_y=0.0):
    """A test sheet for Avery 8692: print on plain paper, hold it against a label
    sheet up to a light, and measure how far the circles are off."""
    pw, ph = PAPER["letter"]
    c = Canvas(path_or_buf, pagesize=(pw * mm, ph * mm))
    c.setTitle("Avery 8692 calibration")
    for x, y_top in AVERY_CENTERS:
        cx, cy = (x + offset_x) * mm, (ph - y_top - offset_y) * mm
        c.setStrokeColor(Color(0, 0, 0))
        c.setLineWidth(0.4)
        c.circle(cx, cy, AVERY_DIAMETER / 2 * mm)
        c.circle(cx, cy, AVERY_HOLE / 2 * mm)
        c.line(cx - 65 * mm, cy, cx + 65 * mm, cy)
        c.line(cx, cy - 65 * mm, cx, cy + 65 * mm)
        c.setLineWidth(0.25)
        for k in range(-10, 11):  # mm ticks along the crosshair near the rim
            L = 3 * mm if k % 5 == 0 else 1.5 * mm
            for sx in (-1, 1):
                ex = cx + sx * AVERY_DIAMETER / 2 * mm
                c.line(ex + k * mm, cy - L / 2, ex + k * mm, cy + L / 2)
            for sy in (-1, 1):
                ey = cy + sy * AVERY_DIAMETER / 2 * mm
                c.line(cx - L / 2, ey + k * mm, cx + L / 2, ey + k * mm)
    c.setFont("Helvetica", 8)
    lines = [
        "Avery 8692 calibration sheet - print at 100% / 'Actual size' (no 'fit to page').",
        "Lay this over a label sheet against a window. Tick marks are 1 mm apart at the rim.",
        f"Current offsets: x {offset_x:+.1f} mm, y {offset_y:+.1f} mm.  If the printed circle sits "
        "to the RIGHT of the label, use a negative x offset; if it sits LOWER, use a negative y offset.",
    ]
    for i, ln in enumerate(lines):
        c.drawCentredString(pw / 2 * mm, (ph / 2 + 3 - i * 4) * mm, ln)
    c.showPage()
    c.save()


def duplex_test(path_or_buf, paper="letter", cards=False):
    """Two pages for working out manual duplex (printers without an auto-duplexer).
    Print page 1, reload the sheet to print page 2 on its back, then check.
    cards=False tests the landscape booklet, cards=True the portrait card sheet."""
    pw, ph = PAPER.get(paper, PAPER["letter"])
    if cards:
        class _O:  # card positions as for a real two-album sheet with 3 mm bleed
            pass
        o = _O()
        o.paper, o.bleed_mm = paper, 3.0
        W, H, ys, x0 = card_slots(o, 2)
        boxes = [(x0, y, FRONT_W, FRONT_H, lbl) for y, lbl in zip(ys, ("TOP card", "BOTTOM card"))]
        setting = "Rotate Card Backs 180°"
        turn = "Turn it over like a book page (left-right, holding it upright)"
    else:
        W, H = ph, pw  # booklets print landscape
        x0, y0 = (W - 2 * FRONT_W) / 2, (H - FRONT_H) / 2
        boxes = [(x0, y0, FRONT_W, FRONT_H, "LEFT panel"), (x0 + FRONT_W, y0, FRONT_W, FRONT_H, "RIGHT panel")]
        setting = "Rotate Booklet Inside 180°"
        turn = "Turn it over like a book page (left-right, holding it sideways)"
    c = Canvas(path_or_buf, pagesize=(W * mm, H * mm))
    c.setTitle("Manual duplex test" + (" - cards" if cards else " - booklet"))
    for side in (1, 2):
        c.setPageSize((W * mm, H * mm))
        c.setStrokeColor(Color(0, 0, 0))
        c.setFillColor(Color(0, 0, 0))
        c.setLineWidth(0.6)
        for bx, by, bw, bh, label in boxes:
            c.rect(bx * mm, by * mm, bw * mm, bh * mm)
            cx, cy = (bx + bw / 2) * mm, (by + bh / 2) * mm
            c.setFont("Helvetica-Bold", 36)
            c.drawCentredString(cx, cy + 6 * mm, f"SIDE {side}")
            c.setFont("Helvetica", 13)
            c.drawCentredString(cx, cy - 4 * mm, f"{label}  -  this way up")
            p = c.beginPath()  # arrow pointing to the top
            p.moveTo(cx, cy + 45 * mm)
            p.lineTo(cx - 8 * mm, cy + 33 * mm)
            p.lineTo(cx + 8 * mm, cy + 33 * mm)
            p.close()
            c.drawPath(p, stroke=0, fill=1)
        c.setFont("Helvetica", 8.5)
        msg = ("Print this page, then put the sheet back in the printer to print SIDE 2 on its back."
               if side == 1 else
               "Hold the sheet to the light: each SIDE 2 frame should sit exactly behind a SIDE 1 frame. "
               f"{turn}: if SIDE 2 is upside down, turn on '{setting}'. Note how you reloaded the paper.")
        lines = simpleSplit(msg, "Helvetica", 8.5, (W - 24) * mm)
        y_text = min(b[1] for b in boxes) - 5
        if y_text - 4.5 * len(lines) < 4:  # no room below: put it above
            y_text = max(b[1] + b[3] for b in boxes) + 4 + 4.5 * len(lines)
        for i, ln in enumerate(lines):
            c.drawString(12 * mm, (y_text - i * 4.5) * mm, ln)
        c.showPage()
    c.save()


# ------------------------------------------------------------------ public API

def _batch(projects) -> list[Project]:
    """Albums printed together share the first album's print settings."""
    projects = projects if isinstance(projects, (list, tuple)) else [projects]
    projects = [p for p in projects if p is not None]
    if len(projects) <= 1:
        return list(projects)
    first = projects[0]
    out = [first]
    for p in projects[1:]:
        clone = Project.from_dict(p.to_dict())
        clone.output = first.output
        out.append(clone)
    return out


def render_pdf(projects, out, pieces: list[str] | None = None, outlines=False, log: list | None = None,
               cut_marks: bool | None = None):
    """Render the selected pieces for one album, or several printed together
    (single cards and disc labels then share sheets), to *out*. *log*, if
    given, collects where every front-side piece was placed (for cutting).
    cut_marks overrides the projects' registration-mark setting."""
    projs = _batch(projects)
    ctxs = [Ctx(p) for p in projs]
    o = projs[0].output
    keys = pieces if pieces is not None else o.pieces
    pw, ph = PAPER.get(o.paper, PAPER["letter"])
    c = Canvas(out, pagesize=(pw * mm, ph * mm))
    c.setTitle("  +  ".join(_album_name(p) for p in projs) or "CD inserts")
    c._dd_cut = o.cut_marks if cut_marks is None else cut_marks
    c._dd_log = log
    c.setAuthor("discdesign")
    did = False
    if "standard_front" in keys and o.standard_front == "single":
        layout_cards(c, ctxs)
        did = True
    ins = [pc for cx in ctxs for pc in insert_pieces(cx, [k for k in keys if k != "disc_labels"])]
    if ins:
        layout_inserts(c, ctxs[0], ins)
        did = True
    if "disc_labels" in keys:
        layout_disc_labels(c, ctxs, outline=outlines)
        did = True
    if not did:
        c.drawString(72, 720, "Nothing selected to print.")
        c.showPage()
    c.save()


def render_preview_pdf(proj: Project, key: str, batch: list[Project] | None = None) -> bytes:
    """One piece on a page just big enough for it, or a whole sheet for the
    sheet previews (for on-screen preview). batch = all loaded albums in order."""
    batch = _batch(batch) if batch else [proj]
    buf = io.BytesIO()
    if key == "disc_print":
        c = Canvas(buf)
        layout_disc_prints(c, [Ctx(proj)], outline=True, copies=1)    # this album's first disc
        c.save()
        return buf.getvalue()
    if key in ("disc_labels", "card_sheet", "card_back_sheet"):
        c = Canvas(buf)
        ctxs = [Ctx(p) for p in batch]
        # the preview shows page 1: the first label sheet / card sheet
        if key == "disc_labels":
            layout_disc_labels(c, ctxs, outline=True, copies=1)
        else:
            layout_cards(c, ctxs, which=("front",) if key == "card_sheet" else ("back",))
        c.save()
        return buf.getvalue()
    ctx = Ctx(proj)
    if key == "booklet_outside":
        pieces = [piece_booklet_outside(ctx)]
    elif key == "booklet_inside":
        pieces = [piece_booklet_inside(ctx)]
    elif key == "card_front":
        pieces = [piece_front_single(ctx)]
    elif key == "card_back":
        pieces = [piece_single_back(ctx)]
    else:
        pieces = insert_pieces(ctx, [key])
    c = Canvas(buf)
    pad = 6 * mm
    for pc in pieces:
        c.setPageSize((pc.w * mm + 2 * pad, pc.h * mm + 2 * pad))
        c.setFillColor(Color(0.85, 0.85, 0.85))
        c.rect(0, 0, pc.w * mm + 2 * pad, pc.h * mm + 2 * pad, stroke=0, fill=1)
        _draw_piece_at(c, ctx, pc, pad, pad, crop=False)
        for f in pc.folds:
            c.setStrokeColor(Color(1, 1, 1, 0.5))
            c.setDash(3, 3)
            c.line(pad + f * mm, pad, pad + f * mm, pad + pc.h * mm)
            c.setDash()
        c.showPage()
    c.save()
    return buf.getvalue()


def preview_keys(proj: Project, n_albums: int = 1) -> list[tuple[str, str]]:
    """(key, label) pairs the GUI can preview."""
    o = proj.output
    keys = []
    if o.standard_front == "single":
        keys.append(("card_front", "Front card"))
        if o.single_back:
            keys.append(("card_back", "Card back"))
        if n_albums > 1:
            keys.append(("card_sheet", "Card sheet (both albums)"))
            if o.single_back:
                keys.append(("card_back_sheet", "Card back sheet (both albums)"))
    else:
        keys += [("booklet_outside", "Booklet outside"), ("booklet_inside", "Booklet inside")]
    keys += [("standard_tray", "Tray card"), ("slim", "Slim insert"),
             ("disc_labels", "Disc labels (both albums)" if n_albums > 1 else "Disc labels"),
             ("disc_print", "Printable disc")]
    return keys
