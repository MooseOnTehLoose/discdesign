"""PDF rendering of jewel-case inserts, Avery 8692 disc labels and art for
printing straight onto printable discs (Canon disc tray).

All piece geometry is in millimetres; reportlab works in points (1/72 in).
Each piece is drawn in its own coordinate system whose origin is the bottom-left
corner of the trim box. Background art extends into the bleed.
"""
from __future__ import annotations

import io
import math
import threading
from contextlib import contextmanager
from dataclasses import dataclass, replace
from functools import lru_cache, wraps
from typing import Callable

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageMath, ImageOps
from reportlab.lib.colors import Color, HexColor
from reportlab.lib.units import inch, mm
from reportlab.lib.utils import ImageReader, simpleSplit
from reportlab.pdfbase.pdfmetrics import stringWidth as _rl_stringWidth
from reportlab.pdfgen.canvas import FILL_EVEN_ODD
from reportlab.pdfgen.canvas import Canvas as _RLCanvas

from . import fonts
from .model import Disc, ElementStyle, Project, TrackLayout, fmt_time

# The app draws from several threads (preview, printing, cut list), but pdfium isn't thread-safe
# and the image caches are shared: whatever draws or reads a PDF holds this lock.
RENDER_LOCK = threading.RLock()


def one_at_a_time(fn):
    @wraps(fn)
    def locked(*args, **kwargs):
        with RENDER_LOCK:
            return fn(*args, **kwargs)
    return locked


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
# Matte was measured on Verbatim white matte inkjet discs. Glossy was measured on a CMC
# WaterShield (300 dpi scan of an uncorrected print, 2026-12-20): midtones print darker than
# the design, so its correction lightens them.
DISC_RESPONSES = {
    "matte": ((69.0, 1.15), (69.0, 1.20), (68.5, 1.34)),   # R, G, B: (floor, gamma)
    "glossy": ((58.0, 1.70), (69.0, 2.20), (61.5, 2.05)),
}
DISC_MEDIA = [("glossy", "Glossy inkjet (CMC)"), ("matte", "Matte inkjet (Verbatim)")]

# Disc templates: (id, name, printable diameter mm, hub diameter mm, surface). Measured from
# 600 dpi scans of blank discs, with about 0.25 mm kept clear of each edge of the white
# coating so tray-loading error (about +-0.2 mm) doesn't put ink on bare plastic.
#   CMC Pro WaterShield CD-R (TCDR-WPP-SB-WS1), white high gloss, hub-printable: disc 119.7,
#   coating out to about 118.0, clear stacking ring to about 23.5 (scanned 2026-12-16).
#   Verbatim 95252, white matte: disc 119.9, coating 118.5, hub not printable.
DISC_TYPES = [
    ("cmc-watershield", "CMC Pro WaterShield (glossy, hub-printable)", 117.5, 24.0, "glossy"),
    ("verbatim-matte", "Verbatim white matte inkjet", 118.0, 41.0, "matte"),
]


def disc_type_of(out) -> str:
    """The template these print settings match, or "custom"."""
    for tid, _name, outer, inner, media in DISC_TYPES:
        if (abs(out.disc_outer_mm - outer) < 0.05 and abs(out.disc_inner_mm - inner) < 0.05
                and out.disc_media == media):
            return tid
    return "custom"


def apply_disc_type(out, tid: str) -> bool:
    """Set the printable and hub diameters and surface from a template."""
    for t, _name, outer, inner, media in DISC_TYPES:
        if t == tid:
            out.disc_outer_mm, out.disc_inner_mm, out.disc_media = outer, inner, media
            return True
    return False


# what the New Project wizard offers: a labelled CD-R, or a printable disc template
DISC_CHOICES = [
    ("label", "Plain CD-R with Label Sheet", "Print a label on an Avery 8692 sheet and stick it on"),
    ("verbatim-matte", "Verbatim Matte", "Print straight onto the disc: white matte, hub not printed"),
    ("cmc-watershield", "CMC Glossy", "Print straight onto the disc: WaterShield, printed to the hub"),
]


def disc_choice(out) -> str:
    """The disc chosen: label, a DISC_TYPES id, "custom", or "" if never chosen."""
    if out.disc_kind == "printed":
        return disc_type_of(out)
    return "label" if out.disc_kind == "label" else ""


def apply_disc_choice(out, choice: str) -> None:
    """Choose a labelled CD-R ("label") or a printable disc (a DISC_TYPES id, or "custom")."""
    rest = [k for k in out.pieces if k != "disc_labels"]
    if choice == "label":
        out.disc_kind, out.pieces = "label", rest + ["disc_labels"]
    else:
        out.disc_kind, out.pieces = "printed", rest
        apply_disc_type(out, choice)


DISC_RESPONSE = DISC_RESPONSES["matte"]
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


# Text effects (Style.text_effect, ElementStyle.effect). outline and box are drawn
# round each line; frosted, blur and scrim are drawn once behind a whole element
# (see _draw_patch), as an image made from the art underneath.
EFFECTS = ("none", "outline", "box", "frosted", "blur", "scrim")
PATCH_EFFECTS = ("frosted", "blur", "scrim")


class TextColor(Color):
    """A project's text colour, carrying the style's text effect (Style.text_effect):
    any text the canvas draws in it gets that effect."""

    def __init__(self, base: Color, effect="none", effect_color: Color | None = None, alpha=None,
                 box_shape="rounded", strength=0.5):
        super().__init__(base.red, base.green, base.blue, base.alpha if alpha is None else alpha)
        self.strength = strength
        self.effect = effect if effect in EFFECTS else "none"
        self.effect_color = effect_color or Color(0, 0, 0)
        self.box_shape = "square" if box_shape == "square" else "rounded"


OUTLINE_W = 0.2     # outline stroke, x font size (half of it shows outside the letters)
BOX_PAD = 0.28      # box padding round the text, x font size


class Canvas(_RLCanvas):
    """Canvas that draws each run of a string in a font that has its glyphs
    (e.g. Japanese track titles fall back to a CJK font), with the outline or box
    of the current fill colour's text effect (see TextColor)."""

    no_effect = False   # set while drawing text that brings its own (e.g. curved disc text)

    _dd_els: list = None    # the design elements being drawn (innermost last): see element()
    _dd_labels: list = None  # if set, collects each finished page's _dd_page_label
    _dd_pages: list = None   # if set, collects {"label", "side", "flip"} for each page
    _dd_page_label = ""
    _dd_page_side = ""       # front | back of a two-sided sheet ("" = one-sided)
    _dd_page_flip = ""       # long | short: the edge the sheet turns over on
    _dd_text: dict = None    # where each panel's text starts in _code: see element()
    _dd_bgs: list = None     # the art drawn on this page so far (see draw_image_cover)

    def showPage(self):
        self._dd_bgs = []
        self._dd_text = {}
        if self._dd_labels is not None:
            self._dd_labels.append(self._dd_page_label)
        if self._dd_pages is not None:
            self._dd_pages.append({"label": self._dd_page_label, "side": self._dd_page_side,
                                   "flip": self._dd_page_flip})
        self._dd_page_label = self._dd_page_side = self._dd_page_flip = ""
        super().showPage()

    def _box_square(self) -> bool:
        """The current text's box has square corners (the element's choice, else the album's)."""
        el = self._dd_els[-1] if self._dd_els else None
        if el is not None and el.box_shape:
            return el.box_shape == "square"
        return getattr(getattr(self, "_fillColorObj", None), "box_shape", "rounded") == "square"

    def _effect(self):
        col = getattr(self, "_fillColorObj", None)
        el = self._dd_els[-1] if self._dd_els else None
        if self.no_effect or not isinstance(col, TextColor):
            return "none", None
        effect, ecol = col.effect, col.effect_color
        if el is not None:
            effect = el.effect or effect
            ecol = el.effect_color or ecol
        return effect, ecol

    def _effect_margins(self):
        """The current element's extra effect margins (sides, top and bottom), page points."""
        es = self._dd_els[-1].es if self._dd_els else None
        return (es.effect_mx * mm, es.effect_my * mm) if es else (0.0, 0.0)

    def _page_scale(self):
        """Page points per unit of the current coordinates."""
        m = self._currentMatrix
        return math.sqrt(abs(m[0] * m[3] - m[1] * m[2])) or 1.0

    def dd_box(self, x, y, w, h):
        """Record that the current element covers this box (in the current coordinates)."""
        if not self._dd_els:
            return
        m = self._currentMatrix
        for px, py in ((x, y), (x + w, y), (x, y + h), (x + w, y + h)):
            self._dd_els[-1].extend(m[0] * px + m[2] * py + m[4], m[1] * px + m[3] * py + m[5])

    def _runs_draw(self, x, y, text, anchor, **kw):
        el = self._dd_els[-1] if self._dd_els else None
        if el is not None and (el.font_map or el.text_color is not None):
            old_font, old_fill = (self._fontname, self._fontsize), self._fillColorObj
            if el.font_map:
                self.setFont(el.font_map.get(self._fontname, self._fontname), self._fontsize)
            if el.text_color is not None and isinstance(old_fill, Color):
                self.setFillColor(TextColor(el.text_color, getattr(old_fill, "effect", "none"),
                                            getattr(old_fill, "effect_color", None),
                                            alpha=getattr(old_fill, "alpha", 1),
                                            box_shape=getattr(old_fill, "box_shape", "rounded"),
                                            strength=getattr(old_fill, "strength", 0.5)))
            try:
                return self._runs_draw_plain(x, y, text, anchor, **kw)
            finally:
                self.setFont(*old_font)
                self.setFillColor(old_fill)
        return self._runs_draw_plain(x, y, text, anchor, **kw)

    def _runs_draw_plain(self, x, y, text, anchor, **kw):
        font, size = self._fontname, self._fontsize
        parts = fonts.runs(text, font)
        total = sum(_rl_stringWidth(seg, f, size) for seg, f in parts)
        x0 = x - (total if anchor == "r" else total / 2 if anchor == "c" else 0)
        if text.strip():
            if self._dd_els:
                self._dd_els[-1].has_text = True
            self.dd_box(x0, y - size * 0.25, total, size * 0.98)
        effect, ecol = self._effect() if text.strip() else ("none", None)
        if effect in PATCH_EFFECTS:
            m = self._currentMatrix
            pts = [(m[0] * px + m[2] * py + m[4], m[1] * px + m[3] * py + m[5])
                   for px in (x0, x0 + total) for py in (y - size * 0.25, y + size * 0.73)]
            xs, ys = [q[0] for q in pts], [q[1] for q in pts]
            self._patch_text(effect, ecol, size, box=(min(xs), min(ys), max(xs), max(ys)))
        if effect == "box":
            pad = size * BOX_PAD
            mx, my = (v / self._page_scale() for v in self._effect_margins())
            px, py = max(0.0, pad + mx), max(0.0, pad * 0.6 + my)
            rect = (x0 - px, y - size * 0.25 - py, total + 2 * px, size * 0.98 + 2 * py)
            radius = 0 if self._box_square() else pad * 0.5
            if mx > 0 or my > 0:    # could cover text already drawn: goes under all the element's text
                self._dd_els[-1].line_boxes.append((tuple(self._currentMatrix), rect, radius, ecol))
            else:
                self._line_box(rect, radius, ecol)
        if effect == "outline":
            self.saveState()
            self.setStrokeColor(ecol)
            self.setLineWidth(size * OUTLINE_W)
            self.setLineJoin(1)
            self._segments(x0, y, parts, size, mode=1)
            self.restoreState()
        if len(parts) == 1 and parts[0][1] == font:
            return super().drawString(x0, y, text, **kw)
        self._segments(x0, y, parts, size)
        self.setFont(font, size)

    def _line_box(self, rect, radius, col, m=None):
        """One line's box, in the current coordinates or those of the matrix m."""
        self.saveState()
        if m is not None:
            self._to_page()
            self.transform(*m)
        self.setFillColor(col)
        if radius:
            self.roundRect(*rect, radius, stroke=0, fill=1)
        else:
            self.rect(*rect, stroke=0, fill=1)
        self.restoreState()

    def _to_page(self):
        """Go back to page coordinates (inside a saveState)."""
        a, b, cc, d, e, f = self._currentMatrix
        det = a * d - b * cc or 1.0
        self.transform(d / det, -b / det, -cc / det, a / det, (cc * f - d * e) / det, (b * e - a * f) / det)

    def _patch_text(self, effect, ecol, size, box=None, arc=None):
        """Note text that wants a patch effect: its element draws one patch behind all
        of its text when it ends (see element()); text outside any element gets its own."""
        m = self._currentMatrix
        scale = self._page_scale()
        if arc is not None:   # (cx, cy, radius, thickness, a0, a1) in the current coordinates
            cx, cy, r, th, a0, a1 = arc
            rot = math.atan2(m[1], m[0])
            arc = (m[0] * cx + m[2] * cy + m[4], m[1] * cx + m[3] * cy + m[5],
                   r * scale, th * scale, a0 + rot, a1 + rot)
        el = self._dd_els[-1] if self._dd_els else None
        k = getattr(getattr(self, "_fillColorObj", None), "strength", 0.5)
        if el is not None and el.es.effect_strength >= 0:
            k = el.es.effect_strength
        # boxes are in page coordinates, where the sides of text turned 90 degrees are its top and bottom
        fx = (effect, ecol, self._box_square(), min(max(k, 0.0), 1.0), self._effect_margins(),
              abs(m[1]) > abs(m[0]))
        if el is None:
            _draw_patch(self, fx, size * scale, [box] if box else [], [arc] if arc else [])
            return
        el.fx = el.fx or fx
        el.fx_size = max(el.fx_size, size * scale)
        if box:
            el.fx_boxes.append(box)
        if arc:
            el.fx_arcs.append(arc)

    def _segments(self, x0, y, parts, size, mode=0):
        """Draw the font runs from x0; text render mode 1 strokes them (the outline)."""
        if mode:
            t = self.beginText(x0, y)
            t.setTextRenderMode(mode)
            for seg, f in parts:
                t.setFont(f, size)
                t.textOut(seg)
            self.drawText(t)
            return
        for seg, f in parts:
            self.setFont(f, size)
            super().drawString(x0, y, seg)
            x0 += _rl_stringWidth(seg, f, size)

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


@dataclass(frozen=True)
class Art:
    """An image and how it was moved and zoomed (model.clean_crop). False if there is none."""
    path: str = ""
    crop: tuple = ()

    def __bool__(self):
        return bool(self.path)


def art(p: Project, *slots: str) -> Art:
    """The first of these images (model.Images) that the project has."""
    for k in slots:
        if getattr(p.images, k):
            return Art(getattr(p.images, k), tuple(p.images.crops.get(k) or ()))
    return Art()


def crop_box(iw: int, ih: int, aspect: float, crop=()) -> tuple[int, int, int, int]:
    """The part of an iw x ih image that fills a box of this aspect (width / height)."""
    if iw / ih > aspect:
        w, h = int(ih * aspect), ih
    else:
        w, h = iw, int(iw / aspect)
    if not crop:
        x, y = (iw - w) // 2, (ih - h) // 2
        return x, y, x + w, y + h
    zoom, cx, cy = crop
    w, h = max(1, round(w / zoom)), max(1, round(h / zoom))
    x, y = (max(0, min(n - s, round(n * c - s / 2))) for n, s, c in ((iw, w, cx), (ih, h, cy)))
    return x, y, x + w, y + h


def art_frames(p: Project, slot: str) -> list[dict]:
    """The shapes an image is cropped to in this project: {"name", "w", "h" (mm, with the bleed),
    "bleed": (left, bottom, right, top), "hole": a disc's, else 0}. If nothing uses it now, the
    shapes it is meant for."""
    o = p.output
    on, b = o.pieces, o.bleed_mm
    booklet = o.standard_front != "single"
    left, right, every = (1, 1, 0, 1), (0, 1, 1, 1), (1, 1, 1, 1)
    printed = o.disc_kind == "printed"
    outer, inner = disc_geometry(o)[:2] if printed else (AVERY_DIAMETER + 2 * AVERY_BLEED,
                                                         AVERY_HOLE - 2 * AVERY_BLEED)
    uses = [        # images in order of preference, is it printed, name, size, edges with bleed
        (("front",), "standard_front" in on, "Front cover", FRONT_W, FRONT_H, right if booklet else every),
        (("front",), "slim" in on, "Slim insert front", FRONT_W, FRONT_H, right),
        (("back",), "standard_tray" in on, "Tray card", TRAY_W - 2 * TRAY_SPINE, TRAY_H, (0, 1, 0, 1)),
        (("back",), "slim" in on, "Slim insert back", FRONT_W, FRONT_H, left),
        (("inside",), "standard_front" in on and booklet, "Booklet inside", FRONT_W, FRONT_H, right),
        (("inside",), "standard_front" in on and not booklet and o.single_back, "Card back",
         FRONT_W, FRONT_H, every),
        (("inside", "back"), "standard_front" in on and booklet, "Booklet back", FRONT_W, FRONT_H, left),
        (("tray_inside", "inside", "front"), "standard_tray" in on and o.tray_back, "Tray card inside",
         TRAY_W, TRAY_H, every),
        (("disc", "front"), True, "Disc", outer, outer, None),
    ]
    out = []
    for wanted in (lambda slots, used: used and next((k for k in slots if getattr(p.images, k)), "") == slot,
                   lambda slots, used: slots[0] == slot):
        for slots, used, name, w, h, edges in uses:
            if wanted(slots, used):
                bl = tuple(b * e for e in edges or (0, 0, 0, 0))
                out.append({"name": name, "w": w + bl[0] + bl[2], "h": h + bl[1] + bl[3], "bleed": bl,
                            "hole": inner if edges is None else 0})
        if out:
            break
    return out


def page_frame(p: Project, n: int) -> dict:
    """The shape of the picture on an added booklet page (see art_frames)."""
    b = p.output.bleed_mm
    return {"name": f"Page {n}", "w": FRONT_W + b, "h": FRONT_H + 2 * b,
            "bleed": (0, b, b, b) if n % 2 else (b, b, 0, b), "hole": 0}


@lru_cache(maxsize=64)
def _cover_crop(path: str, w_mm: float, h_mm: float, dpi: int = 300, fade=None, crop=()):
    """Crop the image to the box aspect and cap resolution; returns
    (ImageReader, the PIL image). fade = (rgb, max_alpha, height_fraction) blends a
    smooth gradient into the bottom."""
    im = _load_image(path)
    if im is None:
        return None
    target = w_mm / h_mm
    im = im.crop(crop_box(*im.size, target, crop))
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
    return ImageReader(buf), im


def draw_image_cover(c: Canvas, image: Art, x, y, w, h, fade=None) -> dict | bool:
    """Fill the box (points) with the image, cropping to fit. Returns False if no
    image, else the canvas's record of it (set its "veil" to the colour drawn over it)."""
    got = _cover_crop(image.path, round(w / mm, 1), round(h / mm, 1), fade=fade, crop=image.crop)
    if got is None:
        return False
    img, im = got
    c.drawImage(img, x, y, w, h)
    rec = {"im": im, "rect": (x, y, w, h), "m": tuple(c._currentMatrix), "veil": None, "art": image}
    if c._dd_bgs is None:
        c._dd_bgs = []
    c._dd_bgs.append(rec)
    return rec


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
        self.bg = _col(s.background)
        ecol = _col(s.effect_color)
        k = s.effect_strength
        self.fg = TextColor(_col(s.text), s.text_effect, ecol, box_shape=s.box_shape, strength=k)
        self.accent = TextColor(_col(s.accent), s.text_effect, ecol, box_shape=s.box_shape, strength=k)
        self.muted = TextColor(self.fg, s.text_effect, ecol, alpha=0.72, box_shape=s.box_shape, strength=k)
        self.bleed = proj.output.bleed_mm * mm
        self.album = None   # which loaded album this is (preview hit-testing)

    def veil(self, alpha=None):
        a = self.p.style.image_dim if alpha is None else alpha
        return Color(self.bg.red, self.bg.green, self.bg.blue, max(0.0, min(1.0, a)))


# ------------------------------------------------------------------ design elements
# Every piece of the design (a title, the track list, the QR code ...) is drawn inside
# element(c, ctx, name, x, y). Its ElementStyle (Style.elements) moves it, scales it about
# (x, y), and changes its font, colour, outline or visibility; and the canvas records the
# box it covered, so the preview can tell which element is under the mouse.

ELEMENT_LABELS = {
    "front.title": "Title", "front.artist": "Artist", "front.year": "Year", "front.bar": "Accent bar",
    "front.title_bar": "Title bar",
    "back.artist": "Artist", "back.title": "Title", "back.rule": "Divider line",
    "back.footer": "Footer (℗, catalogue, time)", "back.credits": "Album credits",
    "back.tracklist": "Track list",
    "notes.credits_head": "“CREDITS” heading", "notes.credits": "Credits",
    "notes.notes_head": "“NOTES” heading", "notes.notes": "Notes", "notes.placeholder": "Title",
    "bio.artist": "Artist", "bio.title": "Title", "bio.heading": "“ABOUT THE ARTIST” heading",
    "bio.text": "Biography", "bio.footer": "Footer (℗, catalogue, time)",
    "bio.sources": "Source lines", "bio.qr": "Samples QR code",
    "bio.bandcamp_qr": "Bandcamp QR code",
    "spine.text": "Spine text", "spine.catalog": "Spine catalogue number",
    "text_bar": "Text bar", "arc_top": "Bar behind title", "arc_bottom": "Bar behind artist",
    "title": "Title", "artist": "Artist", "ring": "Accent ring", "number": "Disc number",
    "subtitle": "Disc title", "tracks": "Track list",
    "page.heading": "Heading", "page.text": "Text",
    "tray_in.art": "Artwork", "tray_in.title": "Title",
}
SCOPE_LABELS = {
    "booklet_out": "Booklet outside", "booklet_in": "Booklet inside", "card_front": "Front card",
    "card_back": "Card back", "tray": "Tray card", "tray_back": "Tray card inside", "slim": "Slim insert",
    "disc": "Disc label",
}


def element_label(eid: str) -> tuple[str, str]:
    """('Track list', 'Tray card') for 'tray/back.tracklist'."""
    scope, _, name = eid.rpartition("/")
    base = scope.split(":")[0]
    where = f"Booklet page {base[9:]}" if base.startswith("booklet_p") else SCOPE_LABELS.get(base, base)
    if ":" in scope:
        where += {"left": ", left spine", "right": ", right spine"}.get(scope.split(":")[1], "")
    return ELEMENT_LABELS.get(name, name), where


class _El:
    """An element being drawn: its overrides, and the box it covers (page points)."""

    def __init__(self, eid: str, es: ElementStyle, ctx: "Ctx"):
        self.eid, self.es = eid, es
        self.box = None
        self.font_map = {}
        if es.font and es.font != ctx.p.style.font:
            new = fonts.family(es.font)
            self.font_map = dict(zip((ctx.reg, ctx.bold, ctx.ital, ctx.boldital), new))
        self.text_color = _col(es.color) if es.color else None
        self.effect = es.effect if es.effect in EFFECTS else ""
        self.effect_color = _col(es.effect_color) if es.effect_color else None
        self.box_shape = es.box_shape if es.box_shape in ("rounded", "square") else ""
        self.ring = None        # (x, y, inner, outer radius), page points, if it is a ring or part of one
        self.fx = None          # the patch effect its text asked for (see _draw_patch)
        self.fx_size = 0.0      # the largest such text, page points
        self.fx_boxes = []      # that text's boxes, page points
        self.fx_arcs = []       # and its curved bands (see Canvas._patch_text)
        self.has_text = False
        self.mark = 0           # where its drawing starts in the canvas's _code
        self.line_boxes = []    # boxes that go under all its text: (matrix, rect, radius, colour)

    def color(self, default):
        """The colour for a non-text part (a line, a ring): the element's own if it has one."""
        return self.text_color if self.text_color is not None else default

    def extend(self, x, y):
        b = self.box
        self.box = (x, y, x, y) if b is None else (min(b[0], x), min(b[1], y), max(b[2], x), max(b[3], y))


@contextmanager
def element(c: "Canvas", ctx: "Ctx", name: str, x: float, y: float):
    """Draw one design element (see above); (x, y) is where it scales from."""
    scope = getattr(c, "_dd_scope", "")
    eid = f"{scope}/{name}" if scope else name
    es = ctx.p.style.element(eid)
    el = _El(eid, es, ctx)
    parent_els = c._dd_els or []
    c._dd_els = parent_els + [el]
    c.saveState()
    el.mark = len(c._code)
    state = {k: c.__dict__[k] for k in c.STATE_ATTRIBUTES}
    state["_extgstate"] = c._extgstate.pushCopy()
    if c._dd_text is None:
        c._dd_text = {}
    panel = (scope, name.split(".")[0] if "." in name else "")
    try:
        if es.dx or es.dy:   # mm in the piece's frame -> the current coordinates
            fa, fb, fc, fd = (getattr(c, "_dd_frame", None) or (1, 0, 0, 1, 0, 0))[:4]
            px, py = fa * es.dx * mm + fc * es.dy * mm, fb * es.dx * mm + fd * es.dy * mm
            a, b, cc, d = c._currentMatrix[:4]
            det = a * d - b * cc or 1.0
            c.translate((d * px - cc * py) / det, (-b * px + a * py) / det)
        if es.scale and abs(es.scale - 1) > 1e-6:
            c.translate(x, y)
            c.scale(es.scale, es.scale)
            c.translate(-x, -y)
        yield el
    finally:
        if es.hidden:
            del c._code[el.mark:]          # drawn only to measure it: leave it out of the page
        c.restoreState()
        c._dd_els = parent_els
        if (el.fx or el.line_boxes) and not es.hidden:
            # behind all the element's text. With a wider margin it could reach the text drawn
            # before this element too, so then it goes under all the panel's text.
            at, now = el.mark, {k: c.__dict__[k] for k in c.STATE_ATTRIBUTES}
            if (es.effect_mx > 0 or es.effect_my > 0) and panel in c._dd_text:
                at, before = c._dd_text[panel]
                c.__dict__.update(before, _extgstate=before["_extgstate"].pushCopy())
            end = len(c._code)
            if el.fx:
                _draw_patch(c, el.fx, el.fx_size, el.fx_boxes, el.fx_arcs)
            for m, rect, radius, col in el.line_boxes:
                c._line_box(rect, radius, col, m)
            c.__dict__.update(now)
            patch = c._code[end:]
            del c._code[end:]
            c._code[at:at] = patch
            for other in parent_els:    # what starts after it has moved along
                if other.mark > at:
                    other.mark += len(patch)
            c._dd_text = {k: (i + len(patch) if i > at else i, st) for k, (i, st) in c._dd_text.items()}
        if el.has_text and not parent_els:
            c._dd_text.setdefault(panel, (el.mark, state))
        if parent_els and el.box:       # a nested element is part of its parent's box too
            for px, py in ((el.box[0], el.box[1]), (el.box[2], el.box[3])):
                parent_els[-1].extend(px, py)
        hits = getattr(c, "_dd_hits", None)
        if hits is not None and el.box:
            hits.append({"id": eid, "page": c.getPageNumber(), "box": el.box, "ring": el.ring,
                         "album": getattr(ctx, "album", None), "hidden": es.hidden,
                         "frame": tuple((getattr(c, "_dd_frame", None) or (1, 0, 0, 1, 0, 0))[:4])})
            if es.hidden:               # the preview shows where a hidden element would be
                c.saveState()
                c.setStrokeColor(Color(1, 0.3, 0.3, 0.8))
                c.setLineWidth(0.6)
                c.setDash(2, 2)
                c.setFillColor(Color(1, 0.3, 0.3, 0.12))
                bx0, by0, bx1, by1 = el.box
                ia, ib, ic, id_, ie, if_ = c._currentMatrix
                det = ia * id_ - ib * ic or 1.0

                def inv(px, py):
                    px, py = px - ie, py - if_
                    return (id_ * px - ic * py) / det, (-ib * px + ia * py) / det
                pts = [inv(bx0, by0), inv(bx1, by0), inv(bx1, by1), inv(bx0, by1)]
                path = c.beginPath()
                path.moveTo(*pts[0])
                for pt in pts[1:]:
                    path.lineTo(*pt)
                path.close()
                c.drawPath(path, stroke=1, fill=1)
                c.restoreState()


# ------------------------------------------------------------------ track list

@dataclass
class _Item:
    kind: str           # header | track | more (the rest of a long title) | credit
    text: str = ""
    num: str = ""
    dur: str = ""
    artist: str = ""
    gap: float = 1.0    # line height, x the normal one (extra room goes above the line)


def _track_layout(c: Canvas, ctx: Ctx) -> TrackLayout:
    """The track list layout chosen for the piece being drawn."""
    return ctx.p.style.track_layout(getattr(c, "_dd_scope", ""))


def _num_indent(num_w, s):
    """How far the titles start from the left of the column."""
    return num_w + s * 0.55 if num_w else 0


def _tracklist_items(ctx: Ctx, discs: list[Disc], with_credits: bool,
                     headers: bool = True, tl: TrackLayout | None = None) -> list[_Item]:
    items = []
    tl = tl or TrackLayout()
    multi = len(ctx.p.discs) > 1 and headers
    for d in discs:
        if multi:
            head = f"Disc {d.number}" + (f" · {d.title}" if d.title else "")
            if ctx.p.style.show_durations and d.total_seconds:
                head += f"  ({fmt_time(d.total_seconds)})"
            items.append(_Item("header", head, gap=tl.spacing))
        for t in d.tracks:
            items.append(_Item("track", t.title or "Untitled", f"{t.number}." if tl.numbers else "",
                               fmt_time(t.duration) if (t.duration and ctx.p.style.show_durations) else "",
                               t.artist, tl.spacing))
            if with_credits and t.credits:
                items.append(_Item("credit", t.credits))
            if with_credits and t.samples:
                items.append(_Item("credit", "Samples " + "; ".join(t.samples)))
    return items


def _item_h(it: _Item, s: float) -> float:
    return {"header": s * 1.75, "track": s * 1.32, "more": s * 1.15, "credit": s * 1.12}[it.kind] * it.gap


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
                and (nxt is None or nxt.kind not in ("credit", "more"))):
            cols.append(cur)
            cur, acc = [], 0.0
    cols.append(cur)
    return [c for c in cols if c] or [[]]


def draw_tracklist(c: Canvas, ctx: Ctx, discs, x, y_top, w, h, max_size=10.5,
                   min_size=4.5, with_credits=True, headers=True):
    """Draw the track list inside the box (points), shrinking / splitting to fit. A list still
    too long has its credit lines shortened, then left out, rather than lose tracks."""
    tl = _track_layout(c, ctx)
    base = _tracklist_items(ctx, discs, with_credits, headers, tl)
    if not base:
        return
    gutter = 5 * mm
    if tl.size:
        max_size, min_size = tl.size, min(min_size, tl.size)

    def layout(s, ncols, most=3):
        """The items with credit lines wrapped to the column (at most *most* lines each), and
        in columns the user asked for, long titles too."""
        col_w = (w - gutter * (ncols - 1)) / ncols
        indent = _num_indent(max([stringWidth(i.num, ctx.reg, s) for i in base if i.kind == "track"] or [0]), s)
        fs = s * 0.76
        out = []
        for it in base:
            if it.kind == "track" and tl.columns:
                lines = simpleSplit(it.text, ctx.reg, s, max(10, title_room(s, ncols))) or [it.text]
                if len(lines) > 1:
                    out += [replace(it, text=lines[0], artist="")] + [_Item("more", ln) for ln in lines[1:]]
                    out[-1].artist = it.artist
                    continue
            if it.kind != "credit":
                out.append(it)
                continue
            if not most:
                continue
            lines = simpleSplit(it.text, ctx.ital, fs, max(10, col_w - indent)) or [it.text]
            if len(lines) > most:
                lines = lines[:most - 1] + [ellipsize(" ".join(lines[most - 1:]), ctx.ital, fs, col_w - indent)]
            out += [_Item("credit", ln) for ln in lines]
        return out

    def fits(s, ncols, most=3):
        cols = _split_columns(layout(s, ncols, most), s, ncols)
        return max(sum(_item_h(i, s) for i in col) for col in cols) <= h

    def title_room(s, ncols):
        tracks = [i for i in base if i.kind == "track"]
        num_w = max([stringWidth(i.num, ctx.reg, s) for i in tracks] or [0])
        dur_w = max([stringWidth(i.dur, ctx.reg, s) for i in tracks] or [0])
        return (w - gutter * (ncols - 1)) / ncols - _num_indent(num_w, s) - (dur_w + s * 0.8 if dur_w else 0)

    def titles_fit(s, ncols, wrapped=0.25):
        """No title is cut short at size *s*, and wrapping them adds few lines (*wrapped*: per track)."""
        room, over, n = title_room(s, ncols), 0, 0
        for it in base:
            if it.kind == "track":
                n += 1
                if stringWidth(it.text, ctx.reg, s) > room:
                    over += len(simpleSplit(it.text, ctx.reg, s, max(10, room))) - 1
                    if any(stringWidth(word, ctx.reg, s) > room for word in it.text.split()):
                        return False
        return over <= max(2, n * wrapped)

    sizes = [max_size - 0.25 * k for k in range(int((max_size - min_size) / 0.25) + 1)]
    one = next((s for s in sizes if fits(s, 1) and (not tl.columns or titles_fit(s, 1))), None) \
        if tl.columns in (0, 1) else None
    two = next((s for s in sizes if s <= 9.5 and fits(s, 2)), None) if w > 60 * mm and not tl.columns else None
    if one is not None and (two is None or one >= 7 or one + 1.5 > two):
        plan = (one, 1, 3)
    elif two is not None:
        plan = (two, 2, 3)
    else:
        n = tl.columns or (2 if w > 60 * mm else 1)
        plan = next(((s, n, 3) for share in (0.25, 9) for s in sizes
                     if tl.columns and titles_fit(s, n, share) and fits(s, n)), None) or \
            next(((s, n, 3) for s in reversed(sizes) if tl.columns and fits(s, n)), None) or \
            next(((s, n, most) for most in (2, 1, 0) for s in sizes if s >= min(5, max_size) and fits(s, n, most)),
                 None) or \
            next(((s, n, 0) for s in [min_size - 0.25 * k for k in range(int((min_size - 2) / 0.25) + 1)]
                  if fits(s, n, 0)), (min_size, n, 0))
    s, ncols, most = plan
    items = layout(s, ncols, most)
    cols = _split_columns(items, s, ncols)
    col_w = (w - gutter * (ncols - 1)) / ncols
    num_w = max(stringWidth(i.num, ctx.reg, s) for i in items if i.kind == "track") if any(
        i.kind == "track" for i in items) else 0
    dur_w = max([stringWidth(i.dur, ctx.reg, s) for i in items if i.dur] or [0])

    if tl.align == "middle":
        used = max(sum(_item_h(i, s) for i in col) for col in cols)
        y_top -= max(0, (h - used) / 2)

    for ci, col in enumerate(cols):
        _draw_track_column(c, ctx, col, x + ci * (col_w + gutter), y_top, col_w, h, s, num_w, dur_w)


def _draw_track_column(c: Canvas, ctx: Ctx, col, cx, y_top, col_w, h, s, num_w, dur_w):
    """One column of the track list at size *s*. num_w, dur_w: the widest number and length."""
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
        elif it.kind in ("track", "more"):
            y -= ih
            base = y + s * 0.3
            c.setFillColor(ctx.accent)
            c.setFont(ctx.reg, s)
            c.drawRightString(cx + num_w, base, it.num)
            c.setFillColor(ctx.fg)
            tx = cx + _num_indent(num_w, s)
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
            tx = cx + _num_indent(num_w, s)
            c.drawString(tx, y + s * 0.3, ellipsize(it.text, ctx.ital, fs, col_w - (tx - cx)))


SPILL_SIZE = 8.0     # the booklet's track list goes on to the right page rather than print smaller


def booklet_tracks(ctx: Ctx, discs, w, h_left, h_right, tl: TrackLayout | None = None):
    """Lay the track list out for the booklet's inside: one full-width column on the left page,
    going on to the right page when it doesn't fit at a readable size. Credits and samples are
    wrapped in full; only a list too long for both pages has them shortened, or as a last resort left out.
    Returns (size, left items, right items, number width, length width)."""
    tl = tl or TrackLayout()
    base = _tracklist_items(ctx, discs, ctx.p.style.show_track_credits, tl=tl)
    if not base:
        return 0, [], [], 0, 0

    def widths(s):
        return (max([stringWidth(i.num, ctx.reg, s) for i in base if i.kind == "track"] or [0]),
                max([stringWidth(i.dur, ctx.reg, s) for i in base if i.dur] or [0]))

    def groups(s, most=None):
        """The items by track, so a page never ends between a track and its credits."""
        num_w, _ = widths(s)
        fs, cw = s * 0.76, w - _num_indent(num_w, s)
        out, head = [], []
        for it in base:
            if it.kind == "header":
                head = [it]
            elif it.kind == "track":
                out.append(head + [it])
                head = []
            elif most != 0:
                lines = simpleSplit(it.text, ctx.ital, fs, cw) or [it.text]
                if most and len(lines) > most:
                    lines = lines[:most - 1] + [ellipsize(" ".join(lines[most - 1:]), ctx.ital, fs, cw)]
                out[-1] += [_Item("credit", ln) for ln in lines]
        return out + ([head] if head else [])

    def titles_fit(s):
        num_w, dur_w = widths(s)
        avail = w - _num_indent(num_w, s) - (dur_w + s * 0.8 if dur_w else 0)
        return all(stringWidth(i.text, ctx.reg, s)
                   + (stringWidth("  ", ctx.reg, s) + stringWidth(i.artist, ctx.ital, s * 0.88) if i.artist else 0)
                   <= avail for i in base if i.kind == "track")

    def split(s, most=None):
        """(left, right, whether it all fits)"""
        left, right, used, over = [], [], 0.0, 0.0
        for g in groups(s, most):
            gh = sum(_item_h(i, s) for i in g)
            if not right and used + gh <= h_left:
                left += g
                used += gh
            else:
                right += g
                over += gh
        return left, right, over <= h_right

    big = tl.size or 10.5
    keep = min(SPILL_SIZE, big)
    sizes = [big - 0.25 * k for k in range(int(max(0, big - 4.5) / 0.25) + 1)]     # down to 4.5
    good = [s for s in sizes if s < keep or titles_fit(s)]
    plan = next(((s, None) for s in good if s >= keep and not split(s)[1]), None) or \
        next(((s, None) for s in good if split(s)[2]), None) or \
        next(((s, n) for n in (6, 4, 3, 2, 1) for s in sizes if s >= 5 and split(s, n)[2]), None) or \
        next(((s, 0) for s in sizes + [4.25, 4.0, 3.75] if split(s, 0)[2]), (3.5, 0))   # titles only
    left, right, _ = split(*plan)
    return (plan[0], left, right, *widths(plan[0]))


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
    rec = draw_image_cover(c, image, bx, by, bw, bh)
    if rec:
        rec["veil"] = ctx.veil(dim)
        c.setFillColor(rec["veil"])
        c.rect(bx, by, bw, bh, stroke=0, fill=1)


# ------------------------------------------------------------------ patch effects
# frosted: a box of blurred art, tinted with the effect colour
# blur:    the art blurred behind the text, fading out at the edges
# scrim:   a soft-edged shade of the effect colour
# Each is one image (page coordinates, PATCH_RES pixels per mm) with a soft mask.

PATCH_RES = 10.0         # pixels per mm
# At strength k (0..1, Style.effect_strength; 0.5 is the default look):
FROST_TINT = 0.9         # x k: the effect colour's share of a frosted box
SCRIM_ALPHA = 1.24       # x k: a scrim's strength at its middle (at most 1)
BLUR_MM = {"frosted": 4.0, "blur": 5.2}   # x k: blur radius, mm


def _affine_to(m, rect, im_size, x0, y1, res):
    """PIL AFFINE data taking a patch pixel (i, j) (patch top-left at page (x0, y1), res
    px/pt) to a pixel of an image drawn into rect (x, y, w, h) under the matrix m."""
    a, b, cc, d, e, f = m
    det = a * d - b * cc or 1.0
    x, y, w, h = rect
    iw, ih = im_size

    def uv(i, j):
        px, py = x0 + i / res - e, y1 - j / res - f
        lx, ly = (d * px - cc * py) / det, (-b * px + a * py) / det
        return (lx - x) * iw / w, (y + h - ly) * ih / h
    u0, v0 = uv(0, 0)
    u1, v1 = uv(1, 0)
    u2, v2 = uv(0, 1)
    return (u1 - u0, u2 - u0, u0, v1 - v0, v2 - v0, v0)


def _art_under(c: Canvas, x0, y1, size, res, blur_px):
    """The page's art (with its veil) under a patch, blurred: (RGB image, coverage L)."""
    W, H = size
    rgb = Image.new("RGB", size, (0, 0, 0))
    cov = Image.new("L", size, 0)
    for rec in c._dd_bgs or []:
        data = _affine_to(rec["m"], rec["rect"], rec["im"].size, x0, y1, res)
        part = rec["im"].transform(size, Image.AFFINE, data, Image.BILINEAR, fillcolor=(0, 0, 0))
        mask = Image.new("L", rec["im"].size, 255).transform(size, Image.AFFINE, data, Image.BILINEAR)
        if mask.getbbox() is None:
            continue
        v = rec.get("veil")
        if v is not None and v.alpha > 0:
            shade = Image.new("RGB", size, tuple(round(ch * 255) for ch in (v.red, v.green, v.blue)))
            part = Image.blend(part, shade, v.alpha)
        rgb.paste(part, (0, 0), mask)
        cov.paste(255, (0, 0), mask)
    if cov.getbbox() is None:
        return None, cov
    # blur premultiplied by coverage, then divide it back out, so the art's own
    # edge doesn't smear black into the patch
    k = ImageFilter.GaussianBlur(blur_px)
    pm = ImageChops.multiply(rgb, Image.merge("RGB", (cov,) * 3)).filter(k)
    cb = cov.filter(k)
    bands = [ImageMath.lambda_eval(lambda a: a["p"] * 255.0 / (a["c"] + 0.5),
                                   p=band.convert("F"), c=cb.convert("F")).convert("L")
             for band in pm.split()]
    return Image.merge("RGB", bands), cov


def _arc_ext(a0, a1, r, th, pad, mx, square):
    """How much further than its text (from a0 to a1) a band of thickness th goes at each
    end, radians, with the extra side margin mx. Round caps pad the ends by th / 2 themselves."""
    ext = max(0.0, pad + mx) if square else max(-th / 2, mx)
    return min(max(ext / r, -(a1 - a0) / 2), math.pi - (a1 - a0) / 2)


def _draw_patch(c: Canvas, fx, size, boxes, arcs):
    """Draw a frosted, blur or scrim patch (fx = (effect, colour, square corners, strength,
    extra margins (sides, top and bottom) in page points, text is turned 90 degrees))
    behind text of the given size (page points) covering boxes (x0, y0, x1, y1) and
    curved bands (cx, cy, radius, thickness, a0, a1): all in page points."""
    effect, ecol, square, k, (mx, my), turned = fx
    if not boxes and not arcs or k <= 0:
        return
    ecol = ecol or Color(0, 0, 0)
    pad = size * {"frosted": BOX_PAD, "blur": 0.9, "scrim": 1.1}[effect]
    feather = 0 if effect == "frosted" else pad * 0.55
    if boxes:
        bx0, by0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
        bx1, by1 = max(b[2] for b in boxes), max(b[3] for b in boxes)
        # frosted: the same padding as the box effect
        px, py = (pad, pad * 0.6) if effect == "frosted" else (pad * 0.45, pad * 0.45)
        ex, ey = (my, mx) if turned else (mx, my)
        px, py = max(0.0, px + ex), max(0.0, py + ey)
        bx0, bx1, by0, by1 = bx0 - px, bx1 + px, by0 - py, by1 + py
    pts = [(bx0, by0), (bx1, by1)] if boxes else []
    bands = []      # the arcs with their padding: thicker, and longer at the ends
    for cx, cy, r, th, a0, a1 in arcs:
        th = min(th + max(0.0, (pad * 1.2 if effect == "frosted" else pad * 0.9) + 2 * my), 2 * r)
        ext = _arc_ext(a0, a1, r, th, pad, mx, square)
        bands.append((cx, cy, r, th, a0 - ext, a1 + ext))
        cap = 0.0 if square else th / 2 / r
        for i in range(65):
            t = a0 - ext - cap + (a1 - a0 + 2 * (ext + cap)) * i / 64
            for rr in (r - th / 2, r + th / 2):
                pts.append((cx + rr * math.cos(t), cy + rr * math.sin(t)))
    edge = feather * 1.6 + 1
    X0, X1 = min(q[0] for q in pts) - edge, max(q[0] for q in pts) + edge
    Y0, Y1 = min(q[1] for q in pts) - edge, max(q[1] for q in pts) + edge
    res = PATCH_RES / mm
    W, H = max(1, round((X1 - X0) * res)), max(1, round((Y1 - Y0) * res))
    X1, Y0 = X0 + W / res, Y1 - H / res

    # the shape, drawn 3x and shrunk so a frosted box's edge is smooth
    ss = 3
    mask = Image.new("L", (W * ss, H * ss), 0)
    dr = ImageDraw.Draw(mask)
    to = lambda px, py: ((px - X0) * res * ss, (Y1 - py) * res * ss)
    if boxes:
        (ux0, uy0), (ux1, uy1) = to(bx0, by1), to(bx1, by0)
        radius = 0 if (square and effect == "frosted") else min(pad * 0.9 * res * ss, (uy1 - uy0) / 2)
        dr.rounded_rectangle((ux0, uy0, ux1, uy1), radius=radius, fill=255)
    for cx, cy, r, th, lo, hi in bands:
        ux, uy = to(cx, cy)
        ro, w_px = (r + th / 2) * res * ss, th * res * ss
        dr.arc((ux - ro, uy - ro, ux + ro, uy + ro), -math.degrees(hi), -math.degrees(lo),
               fill=255, width=max(1, round(w_px)))
        if not square:   # round ends
            for t in (lo, hi):
                ex, ey = to(cx + r * math.cos(t), cy + r * math.sin(t))
                dr.ellipse((ex - w_px / 2, ey - w_px / 2, ex + w_px / 2, ey + w_px / 2), fill=255)
    mask = mask.resize((W, H), Image.LANCZOS)
    if feather:
        mask = mask.filter(ImageFilter.GaussianBlur(feather * res * 0.6))

    tint = tuple(round(ch * 255) for ch in (ecol.red, ecol.green, ecol.blue))
    if effect == "scrim":
        rgb = Image.new("RGB", (W, H), tint)
        alpha = mask.point(lambda v: round(v * min(1.0, SCRIM_ALPHA * k)))
    else:
        art, cov = _art_under(c, X0, Y1, (W, H), res, BLUR_MM[effect] * k * PATCH_RES)
        if effect == "blur":
            if art is None:
                return   # nothing under it to blur
            rgb, alpha = art, ImageChops.multiply(mask, cov)
        else:   # frosted: tint over the blurred art, or just the tint where there's none
            t = min(1.0, FROST_TINT * k)
            if art is None:
                rgb = Image.new("RGB", (W, H), tint)
                alpha = mask.point(lambda v: round(v * t))
            else:
                # out = tint * t + art * cov * (1 - t), over alpha t + cov * (1 - t)
                cov_f = cov.point(lambda v: round(v * (1 - t)))
                a_out = cov_f.point(lambda v: round(255 * t + v))
                art_share = ImageMath.lambda_eval(lambda a: a["cf"] * 255.0 / (a["ao"] + 0.01),
                                                  cf=cov_f.convert("F"), ao=a_out.convert("F"))
                mixed = Image.composite(art, Image.new("RGB", (W, H), tint), art_share.convert("L"))
                rgb, alpha = mixed, ImageChops.multiply(mask, a_out)
    if alpha.getbbox() is None:
        return
    im = rgb.convert("RGBA")
    im.putalpha(alpha)
    c.saveState()
    c._to_page()
    c.drawImage(ImageReader(im), X0, Y0, X1 - X0, Y1 - Y0, mask="auto")
    c.restoreState()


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

def _full_width_bar(c: Canvas, el: _El, x, bx, bw, y0, y1, color):
    """The bar behind a title: always from bx to bx + bw, so moving or resizing its element
    (which scales from x) only changes its height and how high it sits."""
    k = el.es.scale or 1
    x0 = x + (bx - el.es.dx * mm - x) / k
    c.setFillColor(el.color(color))
    c.rect(x0, y0, bw / k, y1 - y0, stroke=0, fill=1)
    c.dd_box(x0, y0, bw / k, y1 - y0)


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
    scope = getattr(c, "_dd_scope", "")
    bar_id = f"{scope}/front.title_bar" if scope else "front.title_bar"
    bar = p.style.title_bar and not p.style.element(bar_id).hidden
    if p.style.title_on_front and not bar:      # the bar does the fade's job
        bgc = ctx.bg
        rgb = (int(bgc.red * 255), int(bgc.green * 255), int(bgc.blue * 255))
        fade = (rgb, min(0.88, p.style.image_dim + 0.4), (34 * mm + (y - by)) / bh, 0)
    has_img = bool(p.images.front) and draw_image_cover(c, art(p, "front"), bx, by, bw, bh, fade=fade)
    m = 8 * mm
    if not has_img:
        # typographic cover
        with element(c, ctx, "front.bar", x + m, y + h - m) as el:
            c.setFillColor(el.color(ctx.accent))
            c.rect(x + m, y + h - m - 1.2 * mm, 18 * mm, 1.2 * mm, stroke=0, fill=1)
            c.dd_box(x + m, y + h - m - 1.2 * mm, 18 * mm, 1.2 * mm)
        tw = w - 2 * m
        artist = (p.artist or "").upper()
        s = fit_size(artist, ctx.bold, 15, tw)
        with element(c, ctx, "front.artist", x + m, y + h - m - 9 * mm):
            c.setFillColor(ctx.fg)
            c.setFont(ctx.bold, s)
            c.drawString(x + m, y + h - m - 9 * mm, artist)
        title_lines = simpleSplit(p.title or "Untitled", ctx.bold, 30, tw)
        ts = 30
        while len(title_lines) > 3 and ts > 14:
            ts -= 1
            title_lines = simpleSplit(p.title or "Untitled", ctx.bold, ts, tw)
        with element(c, ctx, "front.title", x + m, y + m + 4 * mm):
            c.setFillColor(ctx.accent)
            c.setFont(ctx.bold, ts)
            ty = y + m + (len(title_lines) - 1) * ts * 1.08 + 4 * mm
            for ln in title_lines:
                c.drawString(x + m, ty, ln)
                ty -= ts * 1.08
        if p.year:
            with element(c, ctx, "front.year", x + w - m, y + h - m - 9 * mm):
                c.setFillColor(ctx.muted)
                c.setFont(ctx.reg, 8)
                c.drawRightString(x + w - m, y + h - m - 9 * mm, p.year)
        return
    if p.style.title_on_front:
        tw = w - 2 * m
        ts = fit_size(p.title, ctx.bold, 20, tw, 9)
        as_ = fit_size(p.artist, ctx.reg, 11, tw, 7)
        if p.style.title_bar:
            y0 = (y + m - as_ * 0.22 if p.artist else y + m + 6 * mm - ts * 0.22) - 3 * mm
            y1 = (y + m + 6 * mm + ts * 0.76 if p.title else y + m + as_ * 0.76) + 3 * mm
            with element(c, ctx, "front.title_bar", x, (y0 + y1) / 2) as el:
                _full_width_bar(c, el, x, bx, bw, y0, y1, _col(p.style.title_bar_color or p.style.background))
        with element(c, ctx, "front.title", x + m, y + m + 6 * mm):
            c.setFillColor(ctx.fg)
            c.setFont(ctx.bold, ts)
            c.drawString(x + m, y + m + 6 * mm, p.title)
        with element(c, ctx, "front.artist", x + m, y + m):
            c.setFillColor(ctx.accent)
            c.setFont(ctx.reg, as_)
            c.drawString(x + m, y + m, p.artist)


def panel_back_info(c: Canvas, ctx: Ctx, x, y, w, h, image="", tracklist=True,
                    credits=False, header=True, edges=(True, True, True, True), spill=None, details=None):
    """A back-of-case style panel: header, track list, footer. details: credits and samples
    under each track (None: as the style says, unless the album's *credits* are here). spill (the height free on the
    facing page): lay the tracks out over both pages, and return what goes on that one,
    for panel_credits."""
    p = ctx.p
    if details is None:
        details = p.style.show_track_credits and not credits
    m = 7 * mm
    _art_background(c, ctx, image, x, y, w, h, edges, max(p.style.image_dim, 0.55))
    top = y + h - m
    if header:
        s = fit_size(p.artist, ctx.bold, 12, w - 2 * m)
        with element(c, ctx, "back.artist", x + m, top - s):
            c.setFillColor(ctx.accent)
            c.setFont(ctx.bold, s)
            c.drawString(x + m, top - s, p.artist)
        top -= s * 1.25
        ts = fit_size(p.title, ctx.reg, 10, w - 2 * m)
        with element(c, ctx, "back.title", x + m, top - ts):
            c.setFillColor(ctx.fg)
            c.setFont(ctx.reg, ts)
            c.drawString(x + m, top - ts, p.title)
        top -= ts * 1.3 + 2.5 * mm
        with element(c, ctx, "back.rule", x + m, top) as el:
            c.setStrokeColor(el.color(ctx.accent))
            c.setLineWidth(0.6)
            c.line(x + m, top, x + w - m, top)
            c.dd_box(x + m, top - 1, w - 2 * m, 2)
        top -= 3 * mm
    footer = _footer_line(p)
    bottom = y + m
    if footer:
        fs = fit_size(footer, ctx.reg, 6.5, w - 2 * m, 4)
        with element(c, ctx, "back.footer", x + m, bottom):
            c.setFillColor(ctx.muted)
            c.setFont(ctx.reg, fs)
            c.drawString(x + m, bottom, footer)
        bottom += fs * 2
    if credits and p.credits:
        ch = min((top - bottom) * 0.3, 22 * mm)
        with element(c, ctx, "back.credits", x + m, bottom + ch):
            draw_paragraphs(c, ctx, p.credits, x + m, bottom + ch, w - 2 * m, ch,
                            max_size=6.5, min_size=4.5, color=ctx.muted, leading=1.25)
        bottom += ch + 2 * mm
    tl = _track_layout(c, ctx)
    if tracklist and spill is not None and tl.columns < 2:      # columns of its own: all on this page
        size, left, right, num_w, dur_w = booklet_tracks(ctx, p.discs, w - 2 * m, top - bottom, spill, tl)
        if left:
            down = 0
            if tl.align == "middle" and not right:
                down = max(0, top - bottom - sum(_item_h(i, size) for i in left)) / 2
            with element(c, ctx, "back.tracklist", x + m, top):
                _draw_track_column(c, ctx, left, x + m, top - down, w - 2 * m, top - bottom, size, num_w, dur_w)
        return (size, right, num_w, dur_w) if right else None
    if tracklist:
        with element(c, ctx, "back.tracklist", x + m, top):
            draw_tracklist(c, ctx, p.discs, x + m, top, w - 2 * m, top - bottom,
                           with_credits=details)


SPILL_M = 7 * mm        # the right page's margin when tracks go on there: the left page's


def _credits_height(ctx: Ctx, w, size) -> tuple[float, float]:
    """(credits, notes) heights on the booklet's right page at text size *size*, headings included."""
    def need(lines):
        n = sum(len(simpleSplit(ln, ctx.reg, size, w)) if ln.strip() else 1 for ln in lines)
        return n * size * 1.35 + 9 * 1.8 + 5 * mm if n else 0.0
    return need(ctx.p.credits), need(ctx.p.notes.splitlines())


def spill_height(ctx: Ctx, w, h) -> float:
    """How much of the booklet's right page the track list may take, leaving room for the
    credits and notes: at a comfortable size if they're short, else at least legibly."""
    tw, avail = w - 2 * SPILL_M, h - 2 * SPILL_M
    need = sum(_credits_height(ctx, tw, 7))
    if need > avail * 0.5:
        need = min(avail * 0.85, max(avail * 0.5, sum(_credits_height(ctx, tw, 4.75))))
    return avail - need


def panel_credits(c: Canvas, ctx: Ctx, x, y, w, h, image="", edges=(False, True, True, True), tracks=None):
    """Booklet panel with album credits and liner notes, under the rest of the track list
    if it goes on here (*tracks*, from panel_back_info)."""
    p = ctx.p
    m = SPILL_M if tracks else 9 * mm
    _art_background(c, ctx, image, x, y, w, h, edges, max(p.style.image_dim, 0.6))
    top = y + h - m
    if tracks:
        size, items, num_w, dur_w = tracks
        used = sum(_item_h(i, size) for i in items)
        with element(c, ctx, "back.tracklist", x + m, top):
            _draw_track_column(c, ctx, items, x + m, top, w - 2 * m, top - (y + m), size, num_w, dur_w)
        top -= used + 5 * mm
    lines_avail = top - (y + m)
    if p.credits:
        with element(c, ctx, "notes.credits_head", x + m, top - 9):
            c.setFillColor(ctx.accent)
            c.setFont(ctx.bold, 9)
            c.drawString(x + m, top - 9, "CREDITS")
        top -= 9 * 1.8
        room = lines_avail * (0.55 if p.notes else 1.0) - 16
        if tracks and p.notes:      # less room: what the credits need at the largest size both fit at
            fit = next((s for s in (8 - 0.25 * k for k in range(15))
                        if sum(_credits_height(ctx, w - 2 * m, s)) <= lines_avail), 4.5)
            room = _credits_height(ctx, w - 2 * m, fit)[0] - 9 * 1.8 - 5 * mm + 0.1
        with element(c, ctx, "notes.credits", x + m, top):
            used = draw_paragraphs(c, ctx, p.credits, x + m, top, w - 2 * m,
                                   room, max_size=8, min_size=4.5, leading=1.35)
        top -= used + 5 * mm
    if p.notes:
        with element(c, ctx, "notes.notes_head", x + m, top - 9):
            c.setFillColor(ctx.accent)
            c.setFont(ctx.bold, 9)
            c.drawString(x + m, top - 9, "NOTES")
        top -= 9 * 1.8
        with element(c, ctx, "notes.notes", x + m, top):
            draw_paragraphs(c, ctx, p.notes.splitlines(), x + m, top, w - 2 * m, top - (y + m),
                            max_size=8, min_size=4.5, leading=1.35)
    if not p.credits and not p.notes and not tracks:
        with element(c, ctx, "notes.placeholder", x + w / 2, y + h / 2):
            c.setFillColor(ctx.muted)
            c.setFont(ctx.ital, 9)
            c.drawCentredString(x + w / 2, y + h / 2, p.title or "")


def _sources_block(c: Canvas, ctx: Ctx, sources: list[str], x, y_bottom, w) -> float:
    """Attribution lines (e.g. Wikipedia's licence), small and centred, upwards from
    *y_bottom*. Returns the height used."""
    fs = 5.0
    lines = [ln for src in sources if src.strip() for ln in simpleSplit(src, ctx.reg, fs, w)]
    c.setFillColor(ctx.muted)
    c.setFont(ctx.reg, fs)
    for k, ln in enumerate(reversed(lines)):
        c.drawCentredString(x + w / 2, y_bottom + k * fs * 1.3, ln)
    return len(lines) * fs * 1.3


QR_MM = 15.0    # the samples QR code, white quiet zone included: scans from a booklet at arm's length


def draw_qr(c: Canvas, url: str, x, y, size):
    """A QR code for *url* in a white square (x, y, size: points), readable on any background."""
    from reportlab.graphics import renderPDF
    from reportlab.graphics.barcode.qr import QrCodeWidget
    from reportlab.graphics.shapes import Drawing
    c.saveState()
    c.setFillColor(Color(1, 1, 1))
    c.roundRect(x, y, size, size, size * 0.06, stroke=0, fill=1)
    pad = size * 0.08       # with the code's own 1-module border: the quiet zone
    widget = QrCodeWidget(url, barLevel="M", barBorder=1)
    x0, y0, x1, y1 = widget.getBounds()
    inner = size - 2 * pad
    d = Drawing(inner, inner, transform=[inner / (x1 - x0), 0, 0, inner / (y1 - y0), 0, 0])
    widget.barFillColor = Color(0, 0, 0)
    d.add(widget)
    renderPDF.draw(d, c, x + pad, y + pad)
    c.restoreState()


def _back_bottom(c: Canvas, ctx: Ctx, x, y, w, m) -> float:
    """The foot of the booklet's back: footer line, source lines and, at the right, the samples
    QR code. Returns the height used above y + m."""
    p = ctx.p
    codes = [(name, url.strip(), label) for name, url, on, label in (
        ("bio.bandcamp_qr", p.bandcamp_url, p.style.bandcamp_qr, "BANDCAMP"),
        ("bio.qr", p.samples_url, p.style.samples_qr, "SAMPLES")) if on and url.strip()]
    q = QR_MM * mm
    gap = 3 * mm
    codes_w = len(codes) * q + (len(codes) - 1) * gap
    tx, tw = x + m, w - 2 * m - ((codes_w + 4 * mm) if codes else 0)   # text keeps clear of the codes
    used = 0.0
    footer = _footer_line(p)
    if footer:
        fs = fit_size(footer, ctx.reg, 6, tw, 4)
        with element(c, ctx, "bio.footer", tx + tw / 2, y + m):
            c.setFillColor(ctx.muted)
            c.setFont(ctx.reg, fs)
            c.drawCentredString(tx + tw / 2, y + m, footer)
        used += 8
    if p.sources:
        with element(c, ctx, "bio.sources", tx + tw / 2, y + m + used):
            used += _sources_block(c, ctx, p.sources, tx, y + m + used, tw)
    qx, qy = x + w - m - codes_w, y + m - 2
    for name, url, label in codes:   # left to right, ending at the margin
        with element(c, ctx, name, qx + q / 2, qy):
            draw_qr(c, url, qx, qy, q)
            c.dd_box(qx, qy, q, q)
            c.setFillColor(ctx.accent)
            c.setFont(ctx.bold, 5.5)
            c.drawCentredString(qx + q / 2, qy + q + 2.2, label)
        qx += q + gap
    if codes:
        used = max(used, q + 2.2 + 5.5)
    return used


def panel_booklet_back(c: Canvas, ctx: Ctx, x, y, w, h):
    """Outside back of the booklet (left half of the outside spread)."""
    p = ctx.p
    bio = p.bio.strip() if p.style.show_bio else ""
    _art_background(c, ctx, art(p, "inside", "back"), x, y, w, h,
                    (True, True, False, True), max(p.style.image_dim, 0.62 if bio else 0.4))
    m = 9 * mm
    if bio:
        _booklet_bio(c, ctx, bio, x, y, w, h, m)
        return
    s = fit_size(p.artist, ctx.bold, 11, w - 2 * m)
    with element(c, ctx, "bio.artist", x + w / 2, y + h / 2 + 2 * mm):
        c.setFillColor(ctx.fg)
        c.setFont(ctx.bold, s)
        c.drawCentredString(x + w / 2, y + h / 2 + 2 * mm, p.artist)
    s = fit_size(p.title, ctx.reg, 9, w - 2 * m)
    with element(c, ctx, "bio.title", x + w / 2, y + h / 2 - 3 * mm):
        c.setFillColor(ctx.accent)
        c.setFont(ctx.reg, s)
        c.drawCentredString(x + w / 2, y + h / 2 - 3 * mm, p.title)
    _back_bottom(c, ctx, x, y, w, m)


def _booklet_bio(c: Canvas, ctx: Ctx, bio: str, x, y, w, h, m):
    """The booklet's back with 'About the artist' text above the footer, sources and QR code."""
    top = y + h - m
    with element(c, ctx, "bio.heading", x + m, top - 9):
        c.setFillColor(ctx.accent)
        c.setFont(ctx.bold, 9)
        c.drawString(x + m, top - 9, "ABOUT THE ARTIST")
    top -= 9 * 1.8
    bottom = y + m + _back_bottom(c, ctx, x, y, w, m) + 3 * mm
    paras = [ln.strip() for ln in bio.splitlines() if ln.strip()]
    lines = [ln for k, para in enumerate(paras) for ln in ([para, ""] if k < len(paras) - 1 else [para])]
    with element(c, ctx, "bio.text", x + m, top):
        draw_paragraphs(c, ctx, lines, x + m, top, w - 2 * m, top - bottom,
                        max_size=8, min_size=4.5, leading=1.35)


def _spine(c: Canvas, ctx: Ctx, x, y, w, h, angle, side=""):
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
    scope = getattr(c, "_dd_scope", "")
    if side:
        c._dd_scope = f"{scope}:{side}"
    try:
        with element(c, ctx, "spine.text", 0, 0):
            c.setFillColor(ctx.fg)
            c.setFont(ctx.bold, s)
            c.drawCentredString(0, -s * 0.35, text)
        if p.catalog:
            with element(c, ctx, "spine.catalog", h / 2 - 3 * mm, 0):
                c.setFillColor(ctx.accent)
                c.setFont(ctx.reg, 5.5)
                c.drawRightString(h / 2 - 3 * mm, -2, p.catalog)
    finally:
        c._dd_scope = scope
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
    scope: str = ""               # design elements' id prefix (see element())


def piece_front_single(ctx):
    def draw(c):
        panel_front(c, ctx, 0, 0, FRONT_W * mm, FRONT_H * mm)
    return Piece("standard_front", f"Front card: {_album_name(ctx.p)}", FRONT_W, FRONT_H, draw,
                 scope="card_front")


def piece_single_back(ctx):
    """Back of the single front card: seen through the lid when the case is open."""
    def draw(c):
        p = ctx.p
        _fill_bg(c, ctx, FRONT_W * mm, FRONT_H * mm)
        panel_back_info(c, ctx, 0, 0, FRONT_W * mm, FRONT_H * mm, image=art(p, "inside"),
                        tracklist=True, credits=bool(p.credits))
    return Piece("standard_front", f"Card back: {_album_name(ctx.p)}", FRONT_W, FRONT_H, draw, side2=True,
                 scope="card_back")


def _album_name(p: Project) -> str:
    return " - ".join(x for x in (p.artist, p.title) if x) or "Untitled"


def piece_booklet_outside(ctx):
    def draw(c):
        _fill_bg(c, ctx, 2 * FRONT_W * mm, FRONT_H * mm)
        panel_booklet_back(c, ctx, 0, 0, FRONT_W * mm, FRONT_H * mm)
        panel_front(c, ctx, FRONT_W * mm, 0, FRONT_W * mm, FRONT_H * mm,
                    bleed_edges=(False, True, True, True))
    return Piece("standard_front", "Standard case booklet - OUTSIDE (240 × 120 mm, fold in half)",
                 2 * FRONT_W, FRONT_H, draw, folds=(FRONT_W,), scope="booklet_out",
                 note="Print the INSIDE page on the back: auto duplex = flip on short edge; manual duplex = see Duplex test.")


def piece_booklet_inside(ctx):
    def draw(c):
        p = ctx.p
        _fill_bg(c, ctx, 2 * FRONT_W * mm, FRONT_H * mm)
        tracks = panel_back_info(c, ctx, 0, 0, FRONT_W * mm, FRONT_H * mm, tracklist=True,
                                 edges=(True, True, False, True),
                                 spill=spill_height(ctx, FRONT_W * mm, FRONT_H * mm))
        panel_credits(c, ctx, FRONT_W * mm, 0, FRONT_W * mm, FRONT_H * mm,
                      image=art(p, "inside"), tracks=tracks)
    return Piece("standard_front", "Standard case booklet - INSIDE (print on the back of the OUTSIDE page)",
                 2 * FRONT_W, FRONT_H, draw, folds=(FRONT_W,), side2=True,
                 scope="booklet_in")


# Longer booklets: every sheet is folded once and makes four pages, the sheets one inside the
# other. Pages 1 to 3 and the last are as in the four-page booklet; those between are the
# project's own (Project.booklet).

def booklet_length(p: Project) -> int:
    """The booklet's number of pages (0: the project has none)."""
    o = p.output
    return p.booklet_pages if "standard_front" in o.pieces and o.standard_front != "single" else 0


PAGE_M = 9 * mm


def _page_text_room(pg, w, h) -> tuple[float, float]:
    return w - 2 * PAGE_M, h - 2 * PAGE_M - (11 * 1.9 if pg.heading.strip() else 0)


def page_text_fits(p: Project, pg) -> bool:
    """An added page's text fits at the smallest size it may shrink to."""
    w, h = _page_text_room(pg, FRONT_W * mm, FRONT_H * mm)
    reg = Ctx(p).reg
    lines = sum(len(simpleSplit(ln, reg, 5.0, w)) if ln.strip() else 1 for ln in pg.text.strip().splitlines())
    return lines * 5.0 * 1.35 <= h


def panel_page(c: Canvas, ctx: Ctx, pg, x, y, w, h, edges):
    """An added booklet page: its picture over all of it, darkened only if there's text on it."""
    heading, text = pg.heading.strip(), pg.text.strip()
    _art_background(c, ctx, Art(pg.image, tuple(pg.crop)), x, y, w, h, edges,
                    max(ctx.p.style.image_dim, 0.6) if heading or text else 0)
    top = y + h - PAGE_M
    tw, room = _page_text_room(pg, w, h)
    if heading:
        s = fit_size(heading, ctx.bold, 11, tw)
        with element(c, ctx, "page.heading", x + PAGE_M, top - 11):
            c.setFillColor(ctx.accent)
            c.setFont(ctx.bold, s)
            c.drawString(x + PAGE_M, top - 11, heading)
        top -= 11 * 1.9
    if text:
        with element(c, ctx, "page.text", x + PAGE_M, top):
            draw_paragraphs(c, ctx, text.splitlines(), x + PAGE_M, top, tw, room, max_size=9, min_size=5,
                            leading=1.35)


def _inside_tracks(c: Canvas, ctx: Ctx):
    """Page 2, the track list; returns the tracks that go on on page 3."""
    return panel_back_info(c, ctx, 0, 0, FRONT_W * mm, FRONT_H * mm, tracklist=True,
                           edges=(True, True, False, True), spill=spill_height(ctx, FRONT_W * mm, FRONT_H * mm))


def _booklet_page(c: Canvas, ctx: Ctx, n: int):
    """Page *n* on its half of a sheet: even pages are on the left, odd ones on the right."""
    p, b, left = ctx.p, ctx.bleed, n % 2 == 0
    w, h = FRONT_W * mm, FRONT_H * mm
    x, edges = (0, (True, True, False, True)) if left else (w, (False, True, True, True))
    last = booklet_length(p)
    c.saveState()
    path = c.beginPath()
    path.rect(-b if left else w, -b, w + b, h + 2 * b)
    c.clipPath(path, stroke=0, fill=0)
    c._dd_scope = "booklet_out" if n in (1, last) else "booklet_in" if n <= 3 else f"booklet_p{n}"
    if n == 1:
        panel_front(c, ctx, x, 0, w, h, bleed_edges=edges)
    elif n == last:
        panel_booklet_back(c, ctx, x, 0, w, h)
    elif n == 2:
        _inside_tracks(c, ctx)
    elif n == 3:        # page 2 is on another sheet: lay it out to see what goes on here
        scratch = Canvas(io.BytesIO())
        scratch._dd_scope = c._dd_scope
        panel_credits(c, ctx, x, 0, w, h, image=art(p, "inside"), tracks=_inside_tracks(scratch, ctx))
    else:
        panel_page(c, ctx, p.booklet_page(n), x, 0, w, h, edges)
    c.restoreState()


def piece_booklet_pages(ctx, left: int, right: int, side2=False):
    """Two pages side by side: as they are read, or as they share a sheet."""
    def draw(c):
        _fill_bg(c, ctx, 2 * FRONT_W * mm, FRONT_H * mm)
        _booklet_page(c, ctx, left)
        _booklet_page(c, ctx, right)
    return Piece("standard_front", f"Booklet pages {left} and {right} (240 × 120 mm, fold in half)",
                 2 * FRONT_W, FRONT_H, draw, folds=(FRONT_W,), side2=side2,
                 note="" if side2 else "Print the next page on the back. Fold the sheets together, lowest pages outside.")


def booklet_sheets(ctx) -> list[Piece]:
    """The booklet as it prints: each sheet's outside, then its inside."""
    n = booklet_length(ctx.p)
    if n <= 4:
        return [piece_booklet_outside(ctx), piece_booklet_inside(ctx)]
    return [pc for k in range(0, n // 2, 2) for pc in (
        piece_booklet_pages(ctx, n - k, 1 + k), piece_booklet_pages(ctx, 2 + k, n - 1 - k, side2=True))]


def piece_tray(ctx):
    def draw(c):
        p = ctx.p
        W, H, S = TRAY_W * mm, TRAY_H * mm, TRAY_SPINE * mm
        _fill_bg(c, ctx, W, H)
        panel_back_info(c, ctx, S, 0, W - 2 * S, H, image=art(p, "back"),
                        credits=p.style.tray_credits and bool(p.credits), details=p.style.tray_track_credits,
                        edges=(False, True, False, True))
        _spine(c, ctx, 0, 0, S, H, 90, "left")
        _spine(c, ctx, W - S, 0, S, H, -90, "right")
        # no lines at the folds: the score marks them, and crop marks show them otherwise
    return Piece("standard_tray",
                 f"Tray card (151 × 118 mm, fold the 6.5 mm spines): {_album_name(ctx.p)}",
                 TRAY_W, TRAY_H, draw, folds=(TRAY_SPINE, TRAY_W - TRAY_SPINE), scope="tray")


def piece_tray_back(ctx):
    """The inside of the tray card: under the disc, seen through a clear tray and a clear
    or printed disc. Art over the whole card (spines too: they show at the tray's edges)."""
    def draw(c):
        p = ctx.p
        W, H, b = TRAY_W * mm, TRAY_H * mm, ctx.bleed
        _fill_bg(c, ctx, W, H)
        img = art(p, "tray_inside", "inside", "front")
        with element(c, ctx, "tray_in.art", 0, 0):
            if img:
                draw_image_cover(c, img, -b, -b, W + 2 * b, H + 2 * b)
            c.dd_box(-b, -b, W + 2 * b, H + 2 * b)
        if not img:                     # no art: the title, small, in the middle of the tray
            name = _album_name(p)
            s = fit_size(name, ctx.bold, 12, W - 2 * TRAY_SPINE * mm - 16 * mm)
            with element(c, ctx, "tray_in.title", W / 2, H / 2) as el:
                c.setFillColor(el.color(ctx.fg))
                c.setFont(ctx.bold, s)
                c.drawCentredString(W / 2, H / 2 - s / 3, name)
                c.dd_box(W / 2 - stringWidth(name, ctx.bold, s) / 2, H / 2 - s / 2,
                         stringWidth(name, ctx.bold, s), s)
    return Piece("standard_tray", f"Tray card inside: {_album_name(ctx.p)}", TRAY_W, TRAY_H, draw,
                 side2=True, scope="tray_back")


def piece_slim(ctx):
    def draw(c):
        p = ctx.p
        _fill_bg(c, ctx, SLIM_W * mm, SLIM_H * mm)
        panel_back_info(c, ctx, 0, 0, FRONT_W * mm, FRONT_H * mm, image=art(p, "back"),
                        credits=bool(p.credits), edges=(True, True, False, True))
        panel_front(c, ctx, FRONT_W * mm, 0, FRONT_W * mm, FRONT_H * mm,
                    bleed_edges=(False, True, True, True))
    return Piece("slim", f"Slim case insert (240 × 120 mm), back | front, fold in half: {_album_name(ctx.p)}",
                 SLIM_W, SLIM_H, draw, folds=(FRONT_W,), scope="slim",
                 note="Fold so the front faces out; the back panel shows through the clear tray.")


def insert_pieces(ctx: Ctx, keys: list[str]) -> list[Piece]:
    """Booklet, tray card and slim insert. (Single front cards are laid out
    separately by layout_cards, two albums to a sheet.)"""
    out = []
    p = ctx.p
    if "standard_front" in keys and p.output.standard_front != "single":
        out += booklet_sheets(ctx)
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
    c._dd_scope, c._dd_frame = piece.scope, c._currentMatrix
    c._dd_text = {}
    try:
        piece.draw(c)
    finally:
        c._dd_scope, c._dd_frame = "", None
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
    text = f"{label} · Print & Cut: black square at top-left on the mat"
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
        names = " + ".join(_short_title(pc) for pc in group)
        c._dd_page_label = names
        if any(pc.side2 for pc in group):
            c._dd_page_side, c._dd_page_flip = "back", "short"
        elif booklet:
            c._dd_page_side, c._dd_page_flip = "front", "short"
        if not any(pc.side2 for pc in group):
            _cut_page(c, W, H, names)
        c.showPage()
        i += len(group)


def _short_title(pc: Piece) -> str:
    t = pc.title.split(" (")[0].split(":")[0]
    return {"Standard case booklet - OUTSIDE": "Booklet outside",
            "Standard case booklet - INSIDE": "Booklet inside"}.get(t, t)


def layout_sheets(c: Canvas, items: list[tuple["Ctx", Piece, Piece | None]], paper=""):
    """Single front cards, tray cards and slim inserts packed onto as few sheets as fit,
    in order: as many as fit stacked on a page (portrait if they fit across it, else
    landscape). Pieces with a back (a card's track list) get a back page after their
    sheet, each back mirrored behind its front for turning the sheet over left-right."""
    if not items:
        return
    out = items[0][0].p.output
    pw, ph = PAPER.get(paper or out.paper, PAPER["letter"])
    cut = getattr(c, "_dd_cut", False)
    crop = out.crop_marks and not cut
    bleed = out.bleed_mm
    margin = 15.0 if cut else bleed + 9          # registration marks / room for crop marks
    tight = max(2 * bleed, 2.0)                   # bleeds just meeting

    def gap(a: Piece, b: Piece) -> float:
        # the same width can share the cut lines (and crop marks); otherwise leave room
        return tight if cut or abs(a.w - b.w) < 0.01 else 2 * margin

    def fits(group, W, H):
        hs = sum(pc.h for _, pc, _ in group) + sum(gap(a[1], b[1]) for a, b in zip(group, group[1:]))
        return max(pc.w for _, pc, _ in group) + 2 * margin <= W and hs + 2 * margin <= H - (0 if cut else 6)

    pages, i = [], 0
    while i < len(items):
        group = [items[i]]
        size = (pw, ph) if fits(group, pw, ph) else (ph, pw)
        while i + len(group) < len(items) and fits(group + [items[i + len(group)]], *size):
            group.append(items[i + len(group)])
        pages.append((group, size))
        i += len(group)

    for group, (W, H) in pages:
        total = sum(pc.h for _, pc, _ in group) + sum(gap(a[1], b[1]) for a, b in zip(group, group[1:]))
        y = (H + total) / 2
        spots = []
        for k, (cx, pc, back) in enumerate(group):
            y -= pc.h
            x = (W - pc.w) / 2
            if cut:
                x = _clear_of_marks(x, y, pc, W, H, bleed)
            spots.append((cx, pc, back, x, y))
            if k + 1 < len(group):
                y -= gap(pc, group[k + 1][1])
        names = " + ".join(_short_title(pc) + (f" ({_album_name(cx.p)})" if len({id(g[0]) for g in group}) > 1
                                                 else "") for cx, pc, _ in group)
        c.setPageSize((W * mm, H * mm))
        for k, (cx, pc, back, x, yy) in enumerate(spots):
            above = k == 0 or gap(spots[k - 1][1], pc) > tight
            below = k == len(spots) - 1 or gap(pc, spots[k + 1][1]) > tight
            _draw_piece_at(c, cx, pc, x * mm, yy * mm, crop, top=above, bottom=below)
            mark = bleed + (7.5 if crop else 1)
            if above:
                _caption(c, (x + 8) * mm, (yy + pc.h + mark - 2.5) * mm, pc.title)
        backs = [s for s in spots if s[2] is not None]
        flip = "long" if W <= H else "short"    # turned over left-right
        if backs:
            _caption(c, 20 * mm, 8 * mm, f"Next page is the back of this sheet: print it on the back "
                                         f"(auto duplex = flip on {flip} edge; manual = see the card duplex test).")
        c._dd_page_label = names
        if backs:
            c._dd_page_side, c._dd_page_flip = "front", flip
        _cut_page(c, W, H, names)
        c.showPage()
        if backs:
            c.setPageSize((W * mm, H * mm))
            if out.card_back_rotate_180:
                _rotate_page(c, W, H)
            for cx, pc, back, x, yy in backs:
                bx = W - x - back.w       # behind its front once the sheet is turned over left-right
                _draw_piece_at(c, cx, back, bx * mm, yy * mm, crop)
            _caption(c, 20 * mm, (H - 8) * mm, "Back of the previous sheet: print it on the other side.")
            c._dd_page_side, c._dd_page_flip = "back", flip
            many = len({id(s[0]) for s in backs}) > 1
            c._dd_page_label = "Back of the sheet: " + " + ".join(
                _short_title(back) + (f" ({_album_name(cx.p)})" if many else "") for cx, _pc, back, *_ in backs)
            c.showPage()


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
    effect, ecol = c._effect()
    start = math.pi / 2 + total / 2 if top else -math.pi / 2 - total / 2
    if effect in PATCH_EFFECTS:
        mid = radius + size * 0.24 if top else radius - size * 0.24   # the letters' middle
        a0, a1 = (start - total, start) if top else (start, start + total)
        c._patch_text(effect, ecol, size, arc=(cx, cy, mid, size * 0.98, a0, a1))
    if effect == "box":   # one band along the arc, under the letters
        pad = size * BOX_PAD
        mid = radius + size * 0.24 if top else radius - size * 0.24   # the letters' middle
        c.saveState()
        c.setStrokeColor(ecol)
        mx, my = (v / c._page_scale() for v in c._effect_margins())
        th = min(size * 0.98 + max(0.0, pad * 1.2 + 2 * my), 2 * mid)
        c.setLineWidth(th)
        square = c._box_square()
        c.setLineCap(0 if square else 1)
        ext = _arc_ext(0, total, mid, th, pad, mx, square)
        a0, a1 = (start - total - ext, start + ext) if top else (start - ext, start + total + ext)
        arc = c.beginPath()
        arc.arc(cx - mid, cy - mid, cx + mid, cy + mid, math.degrees(a0), math.degrees(a1 - a0))
        c.drawPath(arc, stroke=1, fill=0)
        c.restoreState()
    passes = ["outline", "fill"] if effect == "outline" else ["fill"]
    c.no_effect = True
    try:
        for pas in passes:   # every outline first, so none covers a neighbouring letter
            ang = start
            for ch, w in zip(text, widths):
                half = w / 2 / radius
                a = ang - half if top else ang + half
                px, py = cx + radius * math.cos(a), cy + radius * math.sin(a)
                c.saveState()
                c.translate(px, py)
                c.rotate(math.degrees(a) - 90 if top else math.degrees(a) + 90)
                if pas == "outline":
                    c.setStrokeColor(ecol)
                    c.setLineWidth(size * OUTLINE_W)
                    c.setLineJoin(1)
                    c._segments(-stringWidth(ch, font, size) / 2, 0, fonts.runs(ch, font), size, mode=1)
                else:
                    c.drawCentredString(0, 0, ch)
                c.restoreState()
                ang = ang - 2 * half if top else ang + 2 * half
    finally:
        c.no_effect = False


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
    img = art(p, "disc", "front")
    if img:         # as bright as on the cover: no darkening
        draw_image_cover(c, img, cx - Rb, cy - Rb, 2 * Rb, 2 * Rb)
    scope, frame = getattr(c, "_dd_scope", ""), getattr(c, "_dd_frame", None)
    c._dd_scope, c._dd_frame = "disc", c._currentMatrix
    c._dd_text = {}
    try:
        _disc_elements(c, ctx, disc, cx, cy, R, r_hole)
    finally:
        c._dd_scope, c._dd_frame = scope, frame
    c.restoreState()


def _rounded_arc(c: Canvas, cx, cy, r0, r1, at, sweep, corner):
    """The path of a ring segment from r0 to r1, *sweep* degrees centred on *at*, its four
    corners rounded with radius *corner* (at most what fits). It never goes past the sweep."""
    half = math.radians(sweep) / 2
    s = math.sin(min(half, math.pi / 2))
    k = min(corner, (r1 - r0) / 2, r0 * s / (1 - s) if s < 1 else corner)
    out, inn = math.asin(k / (r1 - k)), math.asin(k / (r0 + k))     # how far in the corners' centres are
    mid = math.radians(at)
    pts = []

    def arc(x, y, r, a0, a1):
        n = max(2, int(abs(a1 - a0) / math.radians(1 if r > r0 / 2 else 6)))
        pts.extend((x + r * math.cos(a0 + (a1 - a0) * i / n), y + r * math.sin(a0 + (a1 - a0) * i / n))
                   for i in range(n + 1))

    def corner_at(radius, a):
        return cx + radius * math.cos(a), cy + radius * math.sin(a)
    q = math.pi / 2
    lo, hi = mid - half, mid + half
    arc(cx, cy, r1, lo + out, hi - out)
    arc(*corner_at(r1 - k, hi - out), k, hi - out, hi + q)
    arc(*corner_at(r0 + k, hi - inn), k, hi + q, hi - inn + 2 * q)
    arc(cx, cy, r0, hi - inn, lo + inn)
    arc(*corner_at(r0 + k, lo + inn), k, lo + inn - 2 * q, lo - q)
    arc(*corner_at(r1 - k, lo + out), k, lo - q, lo + out)
    path = c.beginPath()
    path.moveTo(*pts[0])
    for pt in pts[1:]:
        path.lineTo(*pt)
    path.close()
    return path


def _ring_arc(c: Canvas, el: _El, cx, cy, radius, width, at, sweep, color, corner=0.0):
    """A ring round (cx, cy), or *sweep* degrees of one centred on the angle *at* (90 = top)."""
    c.saveState()
    c.setStrokeColor(color)
    c.setLineWidth(width)
    c.setLineCap(0)
    if sweep >= 360:
        c.circle(cx, cy, radius, stroke=1, fill=0)
    elif corner > 0:
        c.setFillColor(color)
        c.drawPath(_rounded_arc(c, cx, cy, max(0.01, radius - width / 2), radius + width / 2, at, sweep, corner),
                   stroke=0, fill=1)
    else:
        path = c.beginPath()
        path.arc(cx - radius, cy - radius, cx + radius, cy + radius, at - sweep / 2, sweep)
        c.drawPath(path, stroke=1, fill=0)
    c.restoreState()
    r0, r1 = max(0.0, radius - width / 2), radius + width / 2
    n = max(2, int(sweep / 5))
    for i in range(n + 1):
        a = math.radians(at - sweep / 2 + sweep * i / n)
        for r in (r0, r1):
            c.dd_box(cx + r * math.cos(a), cy + r * math.sin(a), 0, 0)
    m = c._currentMatrix
    k = math.hypot(m[0], m[1])
    el.ring = (m[0] * cx + m[2] * cy + m[4], m[1] * cx + m[3] * cy + m[5], r0 * k, r1 * k)


def _disc_elements(c: Canvas, ctx: Ctx, disc: Disc, cx, cy, R, r_hole):
    p = ctx.p
    if p.style.disc_hub_ring:   # accent ring around the hub
        lw = max(0.1, p.style.disc_ring_mm) * mm
        rr = r_hole + 2.85 * mm + lw / 2        # a wider ring grows outwards
        with element(c, ctx, "ring", cx, cy) as el:
            _ring_arc(c, el, cx, cy, rr, lw, 90, 360, el.color(ctx.accent))

    multi = p.multi_disc
    if p.style.disc_text_curved:
        title, artist = p.title or "", (p.artist or "").upper()
        # how much further in than the usual 8.3 mm, short of the hub
        inset = min(max(p.style.disc_text_mm, 3.5) * mm, R - r_hole - 5 * mm) - 8.3 * mm
        rt, ra = R - 10 * mm - inset, R - 6 * mm - inset        # the lines' baselines
        if p.style.disc_bar:
            # both arcs lie on one circle, and each line runs along the middle of its arc
            mid, lw = R - 8.3 * mm - inset, max(0.5, p.style.disc_arc_mm) * mm
            col = _col(p.style.disc_bar_color or "#000000")

            def half_caps(text, font, size):        # _arc_text shrinks a long line to 150 degrees
                return size * min(1.0, math.radians(150) * mid / (stringWidth(text, font, size) or 1)) * 0.365
            rt, ra = mid - half_caps(title, ctx.bold, 13), mid + half_caps(artist, ctx.reg, 9.5)
            # two halves join into one ring, so there are no ends to round
            corner = 0 if min(p.style.disc_arc_top, p.style.disc_arc_bottom) >= 180 else p.style.disc_arc_radius * mm
            for name, at, deg in (("arc_top", 90, p.style.disc_arc_top), ("arc_bottom", 270, p.style.disc_arc_bottom)):
                deg = min(max(deg, 0.0), 180.0)
                if deg > 0:
                    with element(c, ctx, name, cx, cy) as el:
                        # a hair over at 180, so no seam shows where the two meet
                        _ring_arc(c, el, cx, cy, mid, lw, at, 180.4 if deg == 180 and not corner else deg,
                                  el.color(col), corner)
        with element(c, ctx, "title", cx, cy + rt):
            c.setFillColor(ctx.fg)
            _arc_text(c, title, ctx.bold, 13, cx, cy, rt, top=True)
        with element(c, ctx, "artist", cx, cy - ra):
            c.setFillColor(ctx.accent)
            _arc_text(c, artist, ctx.reg, 9.5, cx, cy, ra, top=False)
    else:
        # near the top of the disc, each line as wide as the disc is there
        ty, ay = cy + R - 14 * mm, cy + R - 19.5 * mm

        def room(top):
            return 1.84 * math.sqrt(max(0.0, R ** 2 - (top - cy) ** 2))
        ts = fit_size(p.title, ctx.bold, 13, room(ty + 13 * 0.76))
        as_ = fit_size(p.artist, ctx.reg, 9.5, room(ay + 9.5 * 0.76))
        if p.style.disc_bar and (p.title or p.artist):
            mid = ((ay - as_ * 0.22 if p.artist else ty - ts * 0.22)
                   + (ty + ts * 0.76 if p.title else ay + as_ * 0.76)) / 2      # the text's middle
            half = max(0.5, p.style.disc_bar_mm) / 2 * mm
            y0, y1 = mid - half, mid + half
            with element(c, ctx, "text_bar", cx, (y0 + y1) / 2) as el:
                _full_width_bar(c, el, cx, cx - R - 2 * mm, 2 * R + 4 * mm, y0, y1,
                                _col(p.style.disc_bar_color or "#000000"))
        with element(c, ctx, "title", cx, ty):
            c.setFillColor(ctx.fg)
            c.setFont(ctx.bold, ts)
            c.drawCentredString(cx, ty, p.title)
        with element(c, ctx, "artist", cx, ay):
            c.setFillColor(ctx.accent)
            c.setFont(ctx.reg, as_)
            c.drawCentredString(cx, ay, p.artist)

    if multi:   # disc number beside the hub (no year or running time on the label)
        with element(c, ctx, "number", cx - r_hole - 5 * mm, cy):
            c.setFillColor(ctx.fg)
            c.setFont(ctx.bold, 7)
            c.drawRightString(cx - r_hole - 5 * mm, cy - 2, f"DISC {disc.number}/{len(p.discs)}")
    if disc.title:
        with element(c, ctx, "subtitle", cx + r_hole + 5 * mm, cy):
            c.setFillColor(ctx.fg)
            c.setFont(ctx.ital, 7)
            c.drawString(cx + r_hole + 5 * mm, cy - 2,
                         ellipsize(disc.title, ctx.ital, 7, R - r_hole - 12 * mm))

    if p.style.disc_show_tracks and disc.tracks:
        top = cy - r_hole - 5 * mm
        h = 20 * mm if p.style.disc_text_curved else 30 * mm
        w = 66 * mm
        with element(c, ctx, "tracks", cx, top):
            draw_tracklist(c, ctx, [disc], cx - w / 2, top, w, h, max_size=6, min_size=3.5,
                           with_credits=False, headers=False)


def label_slots(ctxs: list[Ctx]) -> list[list[tuple[Ctx, Disc] | None]]:
    """Discs of every album in order, two per Avery sheet (None: left empty). The first goes
    at Output.label_position, so a sheet with one label used can be printed again; 0 starts
    at the top and repeats a lone last label so both are used."""
    slots = [(cx, d) for cx in ctxs for d in (cx.p.discs or [Disc()])]
    pos = ctxs[0].p.output.label_position
    if pos == 2:
        slots.insert(0, None)
    if len(slots) % 2:
        slots.append(slots[-1] if pos == 0 else None)
    return [slots[i:i + 2] for i in range(0, len(slots), 2)]


def layout_disc_labels(c: Canvas, ctxs, outline=False, copies=None):
    ctxs = ctxs if isinstance(ctxs, list) else [ctxs]
    out = ctxs[0].p.output
    pw, ph = PAPER["letter"]  # Avery 8692 is a US Letter sheet
    ox, oy = out.label_offset_x_mm, out.label_offset_y_mm
    for _ in range(max(1, out.label_copies if copies is None else copies)):
        for sheet in label_slots(ctxs):
            c.setPageSize((pw * mm, ph * mm))
            for label, (x, y_top) in zip(sheet, AVERY_CENTERS):
                cx, cy = (x + ox) * mm, (ph - y_top - oy) * mm
                if label:
                    draw_disc_label(c, *label, cx, cy)
                if outline:
                    _label_outline(c, cx, cy)
            c._dd_page_label = "Disc labels (Avery 8692)"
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
            multi = len(ctxs) > 1 or len(cx_.p.discs) > 1
            c._dd_page_label = "Disc" + (f" {disc.number}" if len(cx_.p.discs) > 1 else "") + \
                (f" ({_album_name(cx_.p)})" if multi else "")
            c.showPage()


@one_at_a_time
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


def disc_tone_lut(strength: float, response=DISC_RESPONSE) -> list[int]:
    """A 768-entry RGB table that pre-compensates the disc's response
    (DISC_RESPONSE): above DISC_TONE_KNEE the print is aimed at the design
    value itself; below it the aim eases down to the disc's floor, so the
    shadows keep their detail instead of all clipping to the floor.
    *strength* 0..1 blends from no change to the full correction."""
    strength = min(max(strength, 0.0), 1.0)
    lut = []
    for floor, gamma in response:
        k = DISC_TONE_KNEE
        p = k / (k - floor)               # slope 1 at the knee
        for v in range(256):
            aim = v if v >= k else floor + (k - floor) * (v / k) ** p
            x = 255 * max(0.0, (aim - floor) / (255 - floor)) ** (1 / gamma)
            lut.append(int(round(v + strength * (x - v))))
        lut[-1] = 255                     # unprinted stays unprinted
    return lut


def disc_preview_lut(strength: float, response) -> list[int]:
    """How a design comes out on the disc with this much tone correction, as a 768-entry RGB
    table for the screen. Full correction shows the design itself; less shows the lighter or
    darker print it gives. Relative to the disc's own darkest tone, which shows as black
    (on the disc that is a dark grey)."""
    sent = disc_tone_lut(strength, response)
    k, out = DISC_TONE_KNEE, []
    for ch, (floor, gamma) in enumerate(response):
        p = k / (k - floor)
        for v in range(256):
            y = floor + (255 - floor) * (sent[ch * 256 + v] / 255) ** gamma    # printed
            if y < k:       # undo the easing of the shadows (see disc_tone_lut)
                y = k * (max(0.0, y - floor) / (k - floor)) ** (1 / p)
            out.append(int(round(min(255.0, y))))
    return out


def simulate_disc(img, out):
    """A preview page of a printable disc (PIL RGB image) as the disc will look: its tone
    correction and surface applied inside the printed ring."""
    from PIL import Image, ImageDraw
    response = DISC_RESPONSES.get(out.disc_media)
    if response is None:
        return img
    outer, inner, ox, oy = disc_geometry(out)
    k = img.width / DISC_PAGE
    cx, cy = (DISC_PAGE / 2 + ox) * k, (DISC_PAGE / 2 + oy) * k
    mask = Image.new("L", img.size, 0)
    d = ImageDraw.Draw(mask)
    for dia, v in ((outer, 255), (inner, 0)):
        rad = dia / 2 * k
        d.ellipse((cx - rad, cy - rad, cx + rad, cy + rad), fill=v)
    img.paste(img.point(disc_preview_lut(out.disc_tone, response)), (0, 0), mask)
    return img


def _tone_corrected(pdf_bytes: bytes, out, strength: float, title: str, ring=None,
                    response=DISC_RESPONSE):
    """Rasterise each page and apply disc_tone_lut, as a new PDF of images.
    ring = (cx, cy, outer, inner) in points: paint only inside it, so JPEG
    ringing at the art's edge can't put faint ink on the rim or the hub."""
    import pypdfium2 as pdfium
    lut = disc_tone_lut(strength, response)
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


@one_at_a_time
def render_disc_pdf(projects, out, outlines=False, tone: float | None = None,
                    hits: list | None = None, pages: list | None = None, copies: int | None = None):
    """One 120 x 120 mm page per disc, to print in the disc tray. tone
    (0..1, default: the project's disc_tone) pre-compensates how the
    disc's surface prints (DISC_RESPONSES); the page is then sent as a 600 dpi image."""
    projs = _batch(projects)
    ctxs = [Ctx(p) for p in projs]
    for i, cx in enumerate(ctxs):
        cx.album = i
    title = "  +  ".join(_album_name(p) for p in projs) or "Printable disc"
    tone = projs[0].output.disc_tone if tone is None else tone
    response = DISC_RESPONSES.get(projs[0].output.disc_media)
    if response is None:   # a surface with no measured response: send the design as it is
        tone = 0
    target = io.BytesIO() if tone > 0 else out
    c = Canvas(target, pagesize=(DISC_PAGE * mm, DISC_PAGE * mm))
    c.setTitle(title)
    c.setAuthor("discdesign")
    if hits is not None:
        c._dd_hits = hits
    if pages is not None:
        c._dd_pages = pages
    layout_disc_prints(c, ctxs, outline=outlines, copies=copies)
    c.save()
    if tone > 0:
        outer, inner, ox, oy = disc_geometry(projs[0].output)
        cx, cy = _disc_centre(ox, oy)
        _tone_corrected(target.getvalue(), out, tone, title,
                        ring=(cx, cy, outer / 2 * mm, inner / 2 * mm), response=response)


@one_at_a_time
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


@one_at_a_time
def duplex_test(path_or_buf, paper="letter", cards=False, pages: list | None = None):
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
    c._dd_pages = pages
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
        c._dd_page_label = f"Duplex test side {side}"
        # turned over left-right: on the landscape booklet sheet that's the short edge
        c._dd_page_side, c._dd_page_flip = ("front", "back")[side - 1], "long" if cards else "short"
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


@one_at_a_time
def render_pdf(projects, out, pieces: list[str] | None = None, outlines=False, log: list | None = None,
               cut_marks: bool | None = None, hits: list | None = None, labels: list | None = None,
               pages: list | None = None):
    """Render the selected pieces for one album, or several printed together
    (single cards and disc labels then share sheets), to *out*. *log*, if
    given, collects where every front-side piece was placed (for cutting).
    cut_marks overrides the projects' registration-mark setting. *hits* collects the design
    elements drawn (see render_preview_pdf), *labels* what each page holds."""
    projs = _batch(projects)
    ctxs = [Ctx(p) for p in projs]
    for i, cx in enumerate(ctxs):
        cx.album = i
    o = projs[0].output
    keys = pieces if pieces is not None else o.pieces
    pw, ph = PAPER.get(o.paper, PAPER["letter"])
    c = Canvas(out, pagesize=(pw * mm, ph * mm))
    c.setTitle("  +  ".join(_album_name(p) for p in projs) or "CD inserts")
    c._dd_cut = o.cut_marks if cut_marks is None else cut_marks
    c._dd_log = log
    if hits is not None:
        c._dd_hits = hits
    if labels is not None:
        c._dd_labels = labels
    if pages is not None:
        c._dd_pages = pages
    c.setAuthor("discdesign")
    did = False
    single = "standard_front" in keys and o.standard_front == "single"
    booklets = [pc for cx in ctxs for pc in insert_pieces(cx, ["standard_front"])] \
        if "standard_front" in keys and not single else []
    if booklets:      # each side of the booklet on its own page, for two-sided printing
        layout_inserts(c, ctxs[0], booklets)
        did = True
    items = []        # the rest shares sheets where it fits, unless it has its own paper
    if single:
        items += [(cx, piece_front_single(cx), piece_single_back(cx) if o.single_back else None)
                  for cx in ctxs]
    trays = [(cx, piece_tray(cx), piece_tray_back(cx) if o.tray_back else None) for cx in ctxs] \
        if "standard_tray" in keys else []
    if trays and shares_sheets(o, keys):
        items, trays = items + trays, []
    if "slim" in keys:
        items += [(cx, piece_slim(cx), None) for cx in ctxs]
    for group, paper in ((items, o.paper), (trays, o.tray_paper)):
        if group:
            layout_sheets(c, group, paper)
            did = True
    if "disc_labels" in keys:
        layout_disc_labels(c, ctxs, outline=outlines)
        did = True
    if not did:
        c.drawString(72, 720, "Nothing selected to print.")
        c._dd_page_label = "Nothing selected"
        c.showPage()
    c.save()


# ------------------------------------------------------------------ print jobs
# What prints goes out as a job for each kind of media, each with its own printer and paper: the
# front (booklet, front card or slim insert), the tray card, Avery 8692 disc labels, and
# printable discs. "inserts" is the first two in one PDF, on the same sheets: what is cut out.
JOBS = {
    "front": "Booklet",
    "tray": "Tray Card",
    "labels": "Disc Labels",
    "discs": "Disc",
}
INSERT_PIECES = ("standard_front", "standard_tray", "slim")


def job_pieces(proj: Project, job: str) -> list[str]:
    """The pieces a job prints: the inserts that are switched on."""
    on = [k for k in proj.output.pieces if k in INSERT_PIECES]
    if job == "inserts":
        return on
    if job in ("front", "tray"):
        tray = [] if shares_sheets(proj.output, on) else [k for k in on if k == "standard_tray"]
        return tray if job == "tray" else [k for k in on if k not in tray]
    return ["disc_labels"] if job == "labels" else []


def shares_sheets(out, keys=None) -> bool:
    """The tray card prints with the single front card, sharing a sheet and its paper."""
    return out.share_sheets and out.standard_front == "single" and out.tray_paper in ("", out.paper) and \
        {"standard_front", "standard_tray"} <= set(out.pieces if keys is None else keys)


def job_name(proj: Project, job: str) -> str:
    if job == "inserts":
        return "Inserts"
    if job == "front":
        on = job_pieces(proj, job)
        name = "Slim Insert" if "slim" in on else "Front Card" if proj.output.standard_front == "single" else "Booklet"
        return f"{name} and Tray Card" if "standard_tray" in on else name
    return JOBS[job]


def front_page_count(proj: Project) -> int:
    """How many pages of the inserts PDF are the front job's: the tray card's follow them."""
    on = job_pieces(proj, "front")
    if not on:
        return 0
    if "standard_tray" in on:
        return 10 ** 6
    return booklet_length(proj) // 2 or (2 if "standard_front" in on and proj.output.single_back else 1)


def project_jobs(proj: Project) -> list[str]:
    """The jobs this project has: the inserts that are switched on, and its kind of disc."""
    return [j for j in ("front", "tray") if job_pieces(proj, j)] + \
        ["discs" if proj.output.disc_kind == "printed" else "labels"]


@one_at_a_time
def render_job(projects, job: str, out, hits: list | None = None, pages: list | None = None,
               preview: bool = False):
    """One print job as a PDF. *pages* collects each page's {"label", "side", "flip"}
    (side front/back and the edge to turn over for two-sided printing); *preview* draws
    the disc tray around printable discs and leaves out their tone correction."""
    projs = _batch(projects)
    if job == "discs":
        render_disc_pdf(projs, out, outlines=preview, tone=0 if preview else None, hits=hits, pages=pages,
                        copies=1 if preview else None)
        return
    keys = job_pieces(projs[0], job)
    # the preview outlines both label positions, so an empty one shows
    render_pdf(projs, out, pieces=keys, hits=hits, pages=pages, outlines=preview and job == "labels")


@one_at_a_time
def render_job_preview(projects, job: str, page: int, hits: list | None = None,
                       pages: list | None = None) -> bytes:
    """A job for the preview: *hits* keeps the elements of its page *page* (1-based),
    *pages* gets every page's description."""
    buf = io.BytesIO()
    all_hits: list = []
    render_job(projects, job, buf, hits=all_hits, pages=pages, preview=True)
    if hits is not None:
        hits[:] = [h for h in all_hits if h["page"] == page]
    return buf.getvalue()


@one_at_a_time
def render_preview_pdf(proj: Project, key: str, batch: list[Project] | None = None,
                       hits: list | None = None, album: int = 0) -> bytes:
    """One piece on a page just big enough for it, or a whole sheet for the
    sheet previews (for on-screen preview). batch = all loaded albums in order, *album*
    the index of *proj* among them. *hits*, if given, collects every design element drawn
    on the first page: {"id", "box": (x0, y0, x1, y1) in points, "album", "hidden"}."""
    batch = _batch(batch) if batch else [proj]
    buf = io.BytesIO()

    def canvas():
        c = Canvas(buf)
        if hits is not None:
            c._dd_hits = hits
        return c

    def ctx_of(p, i):
        cx = Ctx(p)
        cx.album = i
        return cx
    try:
        return _render_preview(proj, key, batch, buf, canvas, ctx_of, album)
    finally:
        if hits is not None:
            hits[:] = [h for h in hits if h["page"] == 1]


def _render_preview(proj, key, batch, buf, canvas, ctx_of, album):
    if key == "disc_print":
        c = canvas()
        layout_disc_prints(c, [ctx_of(proj, album)], outline=True, copies=1)    # this album's first disc
        c.save()
        return buf.getvalue()
    if key in ("disc_labels", "card_sheet", "card_back_sheet"):
        c = canvas()
        ctxs = [ctx_of(p, i) for i, p in enumerate(batch)]
        # the preview shows page 1: the first label sheet / card sheet
        if key == "disc_labels":
            layout_disc_labels(c, ctxs, outline=True, copies=1)
        else:
            layout_cards(c, ctxs, which=("front",) if key == "card_sheet" else ("back",))
        c.save()
        return buf.getvalue()
    ctx = ctx_of(proj, album)
    if key == "booklet_outside":
        pieces = [piece_booklet_outside(ctx)]
    elif key == "booklet_inside":
        pieces = [piece_booklet_inside(ctx)]
    elif key.startswith("booklet_"):
        n = int(key[8:])
        pieces = [piece_booklet_pages(ctx, n, n + 1)]
    elif key == "card_front":
        pieces = [piece_front_single(ctx)]
    elif key == "card_back":
        pieces = [piece_single_back(ctx)]
    elif key == "tray_back":
        pieces = [piece_tray_back(ctx)]
    else:
        pieces = insert_pieces(ctx, [key])
    c = canvas()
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
    """(key, label) pairs the GUI can preview and print: the pieces that are
    switched on, and the project's kind of disc."""
    o = proj.output
    keys = []
    if "standard_front" not in o.pieces:
        pass
    elif o.standard_front == "single":
        keys.append(("card_front", "Front card"))
        if o.single_back:
            keys.append(("card_back", "Card back"))
        if n_albums > 1:
            keys.append(("card_sheet", "Card sheet (both albums)"))
            if o.single_back:
                keys.append(("card_back_sheet", "Card back sheet (both albums)"))
    else:
        keys += [("booklet_outside", "Booklet outside"), ("booklet_inside", "Booklet inside")]
        keys += [(f"booklet_{n}", f"Pages {n}–{n + 1}") for n in range(4, booklet_length(proj), 2)]
    if "standard_tray" in o.pieces:
        keys.append(("standard_tray", "Tray card"))
        if o.tray_back:
            keys.append(("tray_back", "Tray card inside"))
    if "slim" in o.pieces:
        keys.append(("slim", "Slim insert"))
    if o.disc_kind == "printed":
        keys.append(("disc_print", "Disc"))
    else:
        keys.append(("disc_labels", "Disc labels (both albums)" if n_albums > 1 else "Disc labels"))
    return keys
