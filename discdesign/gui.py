"""GTK 4 + libadwaita editor with live preview.

File choosers go through Gtk.FileDialog, which uses the desktop's file chooser
portal: network locations (SMB, SFTP, NFS, WebDAV) and bookmarks from Files
work, including inside the Flatpak sandbox.
"""
from __future__ import annotations

import math
import sys
import threading
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Graphene", "1.0")
gi.require_version("Gsk", "4.0")
gi.require_version("Pango", "1.0")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Graphene, Gsk, Gtk, Pango  # noqa: E402

from . import __version__  # noqa: E402
from .fonts import GENERIC, families  # noqa: E402
from .model import BOOKLET_SIZES, CASES, Output, Disc, ElementStyle, Project, Style, Track, apply_case, fmt_time  # noqa: E402
from . import shortcuts  # noqa: E402
from .settings import (MACHINE_FIELDS, OWN_STYLE, AppSettings, delete_design, list_designs, load_design,  # noqa: E402
                       save_design)
from .render import (one_at_a_time, RENDER_LOCK, DISC_INNER_RANGE, DISC_MEDIA, DISC_OUTER_RANGE, DISC_TYPES, PIECES, apply_disc_type, disc_type_of, calibration_page,  # noqa: E402
                     disc_geometry, disc_test_page, duplex_test, element_label, preview_keys, simulate_disc,
                     render_disc_pdf, render_pdf, render_preview_pdf, render_job, render_job_preview,
                     INSERT_PIECES, JOBS, job_pieces, project_jobs, job_name, shares_sheets,
                     front_page_count, page_text_fits, art_frames, page_frame, crop_box, DISC_CHOICES, apply_disc_choice, disc_choice)
from .cropper import CropDialog  # noqa: E402
from .preferences import Preferences, accel_text  # noqa: E402
from .wizard import NewProjectWizard  # noqa: E402

APP_ID = "io.github.MooseOnTehLoose.discdesign"

# Disc tray job: the PPD page size and options of a Canon driverless queue
# (the TS702a's IPP media-col-database: 120 x 120 mm, source and type "disc").
DISC_PPD_SIZE = "120x120mm"
# High quality: Normal prints discs much too light and flat (see cli.DISC_LP_OPTIONS).
DISC_CUPS_OPTIONS = {"PageSize": DISC_PPD_SIZE, "InputSlot": "Disc", "MediaType": "Disc",
                     "cupsPrintQuality": "High"}
from .printing import DISC_OPTIONS  # noqa: E402

THEMES = {
    "Midnight": ("#101418", "#f2f2f2", "#e0a84a"),
    "Paper": ("#f6f3ec", "#1d1d1d", "#b0412e"),
    "Ocean": ("#0e2a3a", "#eaf6ff", "#5fd1c4"),
    "Mono": ("#ffffff", "#000000", "#000000"),
    "Neon": ("#120b1e", "#f5f0ff", "#ff4fa3"),
}
FRONT_MODES = [("booklet", "Folded booklet (2-sided)"), ("single", "Single card")]
PAPERS = [("letter", "US Letter"), ("a4", "A4")]
DISC_ROWS = [("", "Not Chosen")] + [(k, name) for k, name, _ in DISC_CHOICES] + [("custom", "Other Printable Disc")]
LABEL_POSITIONS = [(1, "1 (top)"), (2, "2 (bottom)"), (0, "Both")]
CUT_MATS = [("sticky", "Adhesive mat"), ("es", "Electrostatic (ES) mat")]
BURN_SPEEDS = [(0, "Drive's choice"), (4, "4×"), (8, "8×"), (16, "16×"), (24, "24×"), (40, "40×")]
BURN_GAPS = [(0.0, "No pause (as the files are)"), (2.0, "2-second pause")]
CREASE_MODES = [("emboss", "Embossing tool (needs the embossing mat)"), ("score", "Light blade score"),
                ("perforate", "Perforate"), ("off", "Off")]
IMAGE_SLOTS = [("front", "Front Cover", "Booklet front, slim front, and the disc label if no disc art"),
               ("back", "Back / Tray", "Tray card and slim-case back background"),
               ("inside", "Booklet Inside", "Background for the credits panel"),
               ("disc", "Disc Label", "Art for the Avery 8692 labels"),
               ("tray_inside", "Tray Card Inside", "Seen through a clear tray under the disc (else Booklet Inside, "
                                                   "then Front Cover)")]


def parse_time(text: str) -> float | None:
    """'3:21' -> 201.0; returns None if it isn't a time."""
    parts = text.strip().split(":")
    try:
        nums = [float(p) for p in parts if p != ""]
    except ValueError:
        return None
    if not nums or len(nums) > 3:
        return None
    total = 0.0
    for n in nums:
        total = total * 60 + n
    return total


def overview(proj: Project, long_edge: int, shape: float, page_size: list, hits: list):
    """Every piece of the project on one page, to see the settings they share: (bytes, width,
    height) RGB. *shape*: width / height of the space to fill. *hits* gets a box for each piece,
    its id "piece:<key>"."""
    from PIL import Image
    pieces = []
    for key, _ in preview_keys(proj):
        size: list = []
        raw, w, h = pdf_to_texture(render_preview_pdf(proj, key), max(500, long_edge // 2), size,
                                   adjust=(lambda im: simulate_disc(im, proj.output)) if key == "disc_print" else None)
        # a sheet of labels is far bigger than the rest: show it smaller
        k = min(1.0, 160 * MM / size[1])
        pieces.append((key, Image.frombytes("RGB", (w, h), raw), size[0] * k, size[1] * k))

    def rows(limit):
        out = [[]]
        for pc in pieces:
            if out[-1] and sum(x[2] for x in out[-1]) + pc[2] > limit + 0.1:
                out.append([])
            out[-1].append(pc)
        W = max(sum(x[2] for x in r) for r in out)
        return out, W, sum(max(x[3] for x in r) for r in out)
    widths = [sum(x[2] for x in pieces[i:j]) for i in range(len(pieces)) for j in range(i + 1, len(pieces) + 1)]
    layout, W, H = min((rows(v) for v in widths if v >= max(x[2] for x in pieces)),
                       key=lambda r: max(r[1] / shape, r[2]))      # the largest they can be shown
    k = long_edge / max(W, H)
    sheet = Image.new("RGB", (round(W * k), round(H * k)), (217, 217, 217))
    top = 0.0
    for row in layout:
        rh = max(x[3] for x in row)
        left = (W - sum(x[2] for x in row)) / 2
        for key, im, w, h in row:
            y = top + (rh - h) / 2
            sheet.paste(im.resize((max(1, round(w * k)), max(1, round(h * k))), Image.LANCZOS),
                        (round(left * k), round(y * k)))
            hits.append({"id": f"piece:{key}", "page": 1, "box": (left, H - y - h, left + w, H - y),
                         "album": 0, "hidden": False})
            left += w
        top += rh
    page_size[:] = [W, H]
    return sheet.tobytes(), sheet.width, sheet.height


@one_at_a_time
def pdf_to_texture(data: bytes, long_edge: int = 1800, page_size: list | None = None, index: int = 0,
                   adjust=None):
    """Rasterize a PDF page (the first by default); returns (bytes, width, height) RGB.
    *page_size*, if given, receives the page's (width, height) in points.
    *adjust*, if given, changes the image first."""
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(data)
    try:
        page = doc[max(0, min(index, len(doc) - 1))]
        w, h = page.get_size()
        img = page.render(scale=long_edge / max(w, h)).to_pil().convert("RGB")
    finally:
        doc.close()
    if adjust:
        img = adjust(img)
    if page_size is not None:
        page_size[:] = [w, h]
    return img.tobytes(), img.width, img.height


MM = 72 / 25.4      # points per millimetre


class PreviewCanvas(Gtk.Widget):
    """The rendered piece, fitted to the widget (and zoomed and panned), with the design
    elements on it outlined: the hovered one faintly, the selected one in the accent
    colour (moved while dragged)."""

    MAX_ZOOM = 8.0

    def __init__(self):
        super().__init__(hexpand=True, vexpand=True, focusable=True, overflow=Gtk.Overflow.HIDDEN)
        self.texture = None
        self.page = (1.0, 1.0)      # points
        self.hits: list[dict] = []
        self.selected = None        # element id
        self.selected_album = None
        self.hover = None           # the hit under the mouse
        self.drag = (0.0, 0.0)      # pixels the selection is being dragged by
        self.lines: list = []       # (kind, x0, y0, x1, y1) in points: cut and fold lines
        self.zoom = 1.0             # 1 = the whole page fits
        self.pan = (0.0, 0.0)       # pixels from centred

    def mapping(self):
        """(pixels per point, x offset, y offset) of the page in the widget."""
        if self.texture is None:
            return None
        W, H = self.get_width(), self.get_height()
        pw, ph = self.page
        k = min(W / pw, H / ph) * self.zoom
        return k, (W - pw * k) / 2 + self.pan[0], (H - ph * k) / 2 + self.pan[1]

    def _clamp_pan(self, k):
        """Keep the page in view: its edges can come in as far as the middle of the view
        (so zooming in on something at an edge keeps it under the mouse), no further."""
        if self.zoom <= 1.0:
            self.pan = (0.0, 0.0)
            return
        W, H = self.get_width(), self.get_height()
        mx = max(0.0, (self.page[0] * k - W) / 2) + W / 2
        my = max(0.0, (self.page[1] * k - H) / 2) + H / 2
        self.pan = (max(-mx, min(mx, self.pan[0])), max(-my, min(my, self.pan[1])))

    def zoom_at(self, factor, x=None, y=None):
        """Zoom by *factor* keeping the page point under (x, y) (default: the centre) still."""
        m = self.mapping()
        if m is None:
            return
        k, ox, oy = m
        x = self.get_width() / 2 if x is None else x
        y = self.get_height() / 2 if y is None else y
        u, v = (x - ox) / k, (y - oy) / k       # page point under the mouse
        self.zoom = max(1.0, min(self.MAX_ZOOM, self.zoom * factor))
        W, H = self.get_width(), self.get_height()
        k2 = min(W / self.page[0], H / self.page[1]) * self.zoom
        self.pan = (x - u * k2 - (W - self.page[0] * k2) / 2, y - v * k2 - (H - self.page[1] * k2) / 2)
        self._clamp_pan(k2)
        self.queue_draw()

    def reset_view(self):
        self.zoom, self.pan = 1.0, (0.0, 0.0)
        self.queue_draw()

    def pan_by(self, dx, dy, start):
        self.pan = (start[0] + dx, start[1] + dy)
        m = self.mapping()
        if m:
            self._clamp_pan(m[0])
        self.queue_draw()

    def pixels_needed(self) -> int:
        """The render's long edge, in pixels, that is sharp at the current zoom."""
        m = self.mapping()
        if m is None:
            return 1800
        return int(max(self.page) * m[0] * self.get_scale_factor())

    def to_page(self, x, y):
        k, ox, oy = self.mapping()
        return (x - ox) / k, self.page[1] - (y - oy) / k

    def box_rect(self, box, dx=0.0, dy=0.0):
        k, ox, oy = self.mapping()
        x0, y0, x1, y1 = box
        pad = 1.5
        return Graphene.Rect().init(ox + x0 * k - pad + dx, oy + (self.page[1] - y1) * k - pad + dy,
                                    (x1 - x0) * k + 2 * pad, (y1 - y0) * k + 2 * pad)

    def hit_at(self, x, y):
        """The smallest element under (x, y) widget pixels."""
        if self.mapping() is None:
            return None
        px, py = self.to_page(x, y)
        tol = 2.0
        under = [h for h in self.hits if h["box"][0] - tol <= px <= h["box"][2] + tol
                 and h["box"][1] - tol <= py <= h["box"][3] + tol
                 and (not h.get("ring") or h["ring"][2] - tol <= math.hypot(px - h["ring"][0], py - h["ring"][1])
                      <= h["ring"][3] + tol)]       # a ring: on it, not in the hole
        return min(under, key=lambda h: (h["box"][2] - h["box"][0]) * (h["box"][3] - h["box"][1]),
                   default=None)

    def do_snapshot(self, snap):
        m = self.mapping()
        if m is None:
            return
        k, ox, oy = m
        snap.push_clip(Graphene.Rect().init(0, 0, self.get_width(), self.get_height()))
        snap.append_scaled_texture(self.texture, Gsk.ScalingFilter.TRILINEAR,
                                   Graphene.Rect().init(ox, oy, self.page[0] * k, self.page[1] * k))
        accent = Gdk.RGBA()
        accent.parse("#3584e4")

        def outline(rect, rgba, width, fill=None):
            rr = Gsk.RoundedRect()
            rr.init_from_rect(rect, 2)
            if fill is not None:
                snap.append_color(fill, rect)
            snap.append_border(rr, [width] * 4, [rgba] * 4)
        colours = {"cut": "rgba(230,30,140,0.95)", "fold": "rgba(30,120,230,0.95)"}
        for kind, x0, y0, x1, y1 in self.lines:      # axis-aligned: thin rectangles
            c = Gdk.RGBA()
            c.parse(colours[kind])
            X0, Y0 = ox + x0 * k, oy + (self.page[1] - y0) * k
            X1, Y1 = ox + x1 * k, oy + (self.page[1] - y1) * k
            snap.append_color(c, Graphene.Rect().init(min(X0, X1) - 0.75, min(Y0, Y1) - 0.75,
                                                      abs(X1 - X0) + 1.5, abs(Y1 - Y0) + 1.5))
        if self.hover is not None and self.hover["id"] != self.selected:
            faint = Gdk.RGBA()
            faint.parse("rgba(53,132,228,0.55)")
            outline(self.box_rect(self.hover["box"]), faint, 1)
        for h in self.hits:
            if h["id"] == self.selected and h["album"] == self.selected_album:
                fill = Gdk.RGBA()
                fill.parse("rgba(53,132,228,0.12)")
                outline(self.box_rect(h["box"], *self.drag), accent, 2, fill)
        snap.pop()


# the selected page and piece, in the system's accent colour
CSS = """
scrolledwindow viewswitcher.main-tabs.narrow { margin-top: 0; margin-bottom: 0; }
viewswitcher.main-tabs button.toggle:checked { background-color: var(--accent-bg-color); color: var(--accent-fg-color); }
viewswitcher.main-tabs button.toggle:checked:hover {
  background-color: color-mix(in srgb, var(--accent-bg-color) 90%, var(--accent-fg-color)); }
viewswitcher.main-tabs button.toggle:checked:active {
  background-color: color-mix(in srgb, var(--accent-bg-color) 80%, var(--accent-fg-color)); }
.track-line entry:not(:focus-within):not(:hover) { background-color: transparent; }
.track-row:hover { background-color: color-mix(in srgb, currentColor 4%, transparent); }
.track-row button { min-width: 28px; min-height: 28px; padding: 0 2px; }
.track-row button.track-samples { padding: 0 8px; font-weight: normal; }
.track-row .count { font-size: smaller; padding: 1px 7px; border-radius: 99px;
  background-color: color-mix(in srgb, currentColor 12%, transparent); }
.track-row textview, .track-row textview text { background-color: transparent; }
button.art-tile { padding: 6px; }
button.art-clear { min-width: 24px; min-height: 24px; padding: 0; }
"""

PIECE_ICONS = {
    "global": "view-grid-symbolic", "booklet_outside": "accessories-dictionary-symbolic",
    "booklet_inside": "view-dual-symbolic", "card_front": "image-x-generic-symbolic",
    "card_back": "view-list-symbolic", "standard_tray": "view-list-bullet-symbolic",
    "tray_back": "image-x-generic-symbolic", "slim": "x-office-document-symbolic",
    "disc_labels": "view-paged-symbolic", "disc_print": "media-optical-symbolic",
    # print sheets
    "inserts": "x-office-document-symbolic", "front": "x-office-document-symbolic",
    "tray": "view-list-bullet-symbolic", "labels": "view-paged-symbolic", "discs": "media-optical-symbolic"}


class PieceBar(Gtk.ScrolledWindow):
    """A button for each piece the preview can show, like the page switcher in the header; it
    scrolls sideways when they don't all fit. changed() is called when the user picks one."""

    def __init__(self, changed):
        super().__init__(vscrollbar_policy=Gtk.PolicyType.NEVER, hscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
                         propagate_natural_height=True, propagate_natural_width=True, min_content_width=240,
                         valign=Gtk.Align.CENTER)
        self._stack = Adw.ViewStack()       # its pages are empty: only the switcher is shown
        self.switcher = Adw.ViewSwitcher(stack=self._stack, policy=Adw.ViewSwitcherPolicy.WIDE,
                                         halign=Gtk.Align.CENTER, css_classes=["main-tabs"])
        self.set_child(self.switcher)
        self._items: list[tuple[str, str, str]] = []
        self._updating = False
        self._changed = changed
        self._stack.connect("notify::visible-child-name", self._on_active)

    def set_items(self, items: list[tuple[str, str, str]], selected: int):
        """items: (label, tooltip, icon name)."""
        self._updating = True
        try:
            if items != self._items:
                for i in range(len(self._items)):
                    self._stack.remove(self._stack.get_child_by_name(str(i)))
                self._items = list(items)
                for i, (label, _, icon) in enumerate(items):
                    self._stack.add_titled_with_icon(Adw.Bin(), str(i), label, icon)
                for button, (_, tip, _) in zip(self.buttons(), items):
                    button.set_tooltip_text(tip)
                    self._whole_labels(button)
            self._stack.set_visible_child_name(str(selected))
        finally:
            self._updating = False
        GLib.timeout_add(50, self._reveal)

    def buttons(self) -> list[Gtk.Widget]:
        out, child = [], self.switcher.get_first_child()
        while child is not None:
            out.append(child)
            child = child.get_next_sibling()
        return out

    def _whole_labels(self, widget):
        """Scroll rather than cut names short."""
        if isinstance(widget, Gtk.Label):
            widget.set_ellipsize(Pango.EllipsizeMode.NONE)
        child = widget.get_first_child()
        while child is not None:
            self._whole_labels(child)
            child = child.get_next_sibling()

    def get_selected(self) -> int:
        return int(self._stack.get_visible_child_name() or 0)

    def set_selected(self, i: int):
        if 0 <= i < len(self._items):
            self._stack.set_visible_child_name(str(i))

    def _on_active(self, *_):
        if not self._updating:
            self._changed()
            GLib.idle_add(self._reveal)

    def _reveal(self):
        """Scroll the selected piece into view."""
        buttons = self.buttons()
        if self.get_selected() < len(buttons):
            ok, box = buttons[self.get_selected()].compute_bounds(self.switcher)
            if ok:      # with a little of the next piece, to show there is more
                x = box.get_x()
                self.get_hadjustment().clamp_page(x - 24, x + box.get_width() + 24)
        return False


class GrowingText(Gtk.TextView):
    """A wrapping text box that calls fit(height of its text) when the text or its width changes:
    inside a scrolled window GTK only ever asks for its minimum height."""

    def __init__(self, fit, **kw):
        super().__init__(wrap_mode=Gtk.WrapMode.WORD_CHAR, accepts_tab=False, **kw)
        self._fit, self._width, self._waiting = fit, 0, False
        self.get_buffer().connect("changed", lambda *_: self._later())

    def do_size_allocate(self, width, height, baseline):
        Gtk.TextView.do_size_allocate(self, width, height, baseline)
        if width != self._width:
            self._width = width
            self._later()

    def _later(self):
        """Measure once the lines are wrapped; not during the layout itself."""
        if not self._waiting:
            self._waiting = True
            GLib.idle_add(self._measure, priority=GLib.PRIORITY_LOW)

    def _measure(self):
        self._waiting = False
        if self._width:
            y, h = self.get_line_yrange(self.get_buffer().get_end_iter())
            self._fit(y + h + self.get_top_margin() + self.get_bottom_margin())
        return False


class _Rows:
    """Lets the _switch/_spin/_combo helpers add rows to an Adw.ExpanderRow."""

    def __init__(self, expander):
        self.expander = expander

    def add(self, row):
        self.expander.add_row(row)


MARKS = [("reg", "Registration"), ("crop", "Crop marks"), ("none", "None")]
PIECE_NAMES = {"standard_front": "Front", "standard_tray": "Tray card", "slim": "Slim insert"}


def _solve(frame, px, py):
    """Points on the page -> the piece's own frame (see render.element)."""
    a, b, c, d = frame
    det = a * d - b * c or 1.0
    return (d * px - c * py) / det, (-b * px + a * py) / det


def _rgba_hex(rgba: Gdk.RGBA) -> str:
    return "#{:02x}{:02x}{:02x}".format(*(round(c * 255) for c in (rgba.red, rgba.green, rgba.blue)))


def _percent_slider(width: int, expand=False) -> tuple[Gtk.Adjustment, Gtk.Box]:
    """A 0-100 slider with a percentage box beside it that follows it and can be typed in.
    Both share the returned adjustment; the box holds them. expand: the slider takes
    all the width the box gets."""
    adj = Gtk.Adjustment(value=50, lower=0, upper=100, step_increment=1, page_increment=10)
    scale = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, adjustment=adj, digits=0,
                      width_request=width, valign=Gtk.Align.CENTER, hexpand=expand)
    scale.add_mark(50, Gtk.PositionType.BOTTOM, None)
    spin = Gtk.SpinButton(adjustment=adj, digits=0, numeric=True, valign=Gtk.Align.CENTER,
                          width_chars=3, tooltip_text="Percent")
    box = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER, hexpand=expand)
    box.append(scale)
    box.append(spin)
    box.append(Gtk.Label(label="%", css_classes=["dim-label"]))
    return adj, box


TEXT_EFFECTS = [("none", "None"), ("outline", "Outline"), ("box", "Box"), ("frosted", "Frosted box"),
                ("blur", "Blur behind"), ("scrim", "Soft shade (scrim)")]


def _font_list(row: Adw.ComboRow) -> Adw.ComboRow:
    """Make a font ComboRow searchable, with each family in the popup drawn in its own face."""
    row.set_expression(Gtk.PropertyExpression.new(Gtk.StringObject, None, "string"))
    row.set_enable_search(True)
    row.set_search_match_mode(Gtk.StringFilterMatchMode.SUBSTRING)
    factory = Gtk.SignalListItemFactory()
    factory.connect("setup", lambda _f, item: item.set_child(Gtk.Label(xalign=0)))

    def bind(_f, item):
        name = item.get_item().get_string()
        label = item.get_child()
        label.set_text(name)
        attrs = Pango.AttrList()
        if name not in GENERIC and name != "Album font":
            attrs.insert(Pango.attr_family_new(name))
        label.set_attributes(attrs)
    factory.connect("bind", bind)
    row.set_list_factory(factory)
    return row


def _rgba(hexstr: str) -> Gdk.RGBA:
    c = Gdk.RGBA()
    if not c.parse(hexstr or "#000000"):
        c.parse("#000000")
    return c


def _path_of(f: Gio.File | None) -> str | None:
    """Local path for a chosen file. Network locations come back as FUSE paths
    (GVFS on the host, the document portal in Flatpak)."""
    return f.get_path() if f is not None else None


def _thumbnail(path: str, size: int = 112, crop=()):
    """Small square texture of an image, or None."""
    from PIL import Image, ImageOps
    try:
        with Image.open(path) as im:
            im = ImageOps.exif_transpose(im).convert("RGB")
            im = im.resize((size, size), Image.Resampling.BICUBIC, box=crop_box(*im.size, 1.0, crop),
                           reducing_gap=2.0)
    except Exception:
        return None
    return Gdk.MemoryTexture.new(size, size, Gdk.MemoryFormat.R8G8B8, GLib.Bytes.new(im.tobytes()), size * 3)


def _filters(*specs) -> Gio.ListStore:
    store = Gio.ListStore.new(Gtk.FileFilter)
    for name, patterns, mimes in specs:
        flt = Gtk.FileFilter(name=name)
        for p in patterns:
            flt.add_suffix(p)
        for m in mimes:
            flt.add_mime_type(m)
        store.append(flt)
    return store


IMAGE_FILTERS = lambda: _filters(("Images", [], ["image/*"]), ("All Files", ["*"], []))
PDF_FILTERS = lambda: _filters(("PDF", ["pdf"], ["application/pdf"]))
PROJECT_FILTERS = lambda: _filters(("Disc Design Project", ["json"], ["application/json"]))


class Window(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application):
        super().__init__(application=app, title="Disc Design")
        self.set_size_request(960, 640)
        win = AppSettings.load()
        self.set_default_size(max(960, win.window_width), max(640, win.window_height))
        if win.window_maximized:
            self.maximize()
        self.proj = Project()
        self.loaded = False         # an album is open in the editor
        self.project_path: Path | None = None
        self.dirty = False
        self._warnings: list[str] = []
        self.wizard = None
        self.preferences = None
        self._machine = None
        self._loading = True    # building the widgets: their first values aren't edits
        self._preview_src = None
        self._preview_gen = 0
        self._piece_key = ""        # the piece the Style page's settings are for
        self._piece_settings = None
        self._track_loaders = []
        self.cur_disc = 0
        self.expanded: set[int] = set()
        self._loaders = []
        self._entry_rows = []

        self.toasts = Adw.ToastOverlay()
        self.set_content(self.toasts)
        tv = Adw.ToolbarView()
        self.toasts.set_child(tv)

        # ---- header bar
        header = Adw.HeaderBar()
        tv.add_top_bar(header)
        self._hints = []            # (widget, tooltip, action): the tooltip ends with its shortcut
        self._header_labels = []    # hidden when the window is narrow

        def content(label, icon):
            box = Gtk.Box(spacing=6)
            box.append(Gtk.Image(icon_name=icon))
            text = Gtk.Label(label=label)
            box.append(text)
            self._header_labels.append(text)
            return box
        self.new_btn = Gtk.Button(child=content("New Project", "document-new-symbolic"),
                                  action_name="win.new-project")
        self.open_btn = Gtk.Button(child=content("Open", "document-open-symbolic"), action_name="win.open-project")
        save_menu = Gio.Menu()
        save_menu.append("Save As…", "win.save-as")
        self.save_btn = Adw.SplitButton(child=content("Save", "document-save-symbolic"), action_name="win.save",
                                        menu_model=save_menu, dropdown_tooltip="Save As")
        self.save_btn.add_css_class("raised")       # header bars draw split buttons flat
        self.close_btn = Gtk.Button(child=content("Close", "window-close-symbolic"), action_name="win.close-album")
        for btn, tip, action in ((self.new_btn, "Set up a CD from an album folder, step by step", "win.new-project"),
                                 (self.open_btn, "Open a project", "win.open-project"),
                                 (self.close_btn, "Close the project", "win.close-album"),
                                 (self.save_btn, "Save the project", "win.save")):
            header.pack_start(btn)
            self._hints.append((btn, tip, action))
        # what the project can export (see _update_export_menu)
        self.export_btn = Gtk.MenuButton(child=content("Export", "document-send-symbolic"), always_show_arrow=True,
                                         tooltip_text="Export as PDF")
        self.export_btn.add_css_class("raised")
        header.pack_start(self.export_btn)
        menu = Gio.Menu()
        sec = Gio.Menu()
        sec.append("New Blank Project", "win.new")
        menu.append_section(None, sec)
        sec = Gio.Menu()
        sec.append("Label Calibration Sheet…", "win.calibration")
        sec.append("Booklet Duplex Test Sheet…", "win.duplex-test")
        sec.append("Card Duplex Test Sheet…", "win.duplex-test-cards")
        sec.append("Disc Tray Alignment Test…", "win.disc-test")
        menu.append_section(None, sec)
        sec = Gio.Menu()
        sec.append("Preferences", "win.preferences")
        sec.append("Keyboard Shortcuts", "win.show-help-overlay")
        sec.append("About Disc Design", "app.about")
        menu.append_section(None, sec)
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu,
                                       tooltip_text="Main Menu", primary=True))

        self.pages = Adw.ViewStack(hhomogeneous=False)      # only the Album page is wide
        self.switcher = Adw.ViewSwitcher(stack=self.pages, policy=Adw.ViewSwitcherPolicy.WIDE,
                                         css_classes=["main-tabs"])
        self.piece_bar = PieceBar(self._piece_picked)
        header.set_title_widget(self.switcher)
        # when space is short: icons over labels in the switcher, then only icons on the left
        for width, icons in ((1640, False), (1310, True)):
            bp = Adw.Breakpoint.new(Adw.BreakpointCondition.parse(f"max-width: {width}sp"))
            for switcher in (self.switcher, self.piece_bar.switcher):
                bp.add_setter(switcher, "policy",
                              GObject.Value(Adw.ViewSwitcherPolicy, Adw.ViewSwitcherPolicy.NARROW))
            for label in self._header_labels if icons else ():
                bp.add_setter(label, "visible", False)
            if icons:
                self._narrow = bp           # the Album page is laid out to fit, too
            else:
                self._medium = bp
            self.add_breakpoint(bp)

        self.banner = Adw.Banner(button_label="Details")
        self.banner.connect("button-clicked", lambda *_: self._show_warnings())
        tv.add_top_bar(self.banner)

        # ---- body: welcome / editor
        self.body = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        tv.set_content(self.body)
        self.body.add_named(self._build_welcome(), "welcome")

        paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL, shrink_start_child=False,
                          shrink_end_child=False, resize_start_child=False, position=500)
        # the left side: the pages, or the clicked element's settings in their place
        self.side = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.side.add_named(self.pages, "pages")
        self.side.add_named(self._build_format_panel(), "element")
        self.pages.connect("notify::visible-child-name", lambda *_: self._select(None))
        paned.set_start_child(self.side)
        # the pieces, above both sides: what the preview shows and the Style page sets
        for edge in ("start", "end", "top", "bottom"):
            getattr(self.piece_bar, f"set_margin_{edge}")(8)
        self.preview_box = self._build_preview()
        paned.set_end_child(self.preview_box)
        paned.set_vexpand(True)
        editor = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        editor.append(self.piece_bar)
        self.piece_line = Gtk.Separator()
        editor.append(self.piece_line)
        editor.append(paned)
        self.body.add_named(editor, "editor")

        self._build_album_page()
        self._build_style_page()
        self._build_print_page()
        self._build_cut_page()
        self._build_burn_page()
        self.pages.connect("notify::visible-child-name", lambda *_: self._sync_full_view())
        self._sync_full_view()
        self._install_actions()
        self._show_editor(False)

        # drop a folder (or a project file) anywhere on the window
        drop = Gtk.DropTarget.new(Gio.File, Gdk.DragAction.COPY)
        drop.connect("drop", self._on_window_drop)
        self.add_controller(drop)
        self.connect("close-request", self._on_close_request)
        self._loading = False
        self.dirty = False
        self._update_export_menu()

    # ================================================================ layout helpers
    def _page(self, name, title, icon):
        page = Adw.PreferencesPage()
        self.pages.add_titled_with_icon(page, name, title, icon)
        return page

    def _entry(self, group, title, getter, setter):
        row = Adw.EntryRow(title=title)
        row.connect("changed", lambda r: self._edit(lambda: setter(r.get_text())))
        (group.append if isinstance(group, Gtk.ListBox) else group.add)(row)
        self._entry_rows.append(row)
        self._loaders.append(lambda: row.set_text(getter() or ""))
        return row

    def _switch(self, group, title, getter, setter, subtitle=""):
        row = Adw.SwitchRow(title=title, subtitle=subtitle)
        row.connect("notify::active", lambda r, _p: self._edit(lambda: setter(r.get_active())))
        group.add(row)
        self._loaders.append(lambda: row.set_active(bool(getter())))
        return row

    def _combo(self, group, title, options, getter, setter, subtitle="", after=None, setup=None):
        keys = [k for k, _ in options]
        row = Adw.ComboRow(title=title, subtitle=subtitle,
                           model=Gtk.StringList.new([label for _, label in options]))
        if setup:
            setup(row)

        def changed(r, _p):
            i = r.get_selected()
            if 0 <= i < len(keys) and not self._loading:
                self._edit(lambda: setter(keys[i]))
                if after:
                    after()
        row.connect("notify::selected", changed)
        group.add(row)
        self._loaders.append(lambda: row.set_selected(keys.index(getter()) if getter() in keys else 0))
        return row

    def _spin(self, group, title, lo, hi, step, digits, getter, setter, subtitle=""):
        row = Adw.SpinRow.new_with_range(lo, hi, step)
        row.set_title(title)
        row.set_subtitle(subtitle)
        row.set_digits(digits)
        row.connect("notify::value", lambda r, _p: self._edit(lambda: setter(r.get_value())))
        group.add(row)
        self._loaders.append(lambda: row.set_value(float(getter())))
        return row

    def _slider(self, group, title, lo, hi, step, getter, setter, subtitle="", typed=False):
        """A slider with its value beside it. typed: the value is a box that can be typed in."""
        row = Adw.ActionRow(title=title, subtitle=subtitle)
        scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, lo, hi, step)
        scale.set_size_request(200, -1)
        scale.set_valign(Gtk.Align.CENTER)
        scale.set_draw_value(not typed)
        scale.set_value_pos(Gtk.PositionType.LEFT)
        scale.connect("value-changed", lambda s: self._edit(lambda: setter(round(s.get_value(), 2))))
        if typed:       # shares the slider's adjustment, so each follows the other
            row.add_suffix(Gtk.SpinButton(adjustment=scale.get_adjustment(), digits=scale.get_digits(),
                                          numeric=True, width_chars=4, valign=Gtk.Align.CENTER,
                                          tooltip_text=title))
        row.add_suffix(scale)
        row.scale = scale
        group.add(row)
        self._loaders.append(lambda: scale.set_value(float(getter())))
        return row

    def _textview(self, group, getter, setter, height=150, most=420):
        """A text box that grows with its text, from *height* to *most* (-1: as far as it takes)."""
        def fit(text):
            sw.set_min_content_height(max(height, text if most < 0 else min(text, most)))
        tv = GrowingText(fit, top_margin=10, bottom_margin=10, left_margin=12, right_margin=12)
        buf = tv.get_buffer()
        buf.connect("changed", lambda b: self._edit(
            lambda: setter(b.get_text(b.get_start_iter(), b.get_end_iter(), False))))
        sw = Gtk.ScrolledWindow(child=tv, min_content_height=height, hscrollbar_policy=Gtk.PolicyType.NEVER)
        sw.set_overflow(Gtk.Overflow.HIDDEN)
        sw.add_css_class("card")
        group.add(sw)
        self._loaders.append(lambda: buf.set_text(getter() or ""))
        return tv

    # ================================================================ pages
    def _build_welcome(self):
        sp = Adw.StatusPage(icon_name="media-optical-symbolic", title="Disc Design",
                            description="Start from a folder with an album's audio files and artwork,\n"
                                        "then pick the case and the disc.\n"
                                        "Network shares from Files work too, or drop a folder here.")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, halign=Gtk.Align.CENTER)
        for label, action, classes in (("New Project", "win.new-project", ["pill", "suggested-action"]),
                                       ("Open Project", "win.open-project", ["pill"]),
                                       ("Start Blank", "win.new", ["pill"])):
            b = Gtk.Button(label=label, action_name=action)
            for c in classes:
                b.add_css_class(c)
            box.append(b)
        sp.set_child(box)
        return sp

    def _build_album_page(self):
        """Everything about the album itself, in one page over the whole window: its details
        beside the artwork, the tracks under them, and the texts down the right (in a narrow
        window, below)."""
        body = Gtk.Box(spacing=24, margin_top=18, margin_bottom=24, margin_start=18, margin_end=18)
        self._narrow.add_setter(body, "orientation", GObject.Value(Gtk.Orientation, Gtk.Orientation.VERTICAL))
        main = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24, hexpand=True)
        body.append(main)
        self.album_scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, child=Adw.Clamp(
            child=body, maximum_size=1780, tightening_threshold=1780))
        self.pages.add_titled_with_icon(self.album_scroll, "album", "Album", "media-optical-symbolic")
        # headings in one row and contents in the next, so that both sides start and end level
        top = Gtk.Grid(column_spacing=24, row_spacing=12)
        self._narrow.add_setter(top, "column-spacing", 14)
        for col, (head, content) in enumerate((self._album_details(), self._build_art())):
            top.attach(head, col, 0, 1, 1)
            top.attach(content, col, 1, 1, 1)
        main.append(top)
        main.append(self._build_tracks())
        self.album_texts = self._album_texts()
        body.append(self.album_texts)

    def _full_view(self) -> bool:
        """The Album or Burn page is open: nothing there is about one piece, so it has the whole
        window, with no pieces and no preview."""
        return getattr(self, "pages", None) is not None and \
            self.pages.get_visible_child_name() in ("album", "burn")

    def _sync_full_view(self):
        full = self._full_view()
        for w in (self.piece_bar, self.piece_line, self.preview_box):
            w.set_visible(not full)
        if not full:        # not drawn while it was hidden
            self.schedule_preview(50)
        self._update_export_menu()

    @staticmethod
    def _heading(title, description="", suffix=None):
        """A heading like a preferences group's."""
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True, valign=Gtk.Align.CENTER, spacing=6)
        text.append(Gtk.Label(label=title, xalign=0, css_classes=["heading"]))
        if description:
            text.append(Gtk.Label(label=description, xalign=0, wrap=True, css_classes=["dim-label"]))
        box = Gtk.Box(spacing=6)
        box.append(text)
        if suffix:
            box.append(suffix)
        return box

    def _album_details(self):
        """(heading, the details' boxes)"""
        self.lookup_btn = Gtk.Button(label="Look Up Online", valign=Gtk.Align.CENTER,
                                     action_name="win.lookup",
                                     tooltip_text="Fill in credits, samples and an artist biography "
                                                  "from MusicBrainz and Wikipedia")
        ws_menu = Gio.Menu()
        ws_menu.append("Paste Samples from WhoSampled…", "win.paste-samples")
        ws = Adw.SplitButton(label="Find Samples", valign=Gtk.Align.CENTER,
                             action_name="win.find-samples", menu_model=ws_menu,
                             tooltip_text="Open the album's page on WhoSampled in your browser, and a "
                                          "window to paste it into: select all on the page, copy, paste")
        buttons = Gtk.Box(spacing=6)
        buttons.append(ws)
        buttons.append(self.lookup_btn)
        buttons.set_valign(Gtk.Align.CENTER)
        grid = Gtk.Grid(column_homogeneous=True, column_spacing=10, row_spacing=10, hexpand=True,
                        valign=Gtk.Align.START)
        for i, (key, title) in enumerate([("title", "Album Title"), ("artist", "Artist"), ("year", "Year"),
                                          ("genre", "Genre"), ("label", "Record Label"),
                                          ("catalog", "Catalog Number")]):
            cell = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"], hexpand=True)
            self._entry(cell, title, lambda k=key: getattr(self.proj, k),
                        lambda v, k=key: setattr(self.proj, k, v))
            grid.attach(cell, i % 2, i // 2, 1, 1)
        return self._heading("Album", suffix=buttons), grid

    def _album_texts(self):
        """The credits, notes and so on: one column, or two rows of three in a narrow window."""
        p = lambda: self.proj
        side = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24, hexpand=False, width_request=360)
        self._medium.add_setter(side, "width-request", 300)
        self._narrow.add_setter(side, "width-request", -1)
        rows = [Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24) for _ in range(2)]
        for row in rows:
            side.append(row)
            self._narrow.add_setter(row, "orientation",
                                    GObject.Value(Gtk.Orientation, Gtk.Orientation.HORIZONTAL))
            self._narrow.add_setter(row, "homogeneous", True)
            self._narrow.add_setter(row, "spacing", 18)

        def group(row, title, description, tip=""):
            g = Adw.PreferencesGroup(title=title, description=description, tooltip_text=tip or None,
                                     valign=Gtk.Align.START)
            rows[row].append(g)
            return g
        g = group(0, "Credits", "Booklet and slim insert, one per line")
        self._textview(g, lambda: "\n".join(p().credits),
                       lambda s: setattr(p(), "credits", [ln for ln in s.splitlines() if ln.strip()]), height=180)
        g = group(0, "Liner Notes", "Booklet, inside panel")
        self._textview(g, lambda: p().notes, lambda s: setattr(p(), "notes", s), height=180)
        g = group(0, "About the Artist", "Booklet, outside back", "Look Up Online fills it from Wikipedia")
        self._textview(g, lambda: p().bio, lambda s: setattr(p(), "bio", s), height=180)
        g = group(1, "Samples Page", "QR code on the booklet's back",
                  "So the samples can be looked up. Pasting a WhoSampled album page fills it in")
        self._entry(g, "Address (blank: no QR code)", lambda: p().samples_url,
                    lambda v: setattr(p(), "samples_url", v.strip()))
        g = group(1, "Bandcamp Page", "QR code on the booklet's back",
                  "So the album can be bought or streamed. Look Up Online fills it in when MusicBrainz "
                  "knows the page")
        self._entry(g, "Address (blank: no QR code)", lambda: p().bandcamp_url,
                    lambda v: setattr(p(), "bandcamp_url", v.strip()))
        g = group(1, "Sources", "Small print on the booklet's back",
                  "Where looked-up text came from, one per line. Wikipedia text needs it")
        self._textview(g, lambda: "\n".join(p().sources),
                       lambda s: setattr(p(), "sources", [ln.strip() for ln in s.splitlines() if ln.strip()]),
                       height=60, most=-1)
        return side

    # ---------------------------------------------------------------- tracks
    def _build_tracks(self):
        self.tracks_group = g = Adw.PreferencesGroup(title="Tracks")
        bar = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER)
        self._disc_names = []
        self.disc_row = Gtk.DropDown(tooltip_text="The disc whose tracks are shown")
        self.disc_row.connect("notify::selected", self._on_disc_selected)
        self.disc_title_row = Gtk.Entry(placeholder_text="Disc subtitle (optional)", width_chars=20)
        self.disc_title_row.connect("changed", lambda r: self._edit(
            lambda: setattr(self._disc(), "title", r.get_text())))
        self.rm_disc_btn = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text="Remove This Disc",
                                      css_classes=["flat"])
        self.rm_disc_btn.connect("clicked", lambda *_: self.remove_disc())
        for w in (self.disc_row, self.disc_title_row, self.rm_disc_btn):
            bar.append(w)
        self.open_tracks_btn = Gtk.Button(label="Show All Samples")
        self.open_tracks_btn.connect("clicked", lambda *_: self._open_all_tracks())
        bar.append(self.open_tracks_btn)
        for label, tip, cb in (("Add Disc", "Add another disc to the album", self.add_disc),
                               ("Add Track", "Add a track to this disc", self.add_track)):
            b = Gtk.Button(label=label, tooltip_text=tip)
            b.connect("clicked", lambda *_, f=cb: f())
            bar.append(b)
        g.set_header_suffix(bar)
        self.track_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])
        g.add(self.track_list)
        return g

    def _disc(self) -> Disc:
        if not self.proj.discs:
            self.proj.discs = [Disc()]
        self.cur_disc = max(0, min(self.cur_disc, len(self.proj.discs) - 1))
        return self.proj.discs[self.cur_disc]

    def _on_disc_selected(self, row, _p):
        if self._loading:
            return
        i = row.get_selected()
        if 0 <= i < len(self.proj.discs) and i != self.cur_disc:
            self.cur_disc = i
            self.expanded.clear()
            self.refresh_tracks()

    def refresh_discs(self):
        was = self._loading
        self._loading = True
        try:
            d = self._disc()
            names = [f"Disc {x.number}" for x in self.proj.discs]
            # only when it changed: this also runs from the list's own selection signal, and
            # GTK crashes if its model is replaced during that
            if names != self._disc_names:
                self._disc_names = names
                self.disc_row.set_model(Gtk.StringList.new(names))
            if self.disc_row.get_selected() != self.cur_disc:
                self.disc_row.set_selected(self.cur_disc)
            self.disc_title_row.set_text(d.title)
            for w in (self.disc_row, self.rm_disc_btn):
                w.set_visible(len(names) > 1)
        finally:
            self._loading = was

    def refresh_tracks(self):
        self.refresh_discs()
        focus = self.get_focus()
        if focus is not None and focus.is_ancestor(self.track_list):
            self.set_focus(None)        # else it goes to the next thing down, and the page scrolls there
        self.track_list.remove_all()
        d = self._disc()
        # the same widths in every row, so that they line up under the headings
        self._track_cols = [Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL) for _ in range(3)]
        self._track_arrows = []
        if d.tracks:
            heads = [Gtk.Label(label=t, xalign=0, margin_start=8, css_classes=["dim-label", "caption"])
                     for t in ("No.", "Title", "Samples and Credits", "Artist, if different", "Length")]
            self.track_list.append(Gtk.ListBoxRow(activatable=False, focusable=False,
                                                  child=self._track_line(heads[0], Gtk.Box(), *heads[1:])))
        for i, t in enumerate(d.tracks):
            self.track_list.append(self._track_row(i, t))
        if not d.tracks:
            empty = Adw.ActionRow(title="No tracks", subtitle="Use Add Track to add one")
            empty.add_css_class("dim-label")
            self.track_list.append(empty)
        self._update_disc_summary()
        self._sync_open_tracks()

    def _update_disc_summary(self):
        d = self._disc()
        total = d.total_seconds
        desc = f"{len(d.tracks)} track{'' if len(d.tracks) == 1 else 's'} · {fmt_time(total)}"
        if total > 80 * 60:
            desc += " · too long for an 80-minute CD-R"
        elif total > 74 * 60:
            desc += " · needs an 80-minute blank"
        self.tracks_group.set_description(desc)
        act = self.lookup_action("renumber")
        if act:         # in the tracks' menus only while they aren't 1, 2, 3...
            act.set_enabled([t.number for t in d.tracks] != list(range(1, len(d.tracks) + 1)))

    def _open_all_tracks(self):
        """Open every track's details, or close them all if they are open."""
        on = not all(a.get_active() for a in self._track_arrows)
        for a in self._track_arrows:
            a.set_active(on)

    def _sync_open_tracks(self):
        rows = self._track_arrows
        every = bool(rows) and all(a.get_active() for a in rows)
        self.open_tracks_btn.set_label("Hide Samples" if every else "Show All Samples")
        self.open_tracks_btn.set_tooltip_text("Close every track's details" if every else
                                              "Open every track, with its samples listed in full and its credits")
        self.open_tracks_btn.set_sensitive(bool(rows))

    def _track_line(self, num, tools, title, samples, artist, length):
        """One line of the track list, its parts in columns. The buttons are beside the number
        and title, so that they stay together in a wide window."""
        line = Gtk.Box(spacing=6, margin_start=8, margin_end=8, margin_top=3, margin_bottom=3,
                       css_classes=["track-line"])
        cols = Gtk.Grid(column_homogeneous=True, column_spacing=6, hexpand=True)
        left = Gtk.Box(spacing=6)
        title.set_hexpand(True)
        for w in (num, tools, title):
            left.append(w)
        cols.attach(left, 0, 0, 10, 1)
        cols.attach(samples, 10, 0, 8, 1)
        cols.attach(artist, 18, 0, 4, 1)
        line.append(cols)
        line.append(length)
        for group, w in zip(self._track_cols, (num, tools, length)):
            group.add_widget(w)
        return line

    def _track_row(self, i: int, t: Track):
        def put(attr, value):
            setattr(t, attr, value)
            show_samples()
            self._update_disc_summary()
            self.changed()

        def entry(text, changed, **kw):
            e = Gtk.Entry(text=text, **kw)
            e.connect("changed", changed)
            return e

        def number_changed(e):
            text = e.get_text().strip()
            ok = text.isdecimal() and 1 <= int(text) <= 99
            (e.remove_css_class if ok else e.add_css_class)("error")
            if ok:
                put("number", int(text))

        def time_changed(e):
            v = parse_time(e.get_text())
            ok = v is not None or not e.get_text().strip()
            (e.remove_css_class if ok else e.add_css_class)("error")
            if ok:
                put("duration", v or 0.0)

        links = dict(t.sample_urls)

        def samples_changed(b):
            text = b.get_text(b.get_start_iter(), b.get_end_iter(), False)
            new = [x.strip() for x in text.splitlines() if x.strip()]
            links.update(t.sample_urls)      # a sample put back as it was gets its link back
            t.sample_urls = {k: v for k, v in links.items() if k in new}
            put("samples", new)

        # the samples and credits on the track's own line, as much as fits; a click opens them
        count = Gtk.Label(css_classes=["count"], valign=Gtk.Align.CENTER)
        text = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END, hexpand=True, max_width_chars=1)
        cell = Gtk.Box(spacing=8)
        cell.append(count)
        cell.append(text)
        samples = Gtk.Button(child=cell, css_classes=["flat", "track-samples"])

        def show_samples():
            n = len(t.samples)
            count.set_label(str(n))
            count.set_visible(n > 1)
            parts = t.samples + ([t.credits] if t.credits else [])
            text.set_label(" · ".join(parts) or "None")
            (text.remove_css_class if parts else text.add_css_class)("dim-label")
            samples.set_tooltip_text("\n".join(parts) or "Add samples or credits")

        # the details, under the line: made when they are first opened
        def details():
            view = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, accepts_tab=False, top_margin=8,
                                bottom_margin=8, left_margin=10, right_margin=10, pixels_below_lines=3)
            view.get_buffer().set_text("\n".join(t.samples))
            view.get_buffer().connect("changed", samples_changed)
            line_h = view.create_pango_layout("“X”").get_pixel_size()[1] + 3

            def fit(b):     # a new text view can first be drawn one line high
                view.set_size_request(-1, 16 + line_h * b.get_line_count())
            view.get_buffer().connect("changed", fit)
            fit(view.get_buffer())
            more = Gtk.Grid(column_homogeneous=True, column_spacing=12, margin_start=14, margin_end=14,
                            margin_top=4, margin_bottom=12)
            for col, span, title, w in (
                    (0, 5, "Samples, one per line, e.g. “Song” by Artist (1972)",
                     Gtk.Frame(child=view, hexpand=True)),
                    (5, 4, "Credits", entry(t.credits, lambda e: put("credits", e.get_text()), hexpand=True,
                                            valign=Gtk.Align.START, placeholder_text="e.g. Written by …"))):
                more.attach(Gtk.Label(label=title, xalign=0, margin_bottom=4, ellipsize=Pango.EllipsizeMode.END,
                                      css_classes=["dim-label", "caption"]), col, 0, span, 1)
                more.attach(w, col, 1, span, 1)
            return more

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, css_classes=["track-row"])
        arrow = Gtk.ToggleButton(tooltip_text="Samples and Credits", css_classes=["flat"])
        opened = []

        def toggled(b):
            on = b.get_active()
            (self.expanded.add if on else self.expanded.discard)(i)
            b.set_icon_name("pan-down-symbolic" if on else "pan-end-symbolic")
            if on and not opened:
                opened.append(details())
                box.append(opened[0])
            for w in opened:
                w.set_visible(on)
            self._sync_open_tracks()
        samples.connect("clicked", lambda *_: arrow.set_active(not arrow.get_active()))

        acts = Gio.SimpleActionGroup()
        find = Gio.SimpleAction.new("find", None)
        find.connect("activate", lambda *_: self.find_samples(t))
        find.set_enabled(bool(t.title))
        delete = Gio.SimpleAction.new("delete", None)
        delete.connect("activate", lambda *_: self.delete_track(i))
        acts.add_action(find)
        acts.add_action(delete)
        box.insert_action_group("track", acts)
        menu = Gio.Menu()
        menu.append("Find Samples on WhoSampled", "track.find")
        menu.append("Delete Track", "track.delete")
        renumber = Gio.MenuItem.new("Number All Tracks 1, 2, 3…", "win.renumber")
        renumber.set_attribute_value("hidden-when", GLib.Variant("s", "action-disabled"))
        menu.append_item(renumber)
        tools = Gtk.Box(valign=Gtk.Align.CENTER)
        n = len(self._disc().tracks)
        tools.append(arrow)
        for icon, tip, delta, ok in (("go-up-symbolic", "Move Up", -1, i > 0),
                                     ("go-down-symbolic", "Move Down", 1, i < n - 1)):
            b = Gtk.Button(icon_name=icon, tooltip_text=tip, sensitive=ok, css_classes=["flat"])
            b.connect("clicked", lambda *_, d=delta: self.move_track(i, d))
            tools.append(b)
        tools.append(Gtk.MenuButton(icon_name="view-more-symbolic", menu_model=menu, css_classes=["flat"],
                                    tooltip_text="Find Samples, Delete"))

        box.append(self._track_line(
            entry(str(t.number), number_changed, width_chars=3, max_width_chars=3, max_length=2,
                  tooltip_text="Track number"),
            tools,
            entry(t.title, lambda e: (put("title", e.get_text()), find.set_enabled(bool(t.title))),
                  placeholder_text="Untitled", tooltip_text=t.source or None, width_chars=8),
            samples,
            entry(t.artist, lambda e: put("artist", e.get_text()), width_chars=6,
                  tooltip_text="Artist, if not the album's"),
            entry(fmt_time(t.duration) if t.duration else "", time_changed, width_chars=6, max_width_chars=6,
                  placeholder_text="m:ss", tooltip_text="Length (m:ss)")))
        show_samples()
        self._track_arrows.append(arrow)
        arrow.connect("toggled", toggled)
        arrow.set_icon_name("pan-end-symbolic")
        arrow.set_active(i in self.expanded)
        return Gtk.ListBoxRow(activatable=False, focusable=False, child=box)

    def add_track(self):
        d = self._disc()
        d.tracks.append(Track(number=min(99, max((t.number for t in d.tracks), default=0) + 1), title="New Track"))
        self.expanded = {len(d.tracks) - 1}
        self.refresh_tracks()
        self.changed()

    def delete_track(self, i):
        d = self._disc()
        if 0 <= i < len(d.tracks):
            gone = d.tracks.pop(i).number
            if all(t.number != gone for t in d.tracks):     # close the gap it leaves
                for t in d.tracks:
                    if t.number > gone:
                        t.number -= 1
            self.expanded = {x if x < i else x - 1 for x in self.expanded if x != i}
            self.refresh_tracks()
            self.changed()

    def move_track(self, i, delta):
        tr = self._disc().tracks
        j = i + delta
        if not (0 <= i < len(tr) and 0 <= j < len(tr)):
            return
        tr[i], tr[j] = tr[j], tr[i]
        tr[i].number, tr[j].number = tr[j].number, tr[i].number
        swap = {i: j, j: i}
        self.expanded = {swap.get(x, x) for x in self.expanded}
        self.refresh_tracks()
        self.changed()

    def renumber(self):
        for n, t in enumerate(self._disc().tracks, 1):
            t.number = n
        self.refresh_tracks()
        self.changed()

    def add_disc(self):
        self.proj.discs.append(Disc(number=len(self.proj.discs) + 1))
        self.cur_disc = len(self.proj.discs) - 1
        self.expanded.clear()
        self.refresh_tracks()
        self.changed()

    def remove_disc(self):
        if len(self.proj.discs) <= 1:
            return
        d = self._disc()

        def do_remove():
            self.proj.discs.remove(d)
            for n, dd in enumerate(self.proj.discs, 1):
                dd.number = n
            self.cur_disc = max(0, self.cur_disc - 1)
            self.expanded.clear()
            self.refresh_tracks()
            self.changed()
        if not d.tracks:
            do_remove()
            return
        dlg = Adw.AlertDialog(heading=f"Remove Disc {d.number}?",
                              body=f"Its {len(d.tracks)} tracks will be removed from the project.")
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("remove", "Remove")
        dlg.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.connect("response", lambda _d, r: do_remove() if r == "remove" else None)
        dlg.present(self)

    # ---------------------------------------------------------------- artwork
    def _build_art(self):
        """(heading, the images' tiles)"""
        tiles = Gtk.Box(spacing=8, homogeneous=True)
        self.art_rows = {}
        for key, title, sub in IMAGE_SLOTS:
            pic = Gtk.Image(pixel_size=128, icon_name="image-x-generic-symbolic", css_classes=["dim-label"])
            for bp in (self._medium, self._narrow):
                bp.add_setter(pic, "pixel-size", 92)
            name = Gtk.Label(label=title, ellipsize=Pango.EllipsizeMode.END, max_width_chars=1, hexpand=True,
                             css_classes=["caption-heading"])
            file = Gtk.Label(ellipsize=Pango.EllipsizeMode.MIDDLE, max_width_chars=1, hexpand=True,
                             css_classes=["caption", "dim-label"])
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, valign=Gtk.Align.CENTER)
            for w in (pic, name, file):
                box.append(w)
            tile = Gtk.Button(child=box, css_classes=["card", "art-tile"])
            tile.connect("clicked", lambda *_, k=key: self.pick_image(k))
            clear = Gtk.Button(icon_name="window-close-symbolic", tooltip_text="Remove Image",
                               halign=Gtk.Align.END, valign=Gtk.Align.START, margin_top=4, margin_end=4,
                               css_classes=["osd", "circular", "art-clear"])
            clear.connect("clicked", lambda *_, k=key: self.set_image(k, ""))
            adjust = Gtk.Button(icon_name="document-edit-symbolic", tooltip_text="Move and Zoom",
                                halign=Gtk.Align.START, valign=Gtk.Align.START, margin_top=4, margin_start=4,
                                css_classes=["osd", "circular", "art-clear"])
            adjust.connect("clicked", lambda *_, k=key, t=title: self.adjust_image(k, t))
            over = Gtk.Overlay(child=tile)
            over.add_overlay(adjust)
            over.add_overlay(clear)
            drop = Gtk.DropTarget.new(Gio.File, Gdk.DragAction.COPY)
            drop.connect("drop", self._on_art_drop, key)
            over.add_controller(drop)
            tiles.append(over)
            self.art_rows[key] = (tile, pic, (adjust, clear), file, f"{title}: {sub}")
        return self._heading("Artwork", "Click to choose an image, or drop one here. "
                             "The pencil moves and zooms it."), tiles

    def _on_art_drop(self, _t, f, _x, _y, key):
        path = _path_of(f)
        if not path or Path(path).is_dir():
            return False
        self.set_image(key, path)
        return True

    def update_art_rows(self):
        for key, (tile, pic, buttons, file, tip) in self.art_rows.items():
            path = getattr(self.proj.images, key)
            tex = _thumbnail(path, 256, self.proj.images.crops.get(key) or ()) if path else None
            if tex:
                pic.set_from_paintable(tex)
                pic.remove_css_class("dim-label")
            else:
                pic.set_from_icon_name("image-missing-symbolic" if path else "image-x-generic-symbolic")
                pic.add_css_class("dim-label")
            pic.set_opacity(1 if tex else 0.3)
            file.set_label(Path(path).name if path else "None")
            tile.set_tooltip_text(f"{tip}\n{path}" if path else tip)
            for b in buttons:
                b.set_visible(bool(path))
            buttons[0].set_sensitive(tex is not None)

    def adjust_image(self, key, title):
        """Move and zoom an image in the shapes it is cropped to."""
        crops = self.proj.images.crops

        def apply(crop):
            if crop:
                crops[key] = crop
            else:
                crops.pop(key, None)
            self.update_art_rows()
            self.changed()
        self._crop_dialog(title, getattr(self.proj.images, key), crops.get(key), art_frames(self.proj, key), apply)

    def _crop_dialog(self, title, path, crop, frames, apply):
        self.crop_dialog = CropDialog(title, path, crop, frames, apply)
        self.crop_dialog.present(self)

    def set_image(self, key, path):
        if path != getattr(self.proj.images, key):
            self.proj.images.crops.pop(key, None)       # the position was for the other image
        setattr(self.proj.images, key, path)
        self.update_art_rows()
        self.changed()

    def pick_image(self, key):
        self._choose_image(getattr(self.proj.images, key), lambda path: self.set_image(key, path))

    def _choose_image(self, current, then):
        """Ask for an image file, starting beside the one in use; then(path)."""
        dlg = Gtk.FileDialog(title="Choose Image", filters=IMAGE_FILTERS())
        start = current or self.proj.source_folder
        if start:
            folder = Path(start) if Path(start).is_dir() else Path(start).parent
            if folder.is_dir():
                dlg.set_initial_folder(Gio.File.new_for_path(str(folder)))

        def done(d, res):
            try:
                path = _path_of(d.open_finish(res))
            except GLib.Error:
                return
            if path:
                then(path)
            else:
                self.toast("That location can't be read as a local file.")
        dlg.open(self, None, done)

    # ---------------------------------------------------------------- style
    def _build_style_page(self):
        page = self._page("style", "Style", "applications-graphics-symbolic")
        st = lambda: self.proj.style
        self.style_page = page
        g = cover_group = Adw.PreferencesGroup(title="Front Cover")
        page.add(g)
        self._switch(g, "Title on Front Cover", lambda: st().title_on_front,
                     lambda v: (setattr(st(), "title_on_front", v), self._sync_title_bar()),
                     "Print title and artist over the cover art")
        self.title_bar_row = self._switch(
            g, "Bar Behind Title", lambda: st().title_bar,
            lambda v: (setattr(st(), "title_bar", v), self._sync_title_bar()),
            "Across the whole cover, to set the title and artist off from the art")
        self.bar_color_row = Adw.ActionRow(title="Bar Colour")
        self.bar_color_btn = Gtk.ColorDialogButton(dialog=Gtk.ColorDialog(with_alpha=False), valign=Gtk.Align.CENTER)
        self.bar_color_btn.connect("notify::rgba", lambda b, _p: self._edit(
            lambda: setattr(st(), "title_bar_color", _rgba_hex(b.get_rgba()))))
        self.bar_color_row.add_suffix(self.bar_color_btn)
        self.bar_color_row.set_activatable_widget(self.bar_color_btn)
        g.add(self.bar_color_row)
        self._loaders.append(self._sync_title_bar)
        g = disc_group = Adw.PreferencesGroup(title="Disc")
        page.add(g)
        self.disc_choice_row = self._combo(
            g, "Disc Type", DISC_ROWS, lambda: disc_choice(out()),
            lambda v: apply_disc_choice(out(), v) if v else None,
            after=self._disc_type_chosen)
        self._switch(g, "Curved Text", lambda: st().disc_text_curved,
                     lambda v: (setattr(st(), "disc_text_curved", v), self._sync_disc_bar()),
                     "Arc the title and artist around the disc. Off: straight, near the top")
        self.disc_text_mm_row = self._slider(
            g, "Distance from Edge", 3.5, 48, 0.5, lambda: st().disc_text_mm,
            lambda v: setattr(st(), "disc_text_mm", v), "Millimetres, moves the curved text in and out",
            typed=True)
        self.disc_bar_row = self._switch(
            g, "Bar Behind Text", lambda: st().disc_bar,
            lambda v: (setattr(st(), "disc_bar", v), self._sync_disc_bar()),
            "Across the disc, or a ring along curved text")
        self.disc_bar_color_row = Adw.ActionRow(title="Bar Colour")
        btn2 = Gtk.ColorDialogButton(dialog=Gtk.ColorDialog(with_alpha=False), valign=Gtk.Align.CENTER)
        btn2.connect("notify::rgba", lambda b, _p: self._edit(
            lambda: setattr(st(), "disc_bar_color", _rgba_hex(b.get_rgba()))))
        self.disc_bar_color_row.add_suffix(btn2)
        self.disc_bar_color_row.set_activatable_widget(btn2)
        g.add(self.disc_bar_color_row)
        self._loaders.append(lambda: btn2.set_rgba(_rgba(st().disc_bar_color or "#000000")))
        self.disc_bar_mm_row = self._spin(
            g, "Bar Width", 1, 40, 0.5, 1, lambda: getattr(st(), self._bar_mm_attr()),
            lambda v: setattr(st(), self._bar_mm_attr(), round(v, 1)), "Millimetres")
        self.disc_arc_rows = [
            self._slider(g, "Top Ring", 0, 180, 5, lambda: st().disc_arc_top,
                         lambda v: setattr(st(), "disc_arc_top", v), "Degrees, behind the title", typed=True),
            self._slider(g, "Bottom Ring", 0, 180, 5, lambda: st().disc_arc_bottom,
                         lambda v: setattr(st(), "disc_arc_bottom", v),
                         "Degrees, behind the artist. Both at 180: a full circle", typed=True),
            self._spin(g, "End Radius", 0, 20, 0.5, 1, lambda: st().disc_arc_radius,
                       lambda v: setattr(st(), "disc_arc_radius", round(v, 1)),
                       "Millimetres, rounds the rings' ends. 0: square; half the bar width: fully round")]
        self._switch(g, "Track List on Label", lambda: st().disc_show_tracks,
                     lambda v: (setattr(st(), "disc_show_tracks", v), self._sync_piece_settings()))
        self._switch(g, "Accent Ring", lambda: st().disc_hub_ring,
                     lambda v: (setattr(st(), "disc_hub_ring", v), self._sync_disc_bar()),
                     "Coloured ring around the centre hole")
        self.disc_ring_row = self._spin(g, "Accent Ring Width", 0.1, 20, 0.1, 1, lambda: st().disc_ring_mm,
                                        lambda v: setattr(st(), "disc_ring_mm", round(v, 1)), "Millimetres")
        self._loaders.append(self._sync_disc_bar)

        g = self.contents_group = Adw.PreferencesGroup(title="Contents")
        page.add(g)
        bio_row = self._switch(g, "Artist Biography", lambda: st().show_bio,
                     lambda v: setattr(st(), "show_bio", v),
                     subtitle="On the booklet's outside back")
        sqr_row = self._switch(g, "Samples QR Code", lambda: st().samples_qr,
                     lambda v: setattr(st(), "samples_qr", v),
                     subtitle="Links to the album's samples page (Album → Samples Page)")
        bqr_row = self._switch(g, "Bandcamp QR Code", lambda: st().bandcamp_qr,
                     lambda v: setattr(st(), "bandcamp_qr", v),
                     subtitle="Links to the album's Bandcamp page (Album → Bandcamp Page)")
        g = self.tracklist_group = Adw.PreferencesGroup(title="Track List")
        page.add(g)
        tl, set_tl = self._track_layout, self._set_track_layout
        tray_credits_row = self._switch(
            g, "Track Details", lambda: st().tray_track_credits, lambda v: setattr(st(), "tray_track_credits", v),
            "Credits and samples under each track. Shortened if they don't all fit")
        credits_row = self._switch(
            g, "Track Details", lambda: st().show_track_credits, lambda v: setattr(st(), "show_track_credits", v),
            "Credits and samples under each track")
        n0 = len(self._loaders)
        self.columns_row = self._combo(
            g, "Columns", [(0, "Automatic"), (1, "1"), (2, "2"), (3, "3"), (4, "4")], lambda: tl().columns,
            lambda v: set_tl(columns=v), subtitle="Long titles take a second line in narrow columns")
        self.track_size_row = self._combo(
            g, "Largest Text Size", [(0.0, "Automatic")] + [(float(k), f"{k} pt") for k in (5, 6, 7, 8, 9, 10, 11, 12, 14, 16)],
            lambda: tl().size, lambda v: set_tl(size=v), subtitle="Smaller if the list needs it to fit")
        self.track_spacing_row = self._spin(
            g, "Line Spacing", 80, 200, 5, 0, lambda: tl().spacing * 100,
            lambda v: set_tl(spacing=round(v) / 100), "Percent")
        self.track_align_row = self._combo(
            g, "Position", [("top", "Top"), ("middle", "Middle")], lambda: tl().align,
            lambda v: set_tl(align=v), subtitle="Where a short list goes in its space")
        self.track_numbers_row = self._switch(g, "Track Numbers", lambda: tl().numbers, lambda v: set_tl(numbers=v))
        self._track_loaders = self._loaders[n0:]
        album_credits_row = self._switch(
            g, "Album Credits", lambda: st().tray_credits, lambda v: setattr(st(), "tray_credits", v),
            "Under the track list, which gets less room")
        # what each prints, or why it would print nothing
        self._credit_rows = [
            (tray_credits_row, tray_credits_row.get_subtitle(), False),
            (credits_row, credits_row.get_subtitle(), False),
            (album_credits_row, album_credits_row.get_subtitle(), True)]
        self.pages.connect("notify::visible-child-name", lambda *_: self._sync_credit_rows())
        g = everywhere_group = Adw.PreferencesGroup(title="Track Lists")
        page.add(g)
        self.durations_row = self._switch(g, "Track Lengths", lambda: st().show_durations,
                                          lambda v: setattr(st(), "show_durations", v),
                                          "And the album's total time")
        g = case_group = Adw.PreferencesGroup(title="Case")
        page.add(g)
        out = lambda: self.proj.output
        self.case_row = self._combo(
            g, "Jewel Case", [(k, name) for k, name, _ in CASES],
            lambda: out().case_type or ("slim" if "slim" in out().pieces else "clear"),
            lambda v: apply_case(out(), v), subtitle="Switches to the inserts that fit it",
            after=self._case_changed)
        self.front_row = self._combo(g, "Front", FRONT_MODES, lambda: out().standard_front,
                    lambda v: setattr(out(), "standard_front", v), after=self._front_mode_changed)
        self.booklet_pages_row = self._combo(
            g, "Booklet Pages", [(n, str(n)) for n in BOOKLET_SIZES], lambda: self.proj.booklet_pages,
            lambda v: setattr(self.proj, "booklet_pages", v), after=self.refresh_preview_keys,
            subtitle="Each folded sheet makes four. Added pages take pictures and text, such as lyrics")
        self.single_back_row = self._switch(
            g, "Track List on Card Back", lambda: out().single_back,
            lambda v: setattr(out(), "single_back", v),
            "Single card: print the track list on its back, seen inside the lid when the case is open")
        self.single_back_row.connect("notify::active", lambda *_: None if self._loading else self.refresh_preview_keys())
        tb = self.tray_back_row = self._switch(
            g, "Print Tray Card Inside", lambda: out().tray_back, lambda v: setattr(out(), "tray_back", v),
            "Art on the back of the tray card, seen through a clear tray under the disc (two-sided)")
        tb.connect("notify::active", lambda *_: None if self._loading else self.refresh_preview_keys())

        g = text_group = Adw.PreferencesGroup(title="Text")
        page.add(g)
        self._combo(g, "Font", [(f, f) for f in families()], lambda: st().font,
                    lambda v: setattr(st(), "font", v), subtitle="Any TrueType font on this computer",
                    setup=_font_list)
        self._combo(g, "Text Effect", [(k, v) for k, v in TEXT_EFFECTS],
                    lambda: st().text_effect, lambda v: setattr(st(), "text_effect", v),
                    subtitle="Keeps text readable on busy art")
        row = Adw.ActionRow(title="Effect Colour", subtitle="Of the outline or box, frosted tint or scrim")
        btn = Gtk.ColorDialogButton(dialog=Gtk.ColorDialog(with_alpha=False), valign=Gtk.Align.CENTER)
        btn.connect("notify::rgba", lambda b, _p: self._edit(
            lambda: setattr(st(), "effect_color", _rgba_hex(b.get_rgba()))))
        row.add_suffix(btn)
        row.set_activatable_widget(btn)
        g.add(row)
        self._loaders.append(lambda: btn.set_rgba(_rgba(st().effect_color)))
        self._combo(g, "Box Corners", [("rounded", "Rounded"), ("square", "Square")],
                    lambda: st().box_shape, lambda v: setattr(st(), "box_shape", v),
                    subtitle="For the box and frosted box")
        strength = Adw.ActionRow(title="Effect Strength", subtitle="For the frosted box, blur and scrim")
        sadj, sbox = _percent_slider(180)
        sadj.connect("value-changed", lambda a: self._edit(
            lambda: setattr(st(), "effect_strength", round(a.get_value()) / 100)))
        strength.add_suffix(sbox)
        g.add(strength)
        self._loaders.append(lambda: sadj.set_value(round(st().effect_strength * 100)))
        dim = Adw.ActionRow(title="Darken Art Behind Text")
        scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 0.9, 0.05)
        scale.set_size_request(180, -1)
        scale.set_valign(Gtk.Align.CENTER)
        scale.connect("value-changed", lambda s: self._edit(
            lambda: setattr(st(), "image_dim", round(s.get_value(), 2))))
        dim.add_suffix(scale)
        g.add(dim)
        self._loaders.append(lambda: scale.set_value(st().image_dim))

        g = colour_group = Adw.PreferencesGroup(title="Colours")
        page.add(g)
        self.theme_row = Adw.ComboRow(title="Theme", subtitle="Sets all three colours",
                                      model=Gtk.StringList.new(["Custom"] + list(THEMES)))
        self.theme_row.connect("notify::selected", self._on_theme)
        g.add(self.theme_row)
        self.color_buttons = {}
        for key, title in (("background", "Background"), ("text", "Text"), ("accent", "Accent")):
            row = Adw.ActionRow(title=title)
            btn = Gtk.ColorDialogButton(dialog=Gtk.ColorDialog(with_alpha=False), valign=Gtk.Align.CENTER)
            btn.connect("notify::rgba", lambda b, _p, k=key: self._edit(
                lambda: (setattr(st(), k, _rgba_hex(b.get_rgba())), self._sync_title_bar())))
            row.add_suffix(btn)
            row.set_activatable_widget(btn)
            g.add(row)
            self.color_buttons[key] = btn
            self._loaders.append(lambda b=btn, k=key: b.set_rgba(_rgba(getattr(st(), k))))

        self._build_design_group(page)
        self._build_booklet_pages(page)

        # where each setting is shown: its piece, or Global if it's used on all of them
        cover = {"card_front", "booklet_outside", "slim"}
        discs = {"disc_labels", "disc_print"}
        everywhere = {"global"}
        added = {f"booklet_{n}" for n in range(4, BOOKLET_SIZES[-1], 2)}
        self._piece_settings = [
            (cover_group, cover),
            (disc_group, discs),
            (self.contents_group, {"booklet_outside"}),
            (self.tracklist_group, set(self.TRACK_PIECES)),
            (tray_credits_row, {"standard_tray"}), (album_credits_row, {"standard_tray"}),
            (credits_row, {"booklet_inside"}),
            (case_group, everywhere | {"card_front", "card_back", "booklet_outside", "booklet_inside",
                                       "standard_tray", "tray_back"} | added),
            (self.case_row, everywhere),
            (self.front_row, everywhere | {"card_front", "card_back", "booklet_outside", "booklet_inside"}),
            (self.booklet_pages_row, everywhere | added | {"booklet_outside", "booklet_inside"}),
            (self.single_back_row, {"card_front", "card_back"}),
            (self.tray_back_row, everywhere | {"standard_tray", "tray_back"}),
        ] + [(g, added) for g in self._page_groups] + [(w, everywhere) for w in (text_group, colour_group, everywhere_group, self.design_group)]
        self._sync_piece_settings()

    def _build_booklet_pages(self, page):
        """The settings of the two added booklet pages in the preview: picture, heading and text."""
        self._page_groups, self._page_widgets = [], []
        for side in (0, 1):
            g = Adw.PreferencesGroup()
            page.add(g)
            pic_row = Adw.ActionRow(title="Picture", use_markup=False)
            pic = Gtk.Image(pixel_size=48, margin_top=6, margin_bottom=6)
            pic_row.add_prefix(pic)
            choose = Gtk.Button(icon_name="document-open-symbolic", tooltip_text="Choose Image…",
                                valign=Gtk.Align.CENTER, css_classes=["flat"])
            choose.connect("clicked", lambda *_, i=side: self._choose_image(
                self._spread_page(i).image, lambda path, pg=self._spread_page(i): self._set_page_image(pg, path)))
            clear = Gtk.Button(icon_name="edit-clear-symbolic", tooltip_text="Remove Image",
                               valign=Gtk.Align.CENTER, css_classes=["flat"])
            clear.connect("clicked", lambda *_, i=side: self._set_page_image(self._spread_page(i), ""))
            adjust = Gtk.Button(icon_name="document-edit-symbolic", tooltip_text="Move and Zoom",
                                valign=Gtk.Align.CENTER, css_classes=["flat"])
            adjust.connect("clicked", lambda *_, i=side: self._adjust_page_image(i))
            pic_row.add_suffix(adjust)
            pic_row.add_suffix(choose)
            pic_row.add_suffix(clear)
            drop = Gtk.DropTarget.new(Gio.File, Gdk.DragAction.COPY)

            def dropped(_t, f, _x, _y, i=side):
                path = _path_of(f)
                if not path or Path(path).is_dir():
                    return False
                self._set_page_image(self._spread_page(i), path)
                return True
            drop.connect("drop", dropped)
            pic_row.add_controller(drop)
            g.add(pic_row)
            heading = Adw.EntryRow(title="Heading")
            heading.connect("changed", lambda e, i=side: self._edit(
                lambda: setattr(self._spread_page(i), "heading", e.get_text())))
            g.add(heading)
            tv = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=10, bottom_margin=10, left_margin=12,
                              right_margin=12, accepts_tab=False, tooltip_text="Lyrics, notes ...")
            buf = tv.get_buffer()
            buf.connect("changed", lambda b, i=side: self._edit(lambda: (
                setattr(self._spread_page(i), "text", b.get_text(b.get_start_iter(), b.get_end_iter(), False)),
                self._sync_page_fit(i))))
            sw = Gtk.ScrolledWindow(child=tv, min_content_height=170, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                    margin_top=12, overflow=Gtk.Overflow.HIDDEN, css_classes=["card"])
            g.add(sw)
            self._page_groups.append(g)
            self._page_widgets.append((pic_row, pic, (adjust, clear), heading, buf))

    def _spread_page(self, side: int):
        """The added booklet page on the left (0) or right (1) of the spread in the preview."""
        n = self._piece_key.removeprefix("booklet_")
        return self.proj.booklet_page((int(n) if n.isdigit() else 4) + side)

    def _adjust_page_image(self, side):
        pg, n = self._spread_page(side), int(self._piece_key[8:]) + side

        def apply(crop):
            pg.crop = crop or []
            self._load_booklet_pages()
            self.changed()
        self._crop_dialog(f"Page {n} Picture", pg.image, pg.crop, [page_frame(self.proj, n)], apply)

    def _set_page_image(self, pg, path):
        if path != pg.image:
            pg.crop = []
        pg.image = path
        self._load_booklet_pages()
        self.changed()

    def _sync_page_fit(self, side):
        fits = page_text_fits(self.proj, self._spread_page(side))
        self._page_groups[side].set_description(
            "" if fits else "The text is too long for the page, so its end is cut off. Move some to another page.")

    def _load_booklet_pages(self):
        if not self._piece_key.removeprefix("booklet_").isdigit():
            return
        was, self._loading = self._loading, True
        try:
            for side, (row, pic, buttons, heading, buf) in enumerate(self._page_widgets):
                pg = self._spread_page(side)
                self._page_groups[side].set_title(
                    f"Page {int(self._piece_key[8:]) + side} ({('Left', 'Right')[side]})")
                tex = _thumbnail(pg.image, crop=pg.crop) if pg.image else None
                if tex:
                    pic.set_from_paintable(tex)
                else:
                    pic.set_from_icon_name("image-missing-symbolic" if pg.image else "image-x-generic-symbolic")
                row.set_subtitle(Path(pg.image).name if pg.image else "Fills the page; darkened behind text")
                buttons[0].set_sensitive(tex is not None)
                buttons[1].set_sensitive(bool(pg.image))
                if heading.get_text() != pg.heading:
                    heading.set_text(pg.heading)
                if buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False) != pg.text:
                    buf.set_text(pg.text)
                self._sync_page_fit(side)
        finally:
            self._loading = was

    def _bar_mm_attr(self) -> str:
        """The disc bar's width setting: the straight bar and the curved one keep their own."""
        return "disc_arc_mm" if self.proj.style.disc_text_curved else "disc_bar_mm"

    def _sync_disc_bar(self):
        """Show the disc bar's and accent ring's settings while they are in use."""
        st = self.proj.style
        self.disc_text_mm_row.set_visible(st.disc_text_curved)
        self.disc_bar_color_row.set_visible(st.disc_bar)
        self.disc_bar_mm_row.set_visible(st.disc_bar)
        for row in self.disc_arc_rows:
            row.set_visible(st.disc_bar and st.disc_text_curved)
        self.disc_ring_row.set_visible(st.disc_hub_ring)
        was, self._loading = self._loading, True
        try:
            self.disc_bar_mm_row.set_value(getattr(st, self._bar_mm_attr()))
        finally:
            self._loading = was

    def _sync_title_bar(self):
        """Show the title bar's colour (the background, until one is chosen) when it is in use."""
        st = self.proj.style
        self.title_bar_row.set_sensitive(st.title_on_front)
        self.bar_color_row.set_visible(st.title_bar)
        self.bar_color_row.set_sensitive(st.title_on_front)
        was, self._loading = self._loading, True
        try:
            self.bar_color_btn.set_rgba(_rgba(st.title_bar_color or st.background))
        finally:
            self._loading = was

    # ---------------------------------------------------------------- saved designs
    def _build_design_group(self, page):
        g = Adw.PreferencesGroup(
            title="Design",
            description="The style settings of every piece, and every element you changed in the preview, "
                        "saved under a name to use on other albums.")
        self.design_group = g
        page.add(g)
        row = Adw.ActionRow(title="Saved Designs")
        self.design_dd = Gtk.DropDown(valign=Gtk.Align.CENTER)
        row.add_suffix(self.design_dd)
        apply = Gtk.Button(label="Apply", valign=Gtk.Align.CENTER,
                           tooltip_text="Use this design on the open album")
        apply.connect("clicked", lambda *_: self._apply_design())
        row.add_suffix(apply)
        self.design_delete = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER,
                                        tooltip_text="Delete this saved design", css_classes=["flat"])
        self.design_delete.connect("clicked", lambda *_: self._delete_design())
        row.add_suffix(self.design_delete)
        self.design_apply = apply
        g.add(row)
        save = Adw.ButtonRow(title="Save Design As…", start_icon_name="document-save-symbolic")
        save.connect("activated", lambda *_: self._save_design_dialog())
        g.add(save)
        row = Adw.ActionRow(title="New Albums Start With",
                            subtitle="When you open an album folder or start a new album")
        self.new_design_dd = Gtk.DropDown(valign=Gtk.Align.CENTER)
        self.new_design_dd.connect("notify::selected", self._on_new_design)
        row.add_suffix(self.new_design_dd)
        g.add(row)
        self.elements_row = Adw.ActionRow(title="Element Changes")
        btn = Gtk.Button(label="Reset", valign=Gtk.Align.CENTER,
                         tooltip_text="Put every element back where and how the design draws it")
        btn.connect("clicked", lambda *_: self._confirm(
            "Reset All Elements?", "Every element you moved or formatted in the preview goes back to "
            "normal. Colours, font and the other style settings stay.", "Reset",
            self._reset_elements))
        self.elements_reset = btn
        self.elements_row.add_suffix(btn)
        g.add(self.elements_row)
        reset = Adw.ButtonRow(title="Reset Design to Default…", start_icon_name="edit-undo-symbolic")
        reset.connect("activated", lambda *_: self._confirm(
            "Reset the Design?", "Colours, font, the style settings of every piece and every element change go "
            "back to Disc Design's defaults for this album. Saved designs aren't changed.", "Reset",
            self._reset_design))
        g.add(reset)
        self._loaders.append(self._refresh_design_rows)
        self._refresh_design_lists()

    def _refresh_design_rows(self):
        n = len(self.proj.style.elements)
        self.elements_row.set_subtitle(f"{n} element{'s' if n != 1 else ''} changed" if n else
                                       "None: click an element in the preview to change it")
        self.elements_reset.set_sensitive(bool(n))

    def _refresh_design_lists(self, select: str | None = None):
        names = list_designs()
        self._design_names = names
        self.design_dd.set_model(Gtk.StringList.new(names or ["No saved designs"]))
        if select in names:
            self.design_dd.set_selected(names.index(select))
        for w in (self.design_dd, self.design_apply, self.design_delete):
            w.set_sensitive(bool(names))
        self._new_design_loading = True
        try:
            self._new_design_keys = ["", OWN_STYLE] + names
            self.new_design_dd.set_model(Gtk.StringList.new(
                ["The open album's look", "The style in Preferences"] + names))
            cur = AppSettings.load().new_album_design
            self.new_design_dd.set_selected(self._new_design_keys.index(cur) if cur in self._new_design_keys else 0)
        finally:
            self._new_design_loading = False

    def _selected_design(self) -> str | None:
        i = self.design_dd.get_selected()
        names = getattr(self, "_design_names", [])
        return names[i] if 0 <= i < len(names) else None

    def _on_new_design(self, dd, _p):
        if getattr(self, "_new_design_loading", False):
            return
        i = dd.get_selected()
        prefs = AppSettings.load()
        prefs.new_album_design = self._new_design_keys[i] if 0 <= i < len(self._new_design_keys) else ""
        if prefs.new_album_design == OWN_STYLE and not prefs.default_style:
            prefs.default_style = Project.from_dict(self.proj.to_dict()).style.__dict__
        try:
            prefs.save()
        except OSError as e:
            self.toast(f"Couldn't save that: {e}")

    def _set_style(self, style: Style, message: str):
        self._select(None)
        self.proj.style = style
        self.load_into_ui(keep_dirty=True)
        self.changed()
        self.toast(message)

    def _apply_design(self):
        name = self._selected_design()
        data = load_design(name) if name else None
        if data is None:
            self.toast("That design can't be read.")
            return
        self._set_style(Style.from_dict(data), f"Applied “{name}”.")

    def _delete_design(self):
        name = self._selected_design()
        if not name:
            return

        def do():
            delete_design(name)
            prefs = AppSettings.load()
            if prefs.new_album_design == name:
                prefs.new_album_design = ""
                prefs.save()
            self._refresh_design_lists()
            self.toast(f"Deleted “{name}”.")
        self._confirm(f"Delete “{name}”?", "Albums that already use it keep their look.", "Delete", do)

    def _save_design_dialog(self):
        dlg = Adw.AlertDialog(heading="Save Design",
                              body="Saves the colours, font, text settings and element changes of "
                                   "this album, to apply to other albums.")
        entry = Gtk.Entry(placeholder_text="Name", activates_default=True,
                          text=self._selected_design() or (self.proj.title or ""))
        dlg.set_extra_child(entry)
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("save", "Save")
        dlg.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)
        dlg.set_default_response("save")
        dlg.set_close_response("cancel")

        def sync(*_):
            dlg.set_response_enabled("save", bool(entry.get_text().strip()))
        entry.connect("changed", sync)
        sync()

        def done(d, res):
            if d.choose_finish(res) != "save":
                return
            name = entry.get_text().strip()
            try:
                replaced = save_design(name, Style.from_dict(self.proj.style.__dict__).__dict__)
            except OSError as e:
                self.toast(f"Couldn't save the design: {e}")
                return
            self._refresh_design_lists(select=name)
            self.toast(f"Updated “{name}”." if replaced else f"Saved “{name}”.")
        dlg.choose(self, None, done)
        entry.grab_focus()

    def _reset_elements(self):
        st = Style.from_dict(self.proj.style.__dict__)
        st.elements = {}
        self._set_style(st, "Every element is back to normal.")

    def _reset_design(self):
        self._set_style(Style(), "The design is back to the defaults.")

    def _confirm(self, heading, body, action, fn):
        dlg = Adw.AlertDialog(heading=heading, body=body)
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("ok", action)
        dlg.set_response_appearance("ok", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_close_response("cancel")
        dlg.choose(self, None, lambda d, res: fn() if d.choose_finish(res) == "ok" else None)

    def _on_theme(self, row, _p):
        i = row.get_selected()
        if self._loading or i <= 0:
            return
        bg, fg, ac = THEMES[list(THEMES)[i - 1]]
        for k, v in (("background", bg), ("text", fg), ("accent", ac)):
            self.color_buttons[k].set_rgba(_rgba(v))

    # ---------------------------------------------------------------- print
    def _build_print_page(self):
        page = self._page("print", "Print", "printer-symbolic")
        self._was_sheets = False

        def page_changed(*_):
            mode = self._sheet_mode()
            if mode != self._was_sheets:   # into or out of the sheet preview, or between Print and Cut
                self._was_sheets = mode
                if getattr(self, "piece_bar", None) is not None:
                    self.refresh_preview_keys()
        self.pages.connect("notify::visible-child-name", page_changed)
        out = lambda: self.proj.output
        self._printer_rows, self._job_groups, self._paper_rows, self._duplex_rows = {}, {}, {}, {}

        # ---- inserts: what both paper jobs below have in common
        g = Adw.PreferencesGroup(title="Inserts", description="For all the paper pieces. Each has its own "
                                                              "printer and paper below.")
        page.add(g)
        pieces = Adw.ExpanderRow(title="Pieces")
        g.add(pieces)
        self._pieces_row = pieces
        piece_rows = self._piece_rows = {}

        def setter(v, k):
            keep = set(out().pieces) - {k} | ({k} if v else set())
            if v:   # a case gets either the standard insert pieces or the slim insert, never both
                keep -= {"standard_front", "standard_tray"} if k == "slim" else {"slim"}
            out().pieces = [p for p in PIECES if p in keep]
            if v and out().case_type and (k == "slim") != (out().case_type == "slim"):
                out().case_type = "slim" if k == "slim" else "clear"   # the piece needs the other case
                self._sync_case()
            GLib.idle_add(self._refresh_keys_once)
            for other, row in piece_rows.items():
                if other != k and row.get_active() != (other in keep):
                    row.set_active(other in keep)
            self._update_pieces_summary()
        for key in INSERT_PIECES:
            piece_rows[key] = self._switch(_Rows(pieces), PIECES[key], lambda k=key: k in out().pieces,
                                           lambda v, k=key: setter(v, k),
                                           "Instead of the standard case pieces" if key == "slim" else "")
        self._loaders.append(self._update_pieces_summary)
        self.share_row = self._switch(
            g, "Front Card and Tray Card on One Sheet", lambda: out().share_sheets,
            lambda v: (setattr(out(), "share_sheets", v), GLib.idle_add(self._refresh_keys_once)),
            "Where both fit, and both get the same paper. Off: each has its own")
        self.marks_row = self._combo(
            g, "Marks", MARKS, lambda: "reg" if out().cut_marks else ("crop" if out().crop_marks else "none"),
            self._set_marks, subtitle="Registration marks are needed to cut the sheets out on the Cameo")
        manual = Adw.ExpanderRow(title="Two-Sided by Hand",
                                 subtitle="Print side 1, put the sheet back in, print side 2")
        g.add(manual)
        self.manual_duplex_row = manual
        m = _Rows(manual)
        self._switch(m, "Rotate Booklet Inside 180°", lambda: out().inside_rotate_180,
                     lambda v: setattr(out(), "inside_rotate_180", v),
                     "If the booklet test's side 2 came out upside down")
        manual.add_row(Adw.ButtonRow(title="Booklet Duplex Test…", start_icon_name="printer-symbolic",
                                     action_name="win.duplex-test"))
        self._switch(m, "Rotate Card Backs 180°", lambda: out().card_back_rotate_180,
                     lambda v: setattr(out(), "card_back_rotate_180", v),
                     "If the card test's side 2 came out upside down")
        manual.add_row(Adw.ButtonRow(title="Card Duplex Test…", start_icon_name="printer-symbolic",
                                     action_name="win.duplex-test-cards"))
        more = Adw.ExpanderRow(title="Bleed", subtitle="Artwork past the cut line")
        g.add(more)
        self._spin(_Rows(more), "Bleed", 0, 6, 0.5, 1, lambda: out().bleed_mm,
                   lambda v: setattr(out(), "bleed_mm", v), "Millimetres")

        # ---- the front and the tray card: a printer and paper each
        g = self._job_group(page, "front", "Booklet", "")
        self._paper_settings(g, "front", lambda: out().paper, lambda v: setattr(out(), "paper", v))
        g = self._job_group(page, "tray", "Tray Card", "")
        self._paper_settings(g, "tray", lambda: out().tray_paper or out().paper,
                             lambda v: setattr(out(), "tray_paper", v))

        # ---- disc labels: Avery 8692 sheets
        g = self._job_group(page, "labels", "Disc Labels", "Avery 8692 label sheets")
        self._combo(g, "Label Position", LABEL_POSITIONS, lambda: out().label_position,
                    lambda v: setattr(out(), "label_position", v),
                    subtitle="Print one label, and use the sheet's other one next time")
        self._spin(g, "Sheets", 1, 20, 1, 0, lambda: out().label_copies,
                   lambda v: setattr(out(), "label_copies", int(v)))
        align = Adw.ExpanderRow(title="Alignment",
                                subtitle="Print the calibration sheet on plain paper, hold it over a label "
                                         "sheet against a window and measure (ticks are 1 mm)")
        g.add(align)
        a = _Rows(align)
        self._spin(a, "Offset X", -10, 10, 0.5, 1, lambda: out().label_offset_x_mm,
                   lambda v: setattr(out(), "label_offset_x_mm", v), "Millimetres, + moves right")
        self._spin(a, "Offset Y", -10, 10, 0.5, 1, lambda: out().label_offset_y_mm,
                   lambda v: setattr(out(), "label_offset_y_mm", v), "Millimetres, + moves down")
        align.add_row(Adw.ButtonRow(title="Save Calibration Sheet…", start_icon_name="document-save-symbolic",
                                    action_name="win.calibration"))

        # ---- printable discs: the disc tray
        g = self._job_group(page, "discs", "Disc",
                            "Inkjet-printable discs in the disc tray. Send the job, then load the tray when "
                            "the printer asks")
        types = [(t[0], t[1]) for t in DISC_TYPES] + [("custom", "Custom")]
        self.disc_type_row = self._combo(
            g, "Disc", types, lambda: disc_type_of(out()),
            lambda v: apply_disc_choice(out(), v),
            subtitle="Sets the printable area and surface; change them below for other discs",
            after=self._disc_type_chosen)
        self._spin(g, "Copies of Each Disc", 1, 50, 1, 0, lambda: out().disc_copies,
                   lambda v: setattr(out(), "disc_copies", int(v)))
        self.disc_media_row = self._combo(
            g, "Disc Surface", DISC_MEDIA, lambda: out().disc_media,
            lambda v: setattr(out(), "disc_media", v),
            subtitle="Sets which tone correction the print gets",
            after=self._sync_disc_type)
        self.disc_tone_row = self._spin(
            g, "Tone Correction", 0, 100, 5, 0, lambda: round(out().disc_tone * 100),
            lambda v: setattr(out(), "disc_tone", v / 100),
            "Percent: lightens glossy discs, which print dark, and darkens matte ones. The preview shows the result")
        self.disc_tone_row.connect("notify::value", lambda *_: None if self._loading else self._show_disc())
        size = Adw.ExpanderRow(title="Disc Size", subtitle="Nothing prints outside the printable ring")
        g.add(size)
        z = _Rows(size)
        self.disc_outer_row = self._spin(
            z, "Printable Diameter", *DISC_OUTER_RANGE, 0.5, 1, lambda: out().disc_outer_mm,
            lambda v: setattr(out(), "disc_outer_mm", v), "Millimetres (disc: 120)")
        self.disc_inner_row = self._spin(
            z, "Hub Diameter", *DISC_INNER_RANGE, 0.5, 1, lambda: out().disc_inner_mm,
            lambda v: setattr(out(), "disc_inner_mm", v),
            "Unprinted centre, millimetres: 24 for hub-printable discs, about 41 for others")
        for row in (self.disc_outer_row, self.disc_inner_row):
            row.connect("notify::value", lambda *_: None if self._loading else self._sync_disc_type())
        align = Adw.ExpanderRow(title="Alignment", subtitle="Print the test on a spare disc, scan it and measure")
        g.add(align)
        a = _Rows(align)
        self.disc_x_row = self._spin(a, "Offset X", -5, 5, 0.05, 2, lambda: out().disc_offset_x_mm,
                                     lambda v: setattr(out(), "disc_offset_x_mm", v), "Millimetres, + moves right")
        self.disc_y_row = self._spin(a, "Offset Y", -5, 5, 0.05, 2, lambda: out().disc_offset_y_mm,
                                     lambda v: setattr(out(), "disc_offset_y_mm", v),
                                     "Millimetres, + moves down (away from TOP on the test)")
        for title, icon, action in (("Print Alignment Test on Disc", "printer-symbolic", "win.print-disc-test"),
                                    ("Measure Offsets from Scan…", "scanner-symbolic", "win.disc-align-scan"),
                                    ("Measure Offsets from Scan Image…", "image-x-generic-symbolic",
                                     "win.disc-align-image")):
            align.add_row(Adw.ButtonRow(title=title, start_icon_name=icon, action_name=action))
        self._refresh_printer_rows()
        self.load_printers()

    def _paper_settings(self, g, job, getter, setter):
        """The paper a job prints on: its type and tray as the printer names them, and its size."""
        for kind, title, subtitle in (("MediaType", "Paper Type", "Sets how the printer lays down ink"),
                                      ("InputSlot", "Paper Source", "")):
            row = Adw.ComboRow(title=title, subtitle=subtitle, visible=False)
            row.connect("notify::selected", lambda r, _p, k=kind: self._on_paper_chosen(job, k, r))
            g.add(row)
            self._paper_rows[job, kind] = row
        self._combo(g, "Paper Size", PAPERS, getter,
                    lambda v: (setter(v), GLib.idle_add(self._refresh_keys_once)))
        row = Adw.SwitchRow(title="Print Both Sides Automatically",
                            subtitle="This printer turns the sheet over. Some can't with thick or photo paper")
        row.set_active(getattr(AppSettings.load(), self.DUPLEX_PREFS[job]))
        row.connect("notify::active", lambda r, _p: self._on_auto_duplex(job, r))
        g.add(row)
        self._duplex_rows[job] = row

    DUPLEX_PREFS = {"front": "auto_duplex", "tray": "auto_duplex_tray"}

    def paper_choices(self, job, kind) -> list[tuple[str, str]]:
        """What the job's printer offers as its paper type or source ([]: nothing to choose)."""
        found = getattr(self, "_papers", {}).get(getattr(AppSettings.load(), f"printer_{job}"), {}).get(kind, [])
        return [("", "Printer's Default")] + found if len(found) > 1 else []

    def set_paper(self, job, kind, value):
        prefs = AppSettings.load()
        mine = {**prefs.printer_paper.get(job, {}), kind: value}
        try:
            AppSettings.update(printer_paper={**prefs.printer_paper, job: {k: v for k, v in mine.items() if v}})
        except OSError as e:
            self.toast(f"Couldn't save that: {e}")

    def paper_options(self, job) -> dict:
        """The job's paper as print options, leaving out what its printer doesn't have."""
        mine = AppSettings.load().printer_paper.get(job, {})
        return {k: mine[k] for k in ("MediaType", "InputSlot")
                if mine.get(k) and mine[k] in dict(self.paper_choices(job, k))}

    def _on_paper_chosen(self, job, kind, row):
        choices, i = self.paper_choices(job, kind), row.get_selected()
        if not getattr(self, "_printers_loading", False) and i < len(choices):
            self.set_paper(job, kind, choices[i][0])

    def _refresh_paper_rows(self):
        was, self._printers_loading = getattr(self, "_printers_loading", False), True
        try:
            for (job, kind), row in self._paper_rows.items():
                choices = self.paper_choices(job, kind)
                row.set_visible(bool(choices))
                row.set_model(Gtk.StringList.new([name for _, name in choices]))
                keys, cur = [k for k, _ in choices], self.paper_options(job).get(kind, "")
                if cur in keys:
                    row.set_selected(keys.index(cur))
        finally:
            self._printers_loading = was

    def _job_group(self, page, job, title, description):
        """A print job's group: its printer and a Print button."""
        g = Adw.PreferencesGroup(title=title, description=description)
        btn = Gtk.Button(label="Print", valign=Gtk.Align.CENTER, action_name=f"win.print-{job}",
                         tooltip_text=f"Print the {title.lower()} now")
        btn.add_css_class("suggested-action")
        btn.add_css_class("pill")
        g.set_header_suffix(btn)
        page.add(g)
        row = Adw.ComboRow(title="Printer")
        row.connect("notify::selected", lambda r, _p, j=job: self._on_printer_chosen(j, r))
        g.add(row)
        self._printer_rows[job], self._job_groups[job] = row, g
        return g

    def _update_pieces_summary(self):
        names = [PIECE_NAMES[k] for k in INSERT_PIECES if k in self.proj.output.pieces]
        self._pieces_row.set_subtitle(", ".join(names) if names else "None: turn one on to print inserts")

    def _set_marks(self, v):
        o = self.proj.output
        o.cut_marks, o.crop_marks = v == "reg", v == "crop"
        if getattr(self, "regmark_row", None) is not None:
            self._loading = True
            try:
                self.regmark_row.set_active(o.cut_marks)
            finally:
                self._loading = False
            self.refresh_cut_sheets()

    # ---------------------------------------------------------------- printers
    def load_printers(self):
        """List the printers CUPS knows, in the background."""
        from . import ipp

        def work():
            try:
                res, err = ipp.printers(), None
            except Exception as e:
                res, err = [], e
            GLib.idle_add(done, res, err, {p.name: ipp.paper_choices(p.name) for p in res})

        def done(res, err, papers):
            self._printers, self._printers_err, self._papers = res, err, papers
            self._refresh_printer_rows()
            return False
        threading.Thread(target=work, daemon=True).start()

    def _printer(self, name):
        return next((p for p in getattr(self, "_printers", []) if p.name == name), None)

    def _refresh_printer_rows(self):
        prefs = AppSettings.load()
        printers = getattr(self, "_printers", None)
        self._printer_keys = {}
        self._printers_loading = True
        try:
            for job, row in self._printer_rows.items():
                cur = getattr(prefs, f"printer_{job}")
                names = [p.name for p in printers or []]
                keys = [""] + names + ([cur] if cur and cur not in names else [])
                labels = ["Ask each time"] + [p.label for p in printers or []] + \
                    ([f"{cur} (not found)"] if cur and cur not in names else [])
                self._printer_keys[job] = keys
                row.set_model(Gtk.StringList.new(labels))
                row.set_selected(keys.index(cur) if cur in keys else 0)
                self._printer_subtitle(job, row, cur)
        finally:
            self._printers_loading = False
        self._refresh_paper_rows()
        self._update_duplex_rows()

    def _printer_subtitle(self, job, row, name):
        err = getattr(self, "_printers_err", None)
        if getattr(self, "_printers", None) is None:
            row.set_subtitle("Looking for printers…")
        elif err is not None and not name:
            row.set_subtitle("Can't list the printers, so the print dialog asks")
        elif not name:
            row.set_subtitle("The print dialog opens to choose")
        else:
            pr = self._printer(name)
            bits = ([pr.model] if pr and pr.model else []) + (
                ["prints both sides"] if pr and pr.duplex and job in self.DUPLEX_PREFS else []) + (
                ["stopped"] if pr and pr.state == 5 else []) + ([] if pr else ["not connected"])
            row.set_subtitle(", ".join(bits))

    def _on_printer_chosen(self, job, row):
        if getattr(self, "_printers_loading", False):
            return
        keys = self._printer_keys.get(job, [""])
        i = row.get_selected()
        name = keys[i] if 0 <= i < len(keys) else ""
        prefs = AppSettings.load()
        setattr(prefs, f"printer_{job}", name)
        try:
            prefs.save()
        except OSError as e:
            self.toast(f"Couldn't save that: {e}")
        self._printer_subtitle(job, row, name)
        self._refresh_paper_rows()
        self._update_duplex_rows()

    def _auto_duplex(self, job) -> bool:
        """The job prints both sides by itself: a two-sided printer is chosen and allowed to."""
        if job == "inserts":        # the sheets to cut: shown as the front's printer prints them
            job = "front"
        if job not in self.DUPLEX_PREFS:
            return False
        prefs = AppSettings.load()
        pr = self._printer(getattr(prefs, f"printer_{job}"))
        return bool(pr and pr.duplex and getattr(prefs, self.DUPLEX_PREFS[job]))

    def _update_duplex_rows(self):
        prefs, o = AppSettings.load(), self.proj.output
        on = set(job_pieces(self.proj, "inserts"))
        two = {"front": "standard_front" in on and (o.standard_front != "single" or o.single_back),
               "tray": "standard_tray" in on and o.tray_back}     # the jobs with something on the back
        if shares_sheets(o):
            two["front"] = two["front"] or two["tray"]
        for job, row in self._duplex_rows.items():
            pr = self._printer(getattr(prefs, f"printer_{job}"))
            row.set_visible(bool(pr and pr.duplex and two[job]))
        self.manual_duplex_row.set_visible(any(two[j] and not self._auto_duplex(j) for j in two))

    def _on_auto_duplex(self, job, row):
        try:
            AppSettings.update(**{self.DUPLEX_PREFS[job]: row.get_active()})
        except OSError:
            pass
        self._update_duplex_rows()

    # ---------------------------------------------------------------- cut (Silhouette Cameo)
    def _build_cut_page(self):
        page = self._page("cut", "Cut", "edit-cut-symbolic")
        out = lambda: self.proj.output
        g = Adw.PreferencesGroup(
            title="Print &amp; Cut",
            description="Cut the printed inserts out on a Silhouette Cameo and crease their fold lines. "
                        "Print the inserts with registration marks (Print page), then put the printed sheet "
                        "on a 12×12 in cutting mat with the black square at the top-left and load it.")
        page.add(g)
        def set_reg(v):
            out().cut_marks = v
            self._loading = True
            try:            # the Print page's Marks setting shows the same thing
                self.marks_row.set_selected([k for k, _ in MARKS].index(
                    "reg" if v else ("crop" if out().crop_marks else "none")))
            finally:
                self._loading = False
        self.regmark_row = self._switch(
            g, "Registration Marks", lambda: out().cut_marks, set_reg,
            "Print Silhouette marks on the sheets to cut (crop marks are left off)")
        self.regmark_row.connect("notify::active", lambda *_: None if self._loading else self.refresh_cut_sheets())

        g = Adw.PreferencesGroup(title="Cutter")
        page.add(g)
        self.cutter_row = Adw.ActionRow(title="Silhouette Cameo", subtitle="Bluetooth: not checked yet")
        self.cutter_spinner = Adw.Spinner(visible=False)
        self.cutter_row.add_suffix(self.cutter_spinner)
        find = Gtk.Button(label="Find", valign=Gtk.Align.CENTER,
                          tooltip_text="Look for the cutter over Bluetooth and check it answers")
        find.connect("clicked", lambda *_: self.find_cutter())
        self.cutter_row.add_suffix(find)
        g.add(self.cutter_row)
        test = Adw.ActionRow(title="Test Sheet", subtitle="A test cut and fold lines at five forces, on a printed "
                             "sheet with registration marks. Print it, then cut it")
        for label, action, tip in (("Print…", "win.print-test-sheet", "Print the test sheet"),
                                   ("Cut…", "win.cut-test-sheet", "Cut the printed test sheet")):
            test.add_suffix(Gtk.Button(label=label, action_name=action, valign=Gtk.Align.CENTER, tooltip_text=tip))
        g.add(test)

        g = Adw.PreferencesGroup(
            title="Blade (Tool 1)",
            description="Choosing a material fills in the settings below. Only heavy glossy photo paper "
                        "is tested so far; for any other, cut the test sheet first: the triangle "
                        "should lift out cleanly and the mat stay unscored.")
        page.add(g)
        from .cutter import MATERIALS, TESTED_MATERIALS
        rows = {}

        def apply_material():
            m = MATERIALS.get(out().cut_material)
            if not m:
                return
            if out().cut_material not in TESTED_MATERIALS:
                self.toast("Untested starting point: cut the test sheet first", timeout=6)
            _, mat, force, speed, depth, passes, fold, fold_force = m
            rows["mat"].set_selected([k for k, _ in CUT_MATS].index(mat))
            for key, v in (("force", force), ("speed", speed), ("depth", depth), ("passes", passes)):
                rows[key].set_value(v)
            if fold and "fold" in rows:
                rows["fold"].set_selected([k for k, _ in CREASE_MODES].index(fold))
                rows["fold_force"].set_value(fold_force)
        mrow = self._combo(g, "Material", [("custom", "Custom")] + [(k, v[0]) for k, v in MATERIALS.items()],
                           lambda: out().cut_material, lambda v: setattr(out(), "cut_material", v),
                           after=apply_material)
        mrow.set_use_subtitle(True)     # the full name as the subtitle: beside the title it gets cut off
        rows["mat"] = self._combo(g, "Cutting Mat", CUT_MATS, lambda: out().cut_mat,
                                  lambda v: setattr(out(), "cut_mat", v), after=lambda: self._no_emboss(rows))
        rows["force"] = self._spin(g, "Force", 1, 33, 1, 0, lambda: out().cut_force,
                                   lambda v: setattr(out(), "cut_force", int(v)))
        rows["speed"] = self._spin(g, "Speed", 1, 30, 1, 0, lambda: out().cut_speed,
                                   lambda v: setattr(out(), "cut_speed", int(v)))
        rows["depth"] = self._spin(g, "AutoBlade Depth", 0, 10, 1, 0, lambda: out().cut_depth,
                                   lambda v: setattr(out(), "cut_depth", int(v)),
                                   "0 leaves the blade as it is (manual blades)")
        rows["passes"] = self._spin(g, "Passes", 1, 4, 1, 0, lambda: out().cut_passes,
                                    lambda v: setattr(out(), "cut_passes", int(v)))
        self._spin(g, "Nudge Right", -20, 20, 0.5, 1, lambda: out().cut_offset_x,
                   lambda v: setattr(out(), "cut_offset_x", float(v)), "Move every cut right (negative: left), mm")
        self._spin(g, "Nudge Down", -20, 20, 0.5, 1, lambda: out().cut_offset_y,
                   lambda v: setattr(out(), "cut_offset_y", float(v)), "Move every cut down (negative: up), mm")

        g = Adw.PreferencesGroup(
            title="Fold Lines",
            description="Creased before cutting, with a light blade score. The embossing tool needs "
                        "Silhouette's embossing mat, which isn't supported yet: on cutting mats it drags "
                        "the mat until it skips or locks up.")
        page.add(g)
        rows["fold"] = self._combo(g, "Crease With", CREASE_MODES, lambda: out().crease_mode,
                                   lambda v: setattr(out(), "crease_mode", v),
                                   after=lambda: self._no_emboss(rows))
        self._spin(g, "Embossing Tool Holder", 1, 2, 1, 0, lambda: out().crease_holder,
                   lambda v: setattr(out(), "crease_holder", int(v)), "Tool 2 keeps the blade in tool 1")
        rows["fold_force"] = self._spin(g, "Crease Force", 1, 33, 1, 0, lambda: out().crease_force,
                                        lambda v: setattr(out(), "crease_force", int(v)))
        self._spin(g, "Crease Speed", 1, 30, 1, 0, lambda: out().crease_speed,
                   lambda v: setattr(out(), "crease_speed", int(v)))

        self.cut_group = Adw.PreferencesGroup(title="Sheets to Cut")
        page.add(self.cut_group)
        self._cut_rows = []
        self._cut_sheets = []
        self._cut_gen = 0
        self.pages.connect("notify::visible-child-name",
                           lambda *_: self.refresh_cut_sheets() if self.pages.get_visible_child_name() == "cut" else None)

    def _cut_batch(self) -> list[Project]:
        """A copy of the album to lay out for cutting."""
        return [Project.from_dict(self.proj.to_dict())]

    def refresh_cut_sheets(self):
        if not self.loaded:
            return
        from .cutter import cut_sheets
        batch = self._cut_batch()
        self._cut_gen += 1
        gen = self._cut_gen

        def work():
            try:
                res, err = cut_sheets(batch), None
            except Exception as e:
                res, err = [], e
            GLib.idle_add(done, res, err)

        def done(sheets, err):
            if gen != self._cut_gen:
                return False
            for r in self._cut_rows:
                self.cut_group.remove(r)
            self._cut_rows = []
            self._cut_sheets = sheets
            marks = self.proj.output.cut_marks
            self.cut_group.set_description(
                (f"Error: {err}" if err else
                 "The insert sheets, as they print." +
                 ("" if marks else " Turn on Registration Marks and print them again before cutting.")))
            for sh in sheets:
                row = Adw.ActionRow(title=f"Sheet {sh.page}: {sh.title}", use_markup=False, activatable=True)
                row.connect("activated", lambda _r, x=sh: self._show_sheet(x.page))
                row.set_subtitle(sh.summary + ("  ⚠ " + "; ".join(sh.problems) if sh.problems else ""))
                dry = Gtk.Button(icon_name="document-save-symbolic", valign=Gtk.Align.CENTER,
                                 tooltip_text="Save the cutter commands (dry run)")
                dry.add_css_class("flat")
                dry.connect("clicked", lambda _b, x=sh: self.save_cut_commands(x))
                row.add_suffix(dry)
                btn = Gtk.Button(label="Cut", valign=Gtk.Align.CENTER, sensitive=marks and not sh.problems)
                btn.add_css_class("suggested-action")
                btn.connect("clicked", lambda _b, x=sh: self.cut_sheet(x))
                row.add_suffix(btn)
                self.cut_group.add(row)
                self._cut_rows.append(row)
            if self._sheet_mode() == "cut":
                self.canvas.lines = self._cut_lines(self.canvas.page)
                self.canvas.queue_draw()
            return False
        threading.Thread(target=work, daemon=True).start()

    def _settings(self):
        from .cutter import CutSettings
        return CutSettings.from_output(self.proj.output)

    def find_cutter(self):
        from .cutter import Cameo, CutterError, scan
        self.cutter_spinner.set_visible(True)
        self.cutter_row.set_subtitle("Looking for the cutter over Bluetooth…")
        want = self.proj.output.cutter

        def work():
            try:
                found = scan()
                if not found:
                    raise CutterError("No Silhouette cutter found. Is it on and in range? "
                                      "Close Silhouette Studio/Go on other devices.")
                name = next((n for n, a in found if want and want.lower() in (n.lower(), a.lower())), found[0][0])
                with Cameo(name, log=lambda *_: None) as cam:
                    info = f"{cam.version()} · {cam.tool_names()} · {cam.status()}"
                GLib.idle_add(done, name, info, None)
            except Exception as e:
                GLib.idle_add(done, None, None, e)

        def done(name, info, err):
            self.cutter_spinner.set_visible(False)
            if err:
                self.cutter_row.set_subtitle(f"Not connected: {err}")
                return False
            self.proj.output.cutter = name
            self.cutter_row.set_title(name)
            self.cutter_row.set_subtitle(f"Connected over Bluetooth · {info}")
            self.changed()
            return False
        threading.Thread(target=work, daemon=True).start()

    def _no_emboss(self, rows):
        """The embossing tool only goes with the embossing mat (cutter.check_settings): else the score."""
        from .cutter import emboss_allowed
        o = self.proj.output
        if o.crease_mode == "emboss" and not emboss_allowed(o.cut_mat):
            o.crease_mode = "score"
            rows["fold"].set_selected([k for k, _ in CREASE_MODES].index("score"))
            self.toast("The embossing tool needs the embossing mat, which isn't supported yet: fold lines "
                       "use a light blade score", timeout=8)

    def _cut_job(self, build):
        """build() for a cut job, or None with the reason shown."""
        from .cutter import CutterError
        try:
            return build()
        except CutterError as e:
            self.toast(str(e), timeout=10)
            return None

    def save_cut_commands(self, sheet):
        from .cutter import build_job, job_text
        cmds = self._cut_job(lambda: build_job(sheet, self._settings()))
        if cmds is None:
            return
        text = job_text(cmds)
        dlg = Gtk.FileDialog(title="Save Cutter Commands", initial_name=f"cut-page-{sheet.page}.txt")

        def done(d, res):
            try:
                path = _path_of(d.save_finish(res))
            except GLib.Error:
                return
            if path:
                Path(path).write_text(text)
                self.toast(f"Saved {Path(path).name}")
        dlg.save(self, None, done)

    def cut_sheet(self, sheet):
        from .cutter import MATERIALS, build_job
        cmds = self._cut_job(lambda: build_job(sheet, self._settings()))
        if cmds is None:
            return
        o = self.proj.output
        material = MATERIALS.get(o.cut_material, ("custom settings",))[0]
        self._confirm_cut(
            f"Cut Page {sheet.page}?",
            f"{sheet.title}: {sheet.summary}.\n\nPut the printed page {sheet.page} face up on the 12×12 in mat, "
            "black square at the top-left corner, and load the mat with the arrow button.\n\n"
            f"The blade is set for: {material}, force {o.cut_force}, depth {o.cut_depth}. If this sheet is on "
            "other paper, cancel and change the Material first."
            + ("\n\nFold lines are creased with the embossing tool in tool "
               f"{self.proj.output.crease_holder}, so have it fitted." if sheet.creases and
               self.proj.output.crease_mode == "emboss" else ""),
            cmds, f"page {sheet.page}")

    def print_test_sheet(self):
        """The cut test sheet, to the inserts printer (or through the print dialog)."""
        from .cutter import render_test_sheet
        paper = self.proj.output.paper
        produce = lambda out, pages=None: render_test_sheet(out, paper, pages=pages)  # noqa: E731
        printer = AppSettings.load().printer_front
        note = " Then put it on the mat with the black square at the top-left and press Cut next to Test Sheet."
        if printer:
            self._send_to_printer(printer, "Cut test sheet", produce, False, self.paper_options("front"), note)
            return
        a4 = paper == "a4"
        self._print_pdf("Cut test sheet", produce,
                        Gtk.PaperSize.new(Gtk.PAPER_NAME_A4 if a4 else Gtk.PAPER_NAME_LETTER),
                        {"PPDName": "A4" if a4 else "Letter", "Name": "iso_a4" if a4 else "na_letter"},
                        sent_msg="Sent to {printer}." + note)

    def cut_test_sheet(self):
        from .cutter import TEST_CREASE_FORCES, build_test_sheet
        st = self._settings()
        cmds = self._cut_job(lambda: build_test_sheet(st, self.proj.output.paper))
        if cmds is None:
            return
        how = {"emboss": f"the embossing tool in holder {st.crease_holder}",
               "score": "a light blade score", "perforate": "perforation"}.get(st.crease_mode)
        folds = (f"creases its fold lines with {how} at forces "
                 f"{', '.join(map(str, TEST_CREASE_FORCES))} (printed by each line), then ") if how else ""
        self._confirm_cut(
            "Cut the Test Sheet?",
            "Put the printed test sheet on the mat with the black square at the top-left, and load the "
            f"mat. The Cameo finds the registration marks, {folds}cuts the square, the triangle and the "
            "strip out.",
            cmds, "test sheet")

    def _confirm_cut(self, heading, body, cmds, what):
        dlg = Adw.AlertDialog(heading=heading, body=body)
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("cut", "Cut")
        dlg.set_response_appearance("cut", Adw.ResponseAppearance.SUGGESTED)
        dlg.set_default_response("cut")
        dlg.set_close_response("cancel")
        dlg.connect("response", lambda _d, r: self._run_cut(cmds, what) if r == "cut" else None)
        dlg.present(self)

    def _run_cut(self, cmds, what):
        from .cutter import Cameo
        cancel = threading.Event()
        bar = Gtk.ProgressBar(show_text=True, text="Connecting…")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, margin_top=24, margin_bottom=24,
                      margin_start=24, margin_end=24)
        box.append(bar)
        stop = Gtk.Button(label="Stop", halign=Gtk.Align.CENTER)
        stop.add_css_class("pill")
        stop.add_css_class("destructive-action")
        stop.connect("clicked", lambda *_: (cancel.set(), bar.set_text("Stopping…")))
        box.append(stop)
        tv = Adw.ToolbarView(content=box)
        tv.add_top_bar(Adw.HeaderBar(show_end_title_buttons=False))
        dlg = Adw.Dialog(title=f"Cutting – {what}", content_width=420, can_close=False, child=tv)
        dlg.present(self)
        device = self.proj.output.cutter

        def progress(f, msg):
            GLib.idle_add(lambda: (bar.set_fraction(f), msg and bar.set_text(msg), False)[2])

        def work():
            try:
                with Cameo(device, log=lambda *_: None) as cam:
                    cam.run(cmds, progress, cancel)
                err = None
            except Exception as e:
                err = e
            GLib.idle_add(finish, err)

        def finish(err):
            dlg.set_can_close(True)
            dlg.close()
            if err:
                self.toast(f"Cut stopped: {err}", timeout=8)
            else:
                done = what if what.startswith("page") else f"the {what}"   # "page 1", "the test sheet"
                self.toast(f"Finished {done}. The mat has been unloaded.", timeout=6)
            return False
        threading.Thread(target=work, daemon=True).start()

    # ---------------------------------------------------------------- burn
    def _build_burn_page(self):
        page = self._page("burn", "Burn", "media-optical-symbolic")
        out = lambda: self.proj.output
        g = Adw.PreferencesGroup(
            title="Audio CD",
            description="Burn the album's own audio files to a CD-R that plays in any CD player. The "
                        "files are decoded to CD audio (44.1 kHz, 16-bit) and written in one pass, "
                        "with the album and track titles as CD-TEXT.")
        page.add(g)
        self.burn_album_row = Adw.ActionRow(title="Album")
        g.add(self.burn_album_row)
        self.burn_disc_row = Adw.ComboRow(title="Disc", model=Gtk.StringList.new(["Disc 1"]), visible=False)
        self.burn_disc_row.connect("notify::selected", lambda *_: self.refresh_burn())
        g.add(self.burn_disc_row)

        g = Adw.PreferencesGroup(title="Drive")
        page.add(g)
        self.burn_drive_row = Adw.ActionRow(title="CD Writer", subtitle="Not checked yet")
        self.burn_spinner = Adw.Spinner(visible=False)
        self.burn_drive_row.add_suffix(self.burn_spinner)
        check = Gtk.Button(label="Check", valign=Gtk.Align.CENTER,
                           tooltip_text="Look for the CD writer and the disc in it")
        check.connect("clicked", lambda *_: self.check_drive())
        self.burn_drive_row.add_suffix(check)
        g.add(self.burn_drive_row)
        self._combo(g, "Write Speed", BURN_SPEEDS, lambda: out().burn_speed,
                    lambda v: setattr(out(), "burn_speed", v), "Slower can suit cheap or old discs")

        g = Adw.PreferencesGroup(title="Disc Layout")
        page.add(g)
        self._combo(g, "Between Tracks", BURN_GAPS, lambda: out().burn_gap,
                    lambda v: setattr(out(), "burn_gap", v),
                    "No pause keeps live albums and DJ mixes seamless")
        self._switch(g, "CD-TEXT", lambda: out().burn_cd_text, lambda v: setattr(out(), "burn_cd_text", v),
                     "Album and track titles for players and car stereos that show them")
        self.burn_sim_row = Adw.SwitchRow(title="Simulate Only",
                                          subtitle="Run the whole burn with the laser off: nothing is written")
        g.add(self.burn_sim_row)

        self.burn_group = Adw.PreferencesGroup(title="Burn")
        page.add(self.burn_group)
        self.burn_info_row = Adw.ActionRow(title="", subtitle="")
        self.burn_group.add(self.burn_info_row)
        self.burn_btn = Adw.ButtonRow(title="Burn CD…", start_icon_name="media-optical-symbolic")
        self.burn_btn.add_css_class("suggested-action")
        self.burn_btn.connect("activated", lambda *_: self.confirm_burn())
        self.burn_group.add(self.burn_btn)
        self._drive = None            # (device, name)
        self._burn_status = None      # burn.DiscStatus
        self.pages.connect("notify::visible-child-name",
                           lambda *_: self.refresh_burn(check=True)
                           if self.pages.get_visible_child_name() == "burn" else None)

    def _burn_plan(self):
        from .burn import BurnError, plan_disc
        i = self.burn_disc_row.get_selected() if self.burn_disc_row.get_visible() else 0
        try:
            return plan_disc(self.proj, min(i, len(self.proj.discs) - 1))
        except BurnError:
            return None

    def refresh_burn(self, check=False):
        if not hasattr(self, "burn_info_row") or not self.loaded:
            return
        p = self.proj
        self.burn_album_row.set_title(" - ".join(x for x in (p.artist, p.title) if x) or "Untitled album")
        self.burn_album_row.set_subtitle(p.source_folder or "Not imported from a folder")
        n = len(p.discs)
        if self.burn_disc_row.get_model().get_n_items() != n:
            sel = self.burn_disc_row.get_selected()
            self.burn_disc_row.set_model(Gtk.StringList.new(
                [f"Disc {d.number}" + (f" – {d.title}" if d.title else "") for d in p.discs]))
            self.burn_disc_row.set_selected(min(sel, n - 1))
        self.burn_disc_row.set_visible(n > 1)
        plan = self._burn_plan()
        if plan is None:
            return
        s = int(round(plan.seconds))
        self.burn_info_row.set_title(f"{len(plan.tracks)} tracks · {s // 60}:{s % 60:02d}")
        notes = plan.problems or plan.warnings
        ok = not plan.problems
        if self._burn_status is not None:
            if not self._burn_status.present or not self._burn_status.blank:
                ok = False
                notes = notes + ["Put a blank CD-R in the drive and press Check."]
            elif self._burn_status.capacity and plan.seconds > self._burn_status.capacity:
                ok = False
                notes = notes + ["The album is longer than the disc in the drive holds."]
        elif not self._drive:
            ok = False
        self.burn_info_row.set_subtitle(GLib.markup_escape_text(" ".join(notes) or "Ready to burn"))
        self.burn_btn.set_sensitive(ok)
        if check and self._drive is None:
            self.check_drive()

    def check_drive(self):
        from .burn import disc_status, find_drives
        self.burn_spinner.set_visible(True)
        self.burn_drive_row.set_subtitle("Looking for the drive…")
        want = self.proj.output.burn_device

        def work():
            try:
                drives = find_drives()
                if not drives:
                    raise RuntimeError("No CD writer found")
                d = next((d for d in drives if d.device == want), drives[0])
                GLib.idle_add(done, (d.device, d.name), disc_status(d.device), None)
            except Exception as e:
                GLib.idle_add(done, None, None, e)

        def done(drive, disc, err):
            self.burn_spinner.set_visible(False)
            self._drive, self._burn_status = drive, disc
            if err:
                self.burn_drive_row.set_title("CD Writer")
                self.burn_drive_row.set_subtitle(GLib.markup_escape_text(str(err)))
            else:
                self.burn_drive_row.set_title(GLib.markup_escape_text(drive[1]))
                self.burn_drive_row.set_subtitle(GLib.markup_escape_text(f"{drive[0]} · {disc.text}"))
            self.refresh_burn()
            return False
        threading.Thread(target=work, daemon=True).start()

    def confirm_burn(self):
        plan = self._burn_plan()
        if plan is None or not self._drive:
            return
        sim = self.burn_sim_row.get_active()
        dlg = Adw.AlertDialog(
            heading="Simulate the Burn?" if sim else "Burn the CD?",
            body=(f"{plan.performer} – {plan.title}, {len(plan.tracks)} tracks, to the disc in "
                  f"{self._drive[1]}. "
                  + ("The laser stays off: the disc isn't changed." if sim else
                     "A CD-R can only be written once. Don't use the drive until it's finished.")))
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("burn", "Simulate" if sim else "Burn")
        dlg.set_response_appearance("burn", Adw.ResponseAppearance.SUGGESTED)
        dlg.set_default_response("burn")
        dlg.set_close_response("cancel")
        dlg.connect("response", lambda _d, r: self._run_burn(plan, sim) if r == "burn" else None)
        dlg.present(self)

    def _run_burn(self, plan, sim):
        from .burn import BurnSettings, burn
        o = self.proj.output
        st = BurnSettings(device=self._drive[0], speed=o.burn_speed, gap=o.burn_gap,
                          cd_text=o.burn_cd_text, simulate=sim, eject=True)
        cancel = threading.Event()
        bar = Gtk.ProgressBar(show_text=True, text="Preparing the audio…")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, margin_top=24, margin_bottom=24,
                      margin_start=24, margin_end=24)
        box.append(bar)
        stop = Gtk.Button(label="Stop", halign=Gtk.Align.CENTER)
        stop.add_css_class("pill")
        stop.add_css_class("destructive-action")
        stop.connect("clicked", lambda *_: (cancel.set(), bar.set_text("Stopping…")))
        box.append(stop)
        tv = Adw.ToolbarView(content=box)
        tv.add_top_bar(Adw.HeaderBar(show_end_title_buttons=False))
        dlg = Adw.Dialog(title="Simulating" if sim else "Burning", content_width=420, can_close=False, child=tv)
        dlg.present(self)
        self.proj.output.burn_device = self._drive[0]

        def progress(f, msg):
            GLib.idle_add(lambda: (bar.set_fraction(f), msg and bar.set_text(msg), False)[2])

        def work():
            try:
                burn(plan, st, progress, cancel)
                err = None
            except Exception as e:
                err = e
            GLib.idle_add(finish, err)

        def finish(err):
            dlg.set_can_close(True)
            dlg.close()
            self._burn_status = None
            if err:
                self.toast(f"Burn stopped: {err}", timeout=8)
            else:
                self.toast("Simulation finished: the disc would burn fine." if sim
                           else f"Burned {plan.title}. The disc has been ejected.", timeout=6)
            self.check_drive()
            return False
        threading.Thread(target=work, daemon=True).start()

    # ---------------------------------------------------------------- preview
    HINT = ("Click any text or part of the design to format it; drag it, or use the arrow keys, to move it. "
            "Scroll to zoom; drag empty space to pan.")

    def _build_preview(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.add_css_class("view")
        # over the preview's corner, so that they never push the piece bar aside
        self.preview_spinner = Adw.Spinner(visible=False)
        self.zoom_btn = Gtk.Button(label="100%", visible=False, valign=Gtk.Align.CENTER,
                                   tooltip_text="Zoomed in: click (or Ctrl+0) to see the whole piece",
                                   css_classes=["osd"])
        self.zoom_btn.connect("clicked", lambda *_: self._reset_zoom())
        corner = Gtk.Box(spacing=8, halign=Gtk.Align.END, valign=Gtk.Align.START, margin_top=8, margin_end=12)
        corner.append(self.preview_spinner)
        corner.append(self.zoom_btn)
        self.preview_error = Gtk.Label(wrap=True, visible=False, margin_top=12, css_classes=["error"])
        box.append(self.preview_error)
        self.canvas = PreviewCanvas()
        self.canvas.set_margin_start(18)
        self.canvas.set_margin_end(18)
        self.canvas.set_margin_top(18)
        self.canvas.set_margin_bottom(6)
        self.canvas.set_cursor(Gdk.Cursor.new_from_name("default"))
        drag = Gtk.GestureDrag()
        drag.connect("drag-begin", self._on_canvas_press)
        drag.connect("drag-update", self._on_canvas_drag)
        drag.connect("drag-end", self._on_canvas_release)
        self.canvas.add_controller(drag)
        motion = Gtk.EventControllerMotion()
        motion.connect("motion", self._on_canvas_motion)
        motion.connect("leave", lambda *_: self._set_hover(None))
        self.canvas.add_controller(motion)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._on_canvas_key)
        self.canvas.add_controller(keys)
        scroll = Gtk.EventControllerScroll(flags=Gtk.EventControllerScrollFlags.VERTICAL)
        scroll.connect("scroll", self._on_canvas_scroll)
        self.canvas.add_controller(scroll)
        self._scroll_motion = (None, None)
        motion.connect("motion", lambda _c, x, y: setattr(self, "_scroll_motion", (x, y)))
        pan = Gtk.GestureDrag(button=Gdk.BUTTON_MIDDLE)   # middle button: pan anywhere
        pan.connect("drag-begin", lambda *_: setattr(self, "_pan_start", self.canvas.pan))
        pan.connect("drag-update", lambda _g, dx, dy: self.canvas.pan_by(dx, dy, self._pan_start))
        self.canvas.add_controller(pan)
        dbl = Gtk.GestureClick()
        dbl.connect("pressed", self._on_canvas_click)
        self.canvas.add_controller(dbl)
        area = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True)
        area.append(self.canvas)
        hint = self.preview_hint = Gtk.Label(label=self.HINT, wrap=True, margin_bottom=10, margin_start=18,
                         margin_end=18, css_classes=["dim-label", "caption"])
        area.append(hint)
        area.set_vexpand(True)
        over = Gtk.Overlay(child=area)
        over.add_overlay(corner)
        box.append(over)
        self._pkeys = []
        self.refresh_preview_keys()
        return box

    def _sheet_mode(self) -> str:
        """On the Print and Cut pages the preview shows the sheets as they go to the printer
        ("print": every job's; "cut": the inserts', with the cut lines). Else ""."""
        if getattr(self, "pages", None) is None:
            return ""
        name = self.pages.get_visible_child_name()
        return name if name in ("print", "cut") else ""

    def _sheet_keys(self, mode) -> list[tuple[str, str]]:
        pages = getattr(self, "_job_pages", None) or {}
        keys = []
        for job in (["inserts"] if job_pieces(self.proj, "inserts") else []) if mode == "cut" else \
                project_jobs(self.proj):
            name = job_name(self.proj, job)
            labels = pages.get(job) or [("…", False)]
            for i, (lab, back) in enumerate(labels):
                if mode == "cut":       # named as in the list of sheets; a back is cut with its front
                    if not back:
                        keys.append((f"job:{job}:{i + 1}", f"Sheet {i + 1}: {lab}"))
                    continue
                n = f" {i + 1} of {len(labels)}" if len(labels) > 1 else ""
                if lab.startswith(f"{name} pages "):
                    lab = lab[len(name) + 1:]
                keys.append((f"job:{job}:{i + 1}", name if f"{name}{n}".lower() == lab.lower()
                             else f"{name}{n}: {lab}"))
        return keys or [("job:inserts:1", "Inserts: none turned on")]

    @staticmethod
    def _short_label(key, label) -> str:
        """A print sheet's name for the piece bar (the full one is its tooltip)."""
        if not key.startswith("job:"):
            return label
        head, _, name = label.partition(": ")
        job, n = key.split(":")[1:]
        if job in ("inserts", "front", "tray"):
            name = (name if name not in ("", "…") else head).removeprefix("Back of the sheet: ")
            return name[:1].upper() + name[1:]
        return JOBS[job] + (f" {n}" if " of " in head else "")

    def _current_job(self) -> str:
        """The print job of what the preview is showing."""
        dd = getattr(self, "piece_bar", None)
        keys = getattr(self, "_pkeys", None) or []
        i = dd.get_selected() if dd is not None else 0
        key = keys[i][0] if i < len(keys) else ""
        if key.startswith("job:"):
            return key.split(":")[1]
        return {"disc_labels": "labels", "disc_print": "discs"}.get(key, "front")

    # what Print does for a piece: button label, name, job, and the pieces of a paper job
    PRINT_TARGETS = {
        "booklet": ("Print Booklet", "Booklet", "front", ["standard_front"]),
        "card": ("Print Front Card", "Front Card", "front", ["standard_front"]),
        "tray": ("Print Tray Card", "Tray Card", "tray", ["standard_tray"]),
        "slim": ("Print Slim Insert", "Slim Insert", "front", ["slim"]),
        "labels": ("Print Disc Labels", "Disc Labels", "labels", None),
        "discs": ("Print Disc", "Disc", "discs", None),
    }
    PIECE_TARGETS = {"booklet_outside": "booklet", "booklet_inside": "booklet", "card_front": "card",
                     "card_back": "card", "standard_tray": "tray", "tray_back": "tray", "slim": "slim",
                     "disc_labels": "labels", "disc_print": "discs"}

    def _print_target(self) -> str:
        """What Ctrl+P prints now: a key of PRINT_TARGETS, "all" (Global, or the Album or Burn page), or
        "job:<job>" (on the Print and Cut pages, the job whose sheet is shown)."""
        if self._full_view():
            return "all"
        keys = getattr(self, "_pkeys", None) or []
        i = self.piece_bar.get_selected()
        key = keys[i][0] if 0 <= i < len(keys) else "global"
        if key.startswith("job:"):
            _, job, n = key.split(":")
            if job == "inserts":        # the Cut page numbers the front's and tray card's sheets together
                job = "front" if int(n) <= front_page_count(self.proj) else "tray"
            return f"job:{job}"
        return self._piece_target(key) or "all"

    def _piece_target(self, key) -> str:
        return self.PIECE_TARGETS.get(key) or ("booklet" if key.startswith("booklet_") else "")

    def _targets(self) -> list[str]:
        """The things this project can print, in order."""
        return list(dict.fromkeys(self._piece_target(k) for k, _ in preview_keys(self.proj)))

    def _update_export_menu(self):
        """Put what this project can export in the header's Export menu."""
        btn = getattr(self, "export_btn", None)
        if btn is None:
            return
        btn.set_sensitive(self.loaded)
        jobs = project_jobs(self.proj)
        items = [(f"{job_name(self.proj, job)} PDF…", f"win.export-{job}") for job in jobs]
        if "front" in jobs and "tray" in jobs:
            items.append(("All Inserts PDF…", "win.export-inserts"))
        if getattr(self, "_export_items", None) == items:
            return
        self._export_items = items
        menu = Gio.Menu()
        for label, action in items:
            menu.append(label, action)
        btn.set_menu_model(menu)

    def _sync_hints(self):
        """Tooltips that name a shortcut, as it is set now."""
        now = shortcuts.current()
        for widget, tip, action in self._hints + [
                (self.zoom_btn, "Zoomed in: click to see the whole piece", "win.zoom-fit")]:
            keys = accel_text(now.get(action, []))
            widget.set_tooltip_text(tip + (f" ({keys})" if keys else ""))

    def print_selected(self):
        target = self._print_target()
        if target == "all":
            self.print_all()
        elif target.startswith("job:"):
            self.print_job(target[4:])
        else:
            self.print_target(target)

    def print_target(self, target, then=None):
        if target in self._targets():
            _, _, job, pieces = self.PRINT_TARGETS[target]
            self.print_job(job, pieces=pieces, then=then)

    def export_selected(self):
        target = self._print_target()
        if target in self.PRINT_TARGETS:
            self.export_target(target)
        elif target.startswith("job:") and self._sheet_mode() == "print":
            self.export_job(target[4:])
        else:
            self.export_job("inserts")

    def export_target(self, target):
        if target in self._targets():
            _, name, job, pieces = self.PRINT_TARGETS[target]
            self.export_job(job, pieces, name if pieces else "")

    def _print_all_jobs(self) -> list[tuple[str, str, str, bool]]:
        """(job, title, where it goes, whether to print it) for everything the project has."""
        prefs, out = AppSettings.load(), []
        for job in project_jobs(self.proj):
            name = getattr(prefs, f"printer_{job}")
            pr = self._printer(name)
            out.append((job, job_name(self.proj, job), (pr.label if pr else name) or "The print dialog asks for a printer", True))
        return out

    def print_all(self):
        """Everything in the project, one job after another; first a list of what will print."""
        if not self.loaded:
            return
        jobs = self._print_all_jobs()
        dlg = Adw.AlertDialog(heading="Print All?", body="Each goes to its own printer, one after another.")
        box = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])
        rows = []
        for job, title, where, on in jobs:
            row = Adw.SwitchRow(title=title, subtitle=where, active=on, use_markup=False)
            row.connect("notify::active", lambda *_: dlg.set_response_enabled(
                "print", any(r.get_active() for _, r in rows)))
            box.append(row)
            rows.append((job, row))
        dlg.set_extra_child(box)
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("print", "Print")
        dlg.set_response_appearance("print", Adw.ResponseAppearance.SUGGESTED)
        dlg.set_default_response("print")
        dlg.set_close_response("cancel")
        dlg.set_response_enabled("print", any(on for *_, on in jobs))
        dlg.rows = rows

        def chosen(_d, r):
            if r == "print":
                self._print_in_turn([job for job, row in rows if row.get_active()])
        dlg.connect("response", chosen)
        self.print_all_dialog = dlg
        dlg.present(self)

    def _print_in_turn(self, jobs, before=""):
        """Each job once the one before it was sent, stopping where the paper has to be changed.
        A cancelled or failed one stops the rest."""
        if not jobs:
            return
        job = jobs[0]

        def go():
            self.print_job(job, then=lambda: self._print_in_turn(jobs[1:], job))
        if before and self._needs_paper_change(before, job):
            self._ask_paper_change(before, job, go)
        else:
            go()

    def _needs_paper_change(self, before, job) -> bool:
        """Both go to the same printer, and not from different trays or on the same type of paper."""
        prefs = AppSettings.load()
        a, b = (getattr(prefs, f"printer_{j}") for j in (before, job))
        if not a or a != b or "discs" in (before, job):   # the dialog asks, or the disc tray does
            return False
        if "labels" in (before, job):
            return True
        pa, pb = self.paper_options(before), self.paper_options(job)
        slots = pa.get("InputSlot", ""), pb.get("InputSlot", "")
        if slots[0] != slots[1] and all(x not in ("", "Auto") for x in slots):
            return False
        return not pa.get("MediaType") or pa.get("MediaType") != pb.get("MediaType")

    def _ask_paper_change(self, before, job, go):
        name = getattr(AppSettings.load(), f"printer_{job}")
        pr = self._printer(name)
        kind = "Avery 8692 label sheets" if job == "labels" else dict(self.paper_choices(job, "MediaType")).get(
            self.paper_options(job).get("MediaType", ""), "") or "the paper"
        if kind == "Printer's Default":
            kind = "the paper"
        dlg = Adw.AlertDialog(
            heading="Change the Paper?",
            body=f"When the {job_name(self.proj, before)} has finished printing, load {kind} for the "
                 f"{job_name(self.proj, job)} in {pr.label if pr else name}.")
        dlg.add_response("cancel", "Cancel the Rest")
        dlg.add_response("print", f"Print {job_name(self.proj, job)}")
        dlg.set_response_appearance("print", Adw.ResponseAppearance.SUGGESTED)
        dlg.set_default_response("print")
        dlg.set_close_response("cancel")
        dlg.connect("response", lambda _d, r: go() if r == "print" else None)
        self.paper_dialog = dlg
        dlg.present(self)

    def _piece_picked(self):
        """The user picked a piece above the preview."""
        self._select(None)
        self._reset_zoom()
        self.schedule_preview(0)
        self._update_export_menu()
        self._sync_piece_settings()

    # what to show instead of a piece that the project no longer has
    PIECE_INSTEAD = {"disc_print": ("disc_labels",), "disc_labels": ("disc_print",), "tray_back": ("standard_tray",),
                     "card_front": ("booklet_outside",), "booklet_outside": ("card_front",),
                     "card_back": ("card_front", "booklet_inside"), "booklet_inside": ("card_back", "card_front")}

    def _sync_piece_settings(self):
        """Show the Style page's settings for the piece in the preview, and only those."""
        if getattr(self, "_piece_settings", None) is None or self._sheet_mode():
            return
        i = self.piece_bar.get_selected()
        if not 0 <= i < len(self._pkeys):
            return
        key, label = self._pkeys[i]
        for widget, pieces in self._piece_settings:
            widget.set_visible(key in pieces)
        if key in ("disc_labels", "disc_print"):    # a disc has a track list only if asked for
            self.tracklist_group.set_visible(self.proj.style.disc_show_tracks)
        o = self.proj.output
        if "standard_front" not in o.pieces or o.standard_front != "booklet":
            self.booklet_pages_row.set_visible(False)
        self._sync_credit_rows()
        if key != self._piece_key:
            self._piece_key = key
            self.style_page.set_description(
                "Global settings, used on every piece." if key == "global" else
                f"Settings for: {label}. Fonts, colours and the case are under Global.")
            self.style_page.scroll_to_top()
        was, self._loading = self._loading, True    # the track list settings are the piece's own
        try:
            for fn in self._track_loaders:
                fn()
            self._load_booklet_pages()
        finally:
            self._loading = was

    def _sync_credit_rows(self):
        """Grey out the credit switches while the album has nothing for them to print."""
        tracks = [t for d in self.proj.discs for t in d.tracks]
        details = any(t.credits or t.samples for t in tracks)
        album = any(ln.strip() for ln in self.proj.credits)
        none = {True: "This album has none. Add them on the Album page, under Credits"
                      + (". Samples are under Track Details" if any(t.samples for t in tracks) else ""),
                False: "No track has credits or samples. Add them on the Album page, under Tracks"}
        for row, subtitle, is_album in self._credit_rows:
            has = album if is_album else details
            row.set_sensitive(has)
            row.set_subtitle(subtitle if has else none[is_album])

    # the track list a piece's settings are for (Style.track_layouts)
    TRACK_PIECES = {"standard_tray": "tray", "booklet_inside": "booklet_in", "card_back": "card_back",
                    "slim": "slim", "disc_labels": "disc", "disc_print": "disc"}

    def _track_layout(self):
        return self.proj.style.track_layout(self.TRACK_PIECES.get(self._piece_key, ""))

    def _set_track_layout(self, **values):
        piece = self.TRACK_PIECES.get(self._piece_key)
        if piece:
            tl = self._track_layout()
            for k, v in values.items():
                setattr(tl, k, v)
            self.proj.style.set_track_layout(piece, tl)

    _printing = False

    def _set_printing(self, busy: bool):
        """A job is being sent: the Print buttons wait for it."""
        self._printing = busy
        for name in ("print", "print-all"):
            self.lookup_action(name).set_enabled(self.loaded and not busy)
        self._sync_jobs()

    def _sync_jobs(self):
        """Offer only the print jobs this project has."""
        jobs = project_jobs(self.proj)
        for job, group in getattr(self, "_job_groups", {}).items():
            group.set_visible(job in jobs)
        for job, text in (("front", "The booklet can have thinner paper than the tray card"),
                          ("tray", "Card stock or photo paper holds the spines' folds")):
            if job in getattr(self, "_job_groups", {}):
                name = job_name(self.proj, job)
                self._job_groups[job].set_title(name)
                self._job_groups[job].set_description(text if name in ("Booklet", "Tray Card") else "")
        if getattr(self, "share_row", None) is not None:
            o = self.proj.output
            self.share_row.set_visible(o.standard_front == "single" and
                                       {"standard_front", "standard_tray"} <= set(o.pieces))
            self._update_duplex_rows()
        for job in JOBS:
            for name in (f"print-{job}", f"export-{job}"):
                act = self.lookup_action(name)
                if act:
                    act.set_enabled(self.loaded and job in jobs and not (name.startswith("print") and self._printing))
        act = self.lookup_action("export-inserts")
        if act:
            act.set_enabled(self.loaded and bool(job_pieces(self.proj, "inserts")))

    def refresh_preview_keys(self):
        self._sync_jobs()
        sel = self.piece_bar.get_selected()
        cur = self._pkeys[sel][0] if self._pkeys and sel < len(self._pkeys) else None
        mode = self._sheet_mode()
        if mode:
            self._pkeys = self._sheet_keys(mode)
        else:
            self._pkeys = [("global", "Global")] + preview_keys(self.proj)
        keys = [k for k, _ in self._pkeys]
        want = cur
        if cur not in keys and not mode:    # back from the sheets: the piece shown before them
            want = self._piece_key if cur is None or cur.startswith("job:") else cur
            if want not in keys:
                want = next((k for k in self.PIECE_INSTEAD.get(want, ()) if k in keys), None)
        self.piece_bar.set_items([(self._short_label(k, label), label, PIECE_ICONS.get(
            k.split(":")[1] if k.startswith("job:") else k, "x-office-document-symbolic")) for k, label in self._pkeys],
                                 keys.index(want) if want in keys else 0)
        if cur not in keys:
            self._reset_zoom()
            self.schedule_preview(0)
        self._update_export_menu()
        self._sync_piece_settings()

    def schedule_preview(self, delay=300):
        if self._preview_src:
            GLib.source_remove(self._preview_src)
        self._preview_src = GLib.timeout_add(delay, self._render_preview)

    def _render_preview(self):
        self._preview_src = None
        if self._full_view():
            return False
        i = self.piece_bar.get_selected()
        if not self._pkeys or i >= len(self._pkeys):
            return False
        key = self._pkeys[i][0]
        snap = Project.from_dict(self.proj.to_dict())
        long_edge = self._preview_pixels()
        self._preview_gen += 1
        gen = self._preview_gen
        self.preview_spinner.set_visible(True)

        auto = key.startswith("job:") and self._auto_duplex(key.split(":")[1])
        # printable discs show as they will print, with the tone correction
        adjust = (lambda im: simulate_disc(im, snap.output)) if key == "disc_print" or \
            key.startswith("job:discs:") else None

        shape = max(1, self.canvas.get_width()) / max(1, self.canvas.get_height())

        def work():
            with RENDER_LOCK:       # by the time it's free, a newer preview may be wanted
                if gen == self._preview_gen:
                    draw()

        def draw():
            hits, page, labels = [], [], None
            try:
                if key.startswith("job:"):   # a print job, one sheet of it, as it prints
                    _, job, n = key.split(":")
                    n = int(n)
                    if auto:
                        snap.output.inside_rotate_180 = snap.output.card_back_rotate_180 = False
                    labels = {}
                    for j in dict.fromkeys([job] if job == "inserts" else [job] + project_jobs(snap)):
                        pg: list = []        # every job's sheets, for the list
                        if j == job:
                            data = render_job_preview([snap], j, n, hits=hits, pages=pg)
                        else:
                            render_job_preview([snap], j, 0, pages=pg)
                        labels[j] = [(x["label"], x["side"] == "back") for x in pg]
                    res = pdf_to_texture(data, long_edge=long_edge, page_size=page,
                                         index=min(n, len(labels[job])) - 1, adjust=adjust)
                elif key == "global":
                    res = overview(snap, long_edge, shape, page, hits)
                else:
                    res = pdf_to_texture(render_preview_pdf(snap, key, hits=hits),
                                         long_edge=long_edge, page_size=page, adjust=adjust)
                res, err = (*res, page, hits, labels), None
            except Exception as e:  # keep the UI alive on bad input
                res, err = None, e
            GLib.idle_add(self._show_preview, gen, res, err)
        threading.Thread(target=work, daemon=True).start()
        return False

    def _show_preview(self, gen, res, err):
        if gen != self._preview_gen:
            return False
        self.preview_spinner.set_visible(False)
        if err is not None:
            self.preview_error.set_label(f"Preview failed: {err}")
            self.preview_error.set_visible(True)
            return False
        self.preview_error.set_visible(False)
        data, w, h, page, hits, labels = res
        known = getattr(self, "_job_pages", None) or {}
        if labels is not None and {**known, **labels} != known:
            self._job_pages = {**known, **labels}      # what each job's sheets hold: the piece bar's names
            if self._sheet_mode():
                self.refresh_preview_keys()
        cv = self.canvas
        cv.lines = self._cut_lines(page) if self._sheet_mode() == "cut" else []
        cv.texture = Gdk.MemoryTexture.new(w, h, Gdk.MemoryFormat.R8G8B8, GLib.Bytes.new(data), w * 3)
        cv.page, cv.hits, cv.hover = tuple(page), hits, None
        self.preview_hint.set_label("Everything in this project. Click a piece to work on it."
                                    if hits and hits[0]["id"].startswith("piece:") else self.HINT)
        if cv.selected_album is None and self._sel:
            cv.selected_album = next((h["album"] for h in hits if h["id"] == self._sel), None)
        cv.queue_draw()
        return False

    def _show_sheet(self, n: int):
        """Show sheet *n* of the inserts in the preview."""
        keys = [k for k, _ in self._pkeys]
        key = f"job:inserts:{n}"
        if key in keys:
            self.piece_bar.set_selected(keys.index(key))

    def _show_disc(self):
        """Show the printable disc in the preview (its tone correction is being changed)."""
        if self._current_job() != "discs":
            i = next((i for i, (k, _) in enumerate(self._pkeys)
                      if k == "disc_print" or k.startswith("job:discs:")), None)
            if i is not None:
                self.piece_bar.set_selected(i)

    def _cut_lines(self, page_size) -> list:
        """The cut and fold lines of the sheet being previewed on the Cut page (page points)."""
        i = self.piece_bar.get_selected()
        key = self._pkeys[i][0] if 0 <= i < len(self._pkeys) else ""
        if not key.startswith("job:inserts:") or not self.proj.output.cut_marks:
            return []
        n = int(key.split(":")[2])
        sheet = next((sh for sh in getattr(self, "_cut_sheets", []) if sh.page == n), None)
        if sheet is None:
            return []
        H = page_size[1]
        out = []
        for kind, paths in (("cut", sheet.cuts), ("fold", sheet.creases)):
            for path in paths:
                for (x0, y0), (x1, y1) in zip(path, path[1:]):
                    out.append((kind, x0 * MM, H - y0 * MM, x1 * MM, H - y1 * MM))
        return out

    # ---------------------------------------------------------------- design elements
    def _set_hover(self, hit):
        if hit is not self.canvas.hover:
            self.canvas.hover = hit
            self.canvas.queue_draw()

    def _on_canvas_motion(self, _c, x, y):
        if self.canvas.drag == (0.0, 0.0):
            hit = self.canvas.hit_at(x, y)
            self._set_hover(hit)
            self.canvas.set_cursor(Gdk.Cursor.new_from_name("pointer" if hit else "default"))

    def _on_canvas_press(self, gesture, x, y):
        self.canvas.grab_focus()
        hit = self.canvas.hit_at(x, y)
        self._drag_hit = hit
        self._pan_start = self.canvas.pan
        if hit is None:
            self._select(None)
            return
        if hit["id"].startswith("piece:"):      # the overview: go to that piece
            self._drag_hit = None
            keys = [k for k, _ in self._pkeys]
            key = hit["id"].partition(":")[2]
            if key in keys:
                self.piece_bar.set_selected(keys.index(key))
            return
        self._select(hit["id"], hit["album"])

    def _on_canvas_drag(self, _g, dx, dy):
        if self._drag_hit is None and self.canvas.zoom > 1:   # empty space: pan
            self.canvas.pan_by(dx, dy, self._pan_start)
            self.canvas.set_cursor(Gdk.Cursor.new_from_name("grabbing"))
            return
        if self._drag_hit is not None and (abs(dx) > 3 or abs(dy) > 3 or self.canvas.drag != (0.0, 0.0)):
            self.canvas.drag = (dx, dy)
            self.canvas.set_cursor(Gdk.Cursor.new_from_name("grabbing"))
            self.canvas.queue_draw()

    def _on_canvas_release(self, _g, dx, dy):
        hit, moved = self._drag_hit, self.canvas.drag != (0.0, 0.0)
        self._drag_hit, self.canvas.drag = None, (0.0, 0.0)
        self.canvas.set_cursor(Gdk.Cursor.new_from_name("pointer" if hit else "default"))
        if hit is None or not moved:
            self.canvas.queue_draw()
            return
        k = self.canvas.mapping()[0]
        self._move_selected(hit, dx / k, -dy / k)

    def _move_selected(self, hit, px, py):
        """Move the selected element by (px, py) points on the page."""
        fx, fy = _solve(hit.get("frame", (1, 0, 0, 1)), px, py)

        def move(es):
            es.dx = round(es.dx + fx / MM, 1)
            es.dy = round(es.dy + fy / MM, 1)
        self._fmt_set(move)
        # show it there now; the new render follows
        for h in self.canvas.hits:
            if h["id"] == hit["id"] and h["album"] == hit["album"]:
                x0, y0, x1, y1 = h["box"]
                h["box"] = (x0 + px, y0 + py, x1 + px, y1 + py)
        self.canvas.queue_draw()

    def _preview_pixels(self) -> int:
        """Render size for the preview: sharp at the current zoom (but not huge)."""
        return max(1800, min(9000, int(self.canvas.pixels_needed() * 1.15)))

    def _zoom_changed(self):
        z = self.canvas.zoom
        self.zoom_btn.set_label(f"{round(z * 100)}%")
        self.zoom_btn.set_visible(z > 1.001)
        tex = self.canvas.texture
        if tex is not None and self._preview_pixels() > max(tex.get_width(), tex.get_height()) * 1.1:
            self.schedule_preview(250)   # sharper render for this zoom

    def _reset_zoom(self):
        self.canvas.reset_view()
        self._zoom_changed()

    def _on_canvas_scroll(self, _c, _dx, dy):
        x, y = self._scroll_motion
        self.canvas.zoom_at(1.15 ** (-dy), x, y)
        self._zoom_changed()
        return True

    def _on_canvas_click(self, _g, n, x, y):
        if n == 2 and self.canvas.hit_at(x, y) is None:   # double-click empty space: whole piece
            self._reset_zoom()

    def _on_canvas_key(self, _c, keyval, _code, state):
        if not self._sel:
            return False
        if keyval == Gdk.KEY_Escape:
            self._select(None)
            return True
        prefs = AppSettings.load()
        step = (prefs.nudge_big_mm if state & Gdk.ModifierType.SHIFT_MASK else prefs.nudge_mm) * MM
        d = {Gdk.KEY_Left: (-step, 0), Gdk.KEY_Right: (step, 0),
             Gdk.KEY_Up: (0, step), Gdk.KEY_Down: (0, -step)}.get(keyval)
        if d is None:
            return False
        hit = next((h for h in self.canvas.hits if h["id"] == self._sel), {"id": self._sel, "album": None})
        self._move_selected(hit, *d)
        return True

    def _select(self, eid, album=None):
        self._sel = eid
        self.canvas.selected, self.canvas.selected_album = eid, album
        self.canvas.queue_draw()
        if eid is None:
            self.side.set_visible_child_name("pages")
            return
        self._load_format_panel()
        self.side.set_visible_child_name("element")

    def _fmt_set(self, fn):
        """Change the selected element's ElementStyle with fn(es)."""
        if self._fmt_loading or not self._sel:
            return
        st = self.proj.style
        es = st.element(self._sel)
        fn(es)
        st.set_element(self._sel, es)
        self._load_format_panel()
        self._refresh_design_rows()
        self.changed()

    def _build_format_panel(self):
        self._sel, self._fmt_loading, self._drag_hit = None, False, None
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, width_request=320)
        panel.add_css_class("background")
        head = Gtk.Box(spacing=6, margin_start=12, margin_end=8, margin_top=10, margin_bottom=6)
        self.fmt_title = Adw.WindowTitle(title="", subtitle="", hexpand=True, halign=Gtk.Align.START)
        head.append(self.fmt_title)
        close = Gtk.Button(icon_name="window-close-symbolic", tooltip_text="Done (Esc)",
                           valign=Gtk.Align.CENTER, css_classes=["flat", "circular"])
        close.connect("clicked", lambda *_: self._select(None))
        head.append(close)
        panel.append(head)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, margin_start=12,
                          margin_end=12, margin_bottom=12)
        panel.append(Gtk.ScrolledWindow(child=content, vexpand=True,
                                        hscrollbar_policy=Gtk.PolicyType.NEVER))

        g = Adw.PreferencesGroup()
        content.append(g)
        self.fmt_show = Adw.SwitchRow(title="Show")
        self.fmt_show.connect("notify::active", lambda r, _p: self._fmt_set(
            lambda es: setattr(es, "hidden", not r.get_active())))
        g.add(self.fmt_show)
        self.fmt_size = Adw.SpinRow.new_with_range(20, 400, 5)
        self.fmt_size.set_title("Size")
        self.fmt_size.set_subtitle("Percent of its normal size")
        self.fmt_size.connect("notify::value", lambda r, _p: self._fmt_set(
            lambda es: setattr(es, "scale", round(r.get_value() / 100, 2))))
        g.add(self.fmt_size)

        g = Adw.PreferencesGroup(title="Text")
        content.append(g)
        self._fmt_fonts = [""] + families()
        self.fmt_font = _font_list(Adw.ComboRow(
            title="Font", model=Gtk.StringList.new(["Album font"] + self._fmt_fonts[1:])))
        self.fmt_font.connect("notify::selected", lambda r, _p: self._fmt_set(
            lambda es: setattr(es, "font", self._fmt_fonts[r.get_selected()])))
        g.add(self.fmt_font)
        self.fmt_color_on, self.fmt_color = self._fmt_color_row(g, "Own Colour", "color",
                                                                "Instead of the colour the design gives it")
        self._fmt_effects = [""] + [k for k, _ in TEXT_EFFECTS]
        self.fmt_effect = Adw.ComboRow(title="Text Effect", model=Gtk.StringList.new(
            ["Album setting"] + [v for _, v in TEXT_EFFECTS]))
        self.fmt_effect.connect("notify::selected", lambda r, _p: self._fmt_set(
            lambda es: setattr(es, "effect", self._fmt_effects[r.get_selected()])))
        g.add(self.fmt_effect)
        self.fmt_ecol_on, self.fmt_ecol = self._fmt_color_row(g, "Own Effect Colour", "effect_color")
        self.fmt_str_on = Adw.SwitchRow(title="Own Effect Strength", subtitle="Frosted box, blur and scrim")
        # the slider gets the whole row: beside a title it would be tiny in this panel
        self.fmt_str_adj, self.fmt_str = _percent_slider(120, expand=True)
        self.fmt_str.set_margin_start(12)
        self.fmt_str.set_margin_end(12)
        self.fmt_str.set_margin_top(6)
        self.fmt_str.set_margin_bottom(6)
        self.fmt_str_row = Adw.PreferencesRow(activatable=False, child=self.fmt_str)
        self.fmt_str_on.connect("notify::active", lambda r, _p: self._fmt_set(lambda es: setattr(
            es, "effect_strength", round(self.fmt_str_adj.get_value()) / 100 if r.get_active() else -1.0)))
        self.fmt_str_adj.connect("value-changed", lambda a: self._fmt_set(
            lambda es: setattr(es, "effect_strength", round(a.get_value()) / 100))
            if self.fmt_str_on.get_active() else None)
        g.add(self.fmt_str_on)
        g.add(self.fmt_str_row)
        self._fmt_shapes = ["", "rounded", "square"]
        self.fmt_shape = Adw.ComboRow(title="Box Corners", model=Gtk.StringList.new(
            ["Album setting", "Rounded", "Square"]))
        self.fmt_shape.connect("notify::selected", lambda r, _p: self._fmt_set(
            lambda es: setattr(es, "box_shape", self._fmt_shapes[r.get_selected()])))
        g.add(self.fmt_shape)

        self.fmt_margins = g = Adw.PreferencesGroup(
            title="Effect Margins", description="How much further from the text the effect reaches. "
                                                "0: its normal margin; below 0: closer")
        content.append(g)
        self.fmt_mx = Adw.SpinRow.new_with_range(-10, 30, 0.5)
        self.fmt_mx.set_title("Sides (mm)")
        self.fmt_mx.set_digits(1)
        self.fmt_mx.connect("notify::value", lambda r, _p: self._fmt_set(
            lambda es: setattr(es, "effect_mx", round(r.get_value(), 1))))
        g.add(self.fmt_mx)
        self.fmt_my = Adw.SpinRow.new_with_range(-10, 30, 0.5)
        self.fmt_my.set_title("Top and Bottom (mm)")
        self.fmt_my.set_digits(1)
        self.fmt_my.connect("notify::value", lambda r, _p: self._fmt_set(
            lambda es: setattr(es, "effect_my", round(r.get_value(), 1))))
        g.add(self.fmt_my)

        g = Adw.PreferencesGroup(title="Position", description="Moved from where the design puts it")
        content.append(g)
        self.fmt_dx = Adw.SpinRow.new_with_range(-250, 250, 0.5)
        self.fmt_dx.set_title("Right (mm)")
        self.fmt_dx.set_digits(1)
        self.fmt_dx.connect("notify::value", lambda r, _p: self._fmt_set(
            lambda es: setattr(es, "dx", round(r.get_value(), 1))))
        g.add(self.fmt_dx)
        self.fmt_dy = Adw.SpinRow.new_with_range(-250, 250, 0.5)
        self.fmt_dy.set_title("Up (mm)")
        self.fmt_dy.set_digits(1)
        self.fmt_dy.connect("notify::value", lambda r, _p: self._fmt_set(
            lambda es: setattr(es, "dy", round(r.get_value(), 1))))
        g.add(self.fmt_dy)

        reset = Gtk.Button(label="Reset This Element", halign=Gtk.Align.CENTER,
                           css_classes=["pill"], tooltip_text="Back to how the design draws it")
        reset.connect("clicked", lambda *_: self._fmt_set(
            lambda es: es.__init__()))
        # pinned under the settings, so they are in view however short the window is
        buttons = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=10, margin_bottom=12)
        buttons.append(reset)
        back = Gtk.Button(label="Return To Design", halign=Gtk.Align.CENTER,
                          css_classes=["pill", "suggested-action"], tooltip_text="Close these settings (Esc)")
        back.connect("clicked", lambda *_: self._select(None))
        buttons.append(back)
        panel.append(Gtk.Separator())
        panel.append(buttons)
        return panel

    def _fmt_color_row(self, group, title, attr, subtitle=""):
        row = Adw.SwitchRow(title=title, subtitle=subtitle)
        btn = Gtk.ColorDialogButton(dialog=Gtk.ColorDialog(with_alpha=False), valign=Gtk.Align.CENTER)
        row.add_suffix(btn)

        def toggled(r, _p):
            self._fmt_set(lambda es: setattr(es, attr, _rgba_hex(btn.get_rgba()) if r.get_active() else ""))
        row.connect("notify::active", toggled)
        btn.connect("notify::rgba", lambda b, _p: self._fmt_set(
            lambda es: setattr(es, attr, _rgba_hex(b.get_rgba()))) if row.get_active() else None)
        group.add(row)
        return row, btn

    def _load_format_panel(self):
        if not self._sel:
            return
        st = self.proj.style
        es = st.element(self._sel)
        name, where = element_label(self._sel)
        self._fmt_loading = True
        try:
            self.fmt_title.set_title(name)
            self.fmt_title.set_subtitle(where)
            self.fmt_show.set_active(not es.hidden)
            self.fmt_size.set_value(round(es.scale * 100))
            self.fmt_font.set_selected(self._fmt_fonts.index(es.font) if es.font in self._fmt_fonts else 0)
            self.fmt_color_on.set_active(bool(es.color))
            self.fmt_color.set_rgba(_rgba(es.color or st.text))
            self.fmt_color.set_sensitive(bool(es.color))
            self.fmt_effect.set_selected(self._fmt_effects.index(es.effect) if es.effect in self._fmt_effects else 0)
            self.fmt_ecol_on.set_active(bool(es.effect_color))
            own = es.effect_strength >= 0
            self.fmt_str_on.set_active(own)
            self.fmt_str_adj.set_value(round((es.effect_strength if own else st.effect_strength) * 100))
            self.fmt_str_row.set_visible(own)   # only while the element has its own
            self.fmt_ecol.set_rgba(_rgba(es.effect_color or st.effect_color))
            self.fmt_ecol.set_sensitive(bool(es.effect_color))
            self.fmt_shape.set_selected(self._fmt_shapes.index(es.box_shape)
                                        if es.box_shape in self._fmt_shapes else 0)
            # an outline hugs the letters: it has no margin
            self.fmt_margins.set_visible((es.effect or st.text_effect) not in ("none", "outline"))
            self.fmt_mx.set_value(es.effect_mx)
            self.fmt_my.set_value(es.effect_my)
            self.fmt_dx.set_value(es.dx)
            self.fmt_dy.set_value(es.dy)
        finally:
            self._fmt_loading = False
        return False

    # ================================================================ state
    def _edit(self, fn):
        if self._loading:
            return
        fn()
        self.changed()

    def changed(self):
        if self._loading:
            return
        self.dirty = True
        self._remember_machine()
        self._update_titles()
        self.schedule_preview()
        if self.pages.get_visible_child_name() == "cut":
            if getattr(self, "_cut_src", None):
                GLib.source_remove(self._cut_src)
            self._cut_src = GLib.timeout_add(400, lambda: (setattr(self, "_cut_src", None),
                                                           self.refresh_cut_sheets(), False)[2])

    def _update_titles(self):
        p = self.proj
        mark = "• " if self.dirty else ""
        self.set_title(f"{mark}{p.title} – Disc Design" if p.title else "Disc Design")
        self.lookup_action("close-album").set_enabled(self.loaded)

    def _disc_type_chosen(self):
        """A disc template was picked: show the diameters and surface it set."""
        o = self.proj.output
        was, self._loading = self._loading, True
        try:
            self.disc_outer_row.set_value(o.disc_outer_mm)
            self.disc_inner_row.set_value(o.disc_inner_mm)
            keys = [k for k, _ in DISC_MEDIA]
            self.disc_media_row.set_selected(keys.index(o.disc_media) if o.disc_media in keys else 0)
        finally:
            self._loading = was
        self._sync_disc_type()
        self.refresh_preview_keys()

    def _sync_disc_type(self):
        """Show which template the disc settings match (Custom once one is changed by hand)."""
        keys = [t[0] for t in DISC_TYPES] + ["custom"]
        tid = disc_type_of(self.proj.output)
        if getattr(self, "disc_type_row", None) is not None and \
                self.disc_type_row.get_selected() != keys.index(tid):
            was, self._loading = self._loading, True
            try:
                self.disc_type_row.set_selected(keys.index(tid))
            finally:
                self._loading = was
        keys = [k for k, _ in DISC_ROWS]
        i = keys.index(disc_choice(self.proj.output))
        if self.disc_choice_row.get_selected() != i:
            was, self._loading = self._loading, True
            try:
                self.disc_choice_row.set_selected(i)
            finally:
                self._loading = was

    def _case_changed(self):
        self._sync_case()
        self.refresh_preview_keys()

    def _refresh_keys_once(self):
        self.refresh_preview_keys()
        return False

    def _sync_case(self):
        """Show what the case set (its pieces and tray card inside), and grey out what it can't use."""
        o = self.proj.output
        case = o.case_type or ("slim" if "slim" in o.pieces else "clear")
        was, self._loading = self._loading, True
        try:
            self.case_row.set_selected([c[0] for c in CASES].index(case))
            self.tray_back_row.set_active(o.tray_back)
            for k, row in self._piece_rows.items():
                row.set_active(k in o.pieces)
        finally:
            self._loading = was
        self._update_pieces_summary()
        # a project with no case chosen keeps every option open
        self.front_row.set_sensitive(o.case_type != "slim")
        self.single_back_row.set_sensitive(o.case_type != "slim" and o.standard_front == "single")
        self.tray_back_row.set_sensitive(o.case_type in ("", "clear"))

    def _front_mode_changed(self):
        self.single_back_row.set_sensitive(self.proj.output.standard_front == "single")
        self.refresh_preview_keys()

    def load_into_ui(self, keep_dirty=False):
        self._machine = {k: getattr(self.proj.output, k) for k in MACHINE_FIELDS}
        self._select(None)
        self._loading = True
        try:
            for fn in self._loaders:
                fn()
            self.theme_row.set_selected(0)
            self.cur_disc = 0
            self.expanded.clear()
            self.refresh_tracks()
        finally:
            self._loading = False
        self.update_art_rows()
        self._sync_case()
        self.refresh_preview_keys()
        if not keep_dirty:
            self.dirty = False
        self.loaded = True
        self._update_titles()
        self._show_editor(True)
        GLib.idle_add(self._clear_focus)
        self.schedule_preview(50)
        if self.proj.output.cutter:
            self.cutter_row.set_title(self.proj.output.cutter)
        if self.pages.get_visible_child_name() == "cut":
            self.refresh_cut_sheets()
        self.refresh_burn()

    def _clear_focus(self):
        """GTK focuses (and selects) the first entry when a page appears; undo that."""
        self.set_focus(None)
        for row in self._entry_rows:
            row.select_region(0, 0)
        return False

    def _show_editor(self, on: bool):
        self.body.set_visible_child_name("editor" if on else "welcome")
        self.switcher.set_visible(on)
        for name in ("save", "save-as", "close-album"):
            act = self.lookup_action(name)
            if act:
                act.set_enabled(on)
        for name in ("export", "print", "print-all"):
            act = self.lookup_action(name)
            if act:
                act.set_enabled(on)
        self._sync_jobs()
        self._update_export_menu()

    def show_preferences(self, page=""):
        """App-wide settings, in a window of their own (preferences.py)."""
        if self.preferences is None:
            self.preferences = Preferences(self)
        if page:
            self.preferences.show_page(page)
        self.preferences.present()

    def preferences_closed(self, project_changed):
        """Show here what was changed there."""
        self.preferences = None
        self._refresh_design_lists()
        if project_changed and self.loaded:
            self.load_into_ui(keep_dirty=True)
            self.changed()

    def find_samples(self, track: Track | None = None):
        """Open WhoSampled in the browser: the album's page, or a search for one track."""
        from .lookup import whosampled_album_url, whosampled_search_url
        p = self.proj
        if track is not None:
            url = whosampled_search_url(track.artist or p.artist, track.title)
        elif p.title:
            url = whosampled_album_url(p)
        else:
            self.toast("Give the album a title first.")
            return

        def done(launcher, res):
            try:
                launcher.launch_finish(res)
            except GLib.Error as e:
                self.toast(f"Couldn't open the browser: {e.message}", timeout=8)
        Gtk.UriLauncher.new(url).launch(self, None, done)
        if track is None:
            self.paste_samples()

    def paste_samples(self):
        """A window to paste a WhoSampled album page into; samples (with their links) go to
        the matching tracks, and the album's samples page becomes the booklet's QR code."""
        from . import lookup
        proj = self.proj
        dlg = Adw.Dialog(title="Paste Samples from WhoSampled", content_width=660, content_height=660)
        tv = Adw.ToolbarView()
        header = Adw.HeaderBar(show_end_title_buttons=False, show_start_title_buttons=False)
        cancel = Gtk.Button(label="Cancel")
        cancel.connect("clicked", lambda *_: dlg.close())
        add = Gtk.Button(label="Add Samples", sensitive=False)
        add.add_css_class("suggested-action")
        header.pack_start(cancel)
        header.pack_end(add)
        tv.add_top_bar(header)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=12, margin_bottom=18,
                      margin_start=18, margin_end=18)
        intro = Gtk.Box(spacing=12)
        intro.append(Gtk.Label(wrap=True, xalign=0, hexpand=True, label=(
            "On the album's WhoSampled page press Ctrl+A, then Ctrl+C. Then press Paste (or Ctrl+V "
            "below): the page's links come along, for the booklet's QR code and exact matching.")))
        paste_btn = Gtk.Button(label="Paste", valign=Gtk.Align.CENTER)
        paste_btn.add_css_class("pill")
        intro.append(paste_btn)
        box.append(intro)
        text = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=8, bottom_margin=8,
                            left_margin=10, right_margin=10, accepts_tab=False)
        sw = Gtk.ScrolledWindow(child=text, min_content_height=130, max_content_height=130,
                                hscrollbar_policy=Gtk.PolicyType.NEVER)
        sw.set_overflow(Gtk.Overflow.HIDDEN)
        sw.add_css_class("card")
        box.append(sw)
        summary = Gtk.Label(xalign=0, wrap=True, label="Nothing pasted yet.")
        summary.add_css_class("heading")
        box.append(summary)
        preview = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        preview.add_css_class("boxed-list")
        box.append(Gtk.ScrolledWindow(child=preview, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER))
        tv.set_content(box)
        dlg.set_child(tv)
        buf = text.get_buffer()
        state = {"html": "", "shown": None, "page": None, "match": None}

        def row(title, subtitle="", icon=None, suffix=None):
            r = Adw.ActionRow(use_markup=False)  # before any text: these are plain text
            r.set_title(title)
            r.set_subtitle(subtitle)
            r.set_subtitle_lines(0)
            if icon:
                r.add_prefix(Gtk.Image(icon_name=icon))
            if suffix:
                r.add_suffix(Gtk.Label(label=suffix, css_classes=["dim-label"]))
            preview.append(r)

        def changed(_b):
            raw = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)
            with_links = bool(state["html"]) and raw == state["shown"]
            page = lookup.parse_whosampled(html=state["html"]) if with_links else lookup.parse_whosampled(raw)
            m = lookup.match_samples(proj, page)
            state["page"], state["match"] = page, m
            preview.remove_all()
            tracks = proj.all_tracks
            if m.other_artist:
                row(f"This page is for {m.other_artist}, not {proj.artist or 'this album'}",
                    "Check it's the right album before adding.", "dialog-warning-symbolic")
            if page.album_url:
                row("QR code on the booklet", page.album_url if not proj.samples_url or
                    proj.samples_url == page.album_url else f"Kept: {proj.samples_url}",
                    "qr-code-symbolic" if Gtk.IconTheme.get_for_display(self.get_display()).has_icon(
                        "qr-code-symbolic") else "emblem-shared-symbolic")
            for i in sorted(m.found):
                t = tracks[i]
                have = {lookup._title_key(x) for x in t.samples}
                new = [x for x, _ in m.found[i] if lookup._title_key(x) not in have]
                linked = sum(1 for _, u in m.found[i] if u)
                row(f"{t.number}. {t.title}", "; ".join(x for x, _ in m.found[i]),
                    suffix="already added" if not new else ("linked" if linked else None))
            for title in m.unmatched:
                row(f"Not on this album: {title}", "No track has this title; add its samples by hand "
                    "if it's named differently here", "dialog-warning-symbolic")
            n = sum(len(v) for v in m.found.values())
            if not raw.strip():
                summary.set_label("Nothing pasted yet.")
            elif not page.tracks:
                summary.set_label("No samples found in that. Copy the album's page on WhoSampled "
                                  "(the one listing each track and what it sampled).")
            else:
                summary.set_label(
                    f"{n} sample{'s' if n != 1 else ''} for {len(m.found)} of {len(tracks)} tracks"
                    + (f"; {len(m.unmatched)} not matched" if m.unmatched else "")
                    + (" · with links" if with_links else " · no links (paste with the Paste button "
                                                         "to keep them)"))
            add.set_sensitive(bool(m.found))
        buf.connect("changed", changed)

        def show(html_text: str, plain: str):
            state["html"] = html_text
            state["shown"] = lookup.html_to_text(html_text) if html_text else None
            buf.set_text(state["shown"] if html_text else plain)

        def paste(*_):
            """Read the clipboard's HTML (which keeps the links), else its text."""
            clip = self.get_clipboard()

            def got_text(c, res):
                try:
                    show("", c.read_text_finish(res) or "")
                except GLib.Error as e:
                    self.toast(f"Couldn't read the clipboard: {e.message}")

            def spliced(out, res):
                try:
                    out.splice_finish(res)
                    show(lookup.decode_clipboard_html(out.steal_as_bytes().get_data() or b""), "")
                except GLib.Error:
                    clip.read_text_async(None, got_text)

            def got_html(c, res):
                try:
                    stream, _mime = c.read_finish(res)
                except GLib.Error:
                    c.read_text_async(None, got_text)
                    return
                out = Gio.MemoryOutputStream.new_resizable()
                out.splice_async(stream, Gio.OutputStreamSpliceFlags.CLOSE_SOURCE
                                 | Gio.OutputStreamSpliceFlags.CLOSE_TARGET,
                                 GLib.PRIORITY_DEFAULT, None, spliced)

            if clip.get_formats().contain_mime_type("text/html"):
                clip.read_async(["text/html"], GLib.PRIORITY_DEFAULT, None, got_html)
            else:
                clip.read_text_async(None, got_text)
            return True

        paste_btn.connect("clicked", paste)

        def on_paste_key(widget, *_):  # Ctrl+V in the text box: the HTML version too
            widget.stop_emission_by_name("paste-clipboard")
            paste()
        text.connect("paste-clipboard", on_paste_key)

        def do_add(_b):
            if self.proj is not proj or state["match"] is None:
                dlg.close()
                return
            before = (proj.samples_url, [(t.whosampled_url, dict(t.sample_urls)) for t in proj.all_tracks])
            n = lookup.add_samples(proj, state["match"], state["page"])
            after = (proj.samples_url, [(t.whosampled_url, dict(t.sample_urls)) for t in proj.all_tracks])
            if n:
                lookup._add_source(proj, "Samples: WhoSampled")
            if n or before != after:
                self.load_into_ui(keep_dirty=True)
                self.changed()
            dlg.close()
            self.toast(f"Added {n} sample{'s' if n != 1 else ''}." if n else
                       ("Added the links." if before != after else "Those samples were already there."))
        add.connect("clicked", do_add)
        dlg.present(self)
        text.grab_focus()

    def run_lookup(self, proj, done):
        """Look proj up online in the background and add what is found to it, then call
        done(message, whether anything was added)."""
        from . import lookup
        prefs = AppSettings.load()
        snapshot = Project.from_dict(proj.to_dict())  # the worker never touches the live project
        n_tracks = len(proj.all_tracks)

        def work():
            try:
                GLib.idle_add(finish, lookup.lookup(
                    snapshot, bio_sources=prefs.bio_sources(),
                    keys={"lastfm": prefs.lastfm_api_key, "discogs": prefs.discogs_token}), None)
            except Exception as e:  # network errors, or anything unexpected in a response
                GLib.idle_add(finish, None, e)

        def finish(found, err):
            if err is not None:
                done(f"Online lookup failed: {err}", False)
            elif len(proj.all_tracks) != n_tracks:
                done("The album changed during the lookup; run it again.", False)
            else:
                added = lookup.apply(proj, found)
                msg = ("Added " + ", ".join(added) + "." if added else "Nothing new found online.")
                notes = [n for n in found.notes if not n.startswith("Matched")]
                done(" ".join([msg] + notes), bool(added))
            return False

        threading.Thread(target=work, daemon=True).start()

    def lookup_finished(self, proj, text, added):
        """Show what an online lookup added, if its album is still open."""
        if self.proj is not proj:
            return
        if added:
            self.dirty = True
            self.load_into_ui(keep_dirty=True)
        self.toast(text, timeout=8)

    def lookup_online(self):
        """Credits, samples and a biography from MusicBrainz / Wikipedia, in the background."""
        proj = self.proj
        if not (proj.title or proj.all_tracks):
            self.toast("Give the album a title or tracks first.")
            return
        btn = self.lookup_btn
        btn.set_sensitive(False)
        btn.set_label("Looking Up…")

        def done(text, added):
            btn.set_sensitive(True)
            btn.set_label("Look Up Online")
            self.lookup_finished(proj, text, added)
        self.run_lookup(proj, done)

    def toast(self, text, timeout=4):
        self.toasts.add_toast(Adw.Toast(title=GLib.markup_escape_text(text), timeout=timeout))

    def _set_warnings(self, warns):
        self._warnings = warns
        if warns:
            title = warns[0] if len(warns) == 1 else f"{len(warns)} notes from the album analysis"
            self.banner.set_title(GLib.markup_escape_text(title))
        self.banner.set_revealed(bool(warns))

    def _show_warnings(self):
        dlg = Adw.AlertDialog(heading="Album Analysis", body="\n\n".join(self._warnings))
        dlg.add_response("ok", "OK")
        dlg.connect("response", lambda *_: self.banner.set_revealed(False))
        dlg.present(self)

    # ================================================================ actions
    def _install_actions(self):
        for name, cb in [
            ("new-project", lambda *_: self.open_wizard()),
            ("open-project", lambda *_: self._confirm_discard(self.choose_project)),
            ("new", lambda *_: self._confirm_discard(self.new_project)),
            ("save", lambda *_: self.save_project()),
            ("save-as", lambda *_: self.save_project(ask=True)),
            ("export", lambda *_: self.export_selected()),
            ("export-inserts", lambda *_: self.export_job("inserts")),
            ("export-front", lambda *_: self.export_job("front")),
            ("export-tray", lambda *_: self.export_job("tray")),
            ("export-labels", lambda *_: self.export_job("labels")),
            ("export-discs", lambda *_: self.export_job("discs")),
            ("print", lambda *_: self.print_selected()),
            ("print-front", lambda *_: self.print_job("front")),
            ("print-tray", lambda *_: self.print_job("tray")),
            ("print-labels", lambda *_: self.print_job("labels")),
            ("print-discs", lambda *_: self.print_job("discs")),
            ("close-album", lambda *_: self._confirm_discard(self.close_album)),
            ("calibration", lambda *_: self.export_calibration()),
            ("duplex-test", lambda *_: self.export_duplex_test()),
            ("duplex-test-cards", lambda *_: self.export_duplex_test(cards=True)),
            ("print-test-sheet", lambda *_: self.print_test_sheet()),
            ("cut-test-sheet", lambda *_: self.cut_test_sheet()),
            ("export-disc", lambda *_: self.export_disc()),
            ("print-disc", lambda *_: self.print_job("discs")),
            ("print-disc-test", lambda *_: self.print_disc(test=True)),
            ("disc-test", lambda *_: self.export_disc_test()),
            ("disc-align-scan", lambda *_: self.disc_align()),
            ("disc-align-image", lambda *_: self.disc_align(from_file=True)),
            ("lookup", lambda *_: self.lookup_online()),
            ("find-samples", lambda *_: self.find_samples()),
            ("paste-samples", lambda *_: self.paste_samples()),
            ("print-all", lambda *_: self.print_all()),
            ("piece-previous", lambda *_: self._step_piece(-1)),
            ("piece-next", lambda *_: self._step_piece(1)),
            ("zoom-in", lambda *_: self._zoom(1.25)),
            ("zoom-out", lambda *_: self._zoom(0.8)),
            ("zoom-fit", lambda *_: self._reset_zoom()),
            ("preferences", lambda *_: self.show_preferences()),
            ("renumber", lambda *_: self.renumber()),
        ]:
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", cb)
            self.add_action(act)
        for name, _ in shortcuts.PAGES:
            act = Gio.SimpleAction.new(f"page-{name}", None)
            act.connect("activate", lambda *_, n=name: self.loaded and self.pages.set_visible_child_name(n))
            self.add_action(act)
        self.apply_shortcuts()

    def apply_shortcuts(self, off=False):
        """Set every shortcut as it is in Preferences (or none, while a new one is being typed)."""
        app, now = self.get_application(), shortcuts.current()
        for action, accels in now.items():
            app.set_accels_for_action(action, [] if off else accels)
        if off:
            return
        win = Gtk.ShortcutsWindow(modal=True)
        sec = Gtk.ShortcutsSection(visible=True)
        for title, rows in shortcuts.SHORTCUTS.items():
            shown = [(name, now[action][0]) for action, name, _ in rows if now[action]]
            if shown:
                grp = Gtk.ShortcutsGroup(title=title)
                for name, accel in shown:
                    grp.add_shortcut(Gtk.ShortcutsShortcut(accelerator=accel, title=name))
                sec.add_group(grp)
        win.add_section(sec)
        self.set_help_overlay(win)
        app.set_accels_for_action("win.show-help-overlay", now["win.show-help-overlay"])
        self._sync_hints()

    @staticmethod
    def apply_appearance():
        Adw.StyleManager.get_default().set_color_scheme({
            "light": Adw.ColorScheme.FORCE_LIGHT, "dark": Adw.ColorScheme.FORCE_DARK}.get(
                AppSettings.load().appearance, Adw.ColorScheme.DEFAULT))

    def _step_piece(self, by):
        i = self.piece_bar.get_selected() + by
        if self.loaded and not self._full_view() and 0 <= i < len(self._pkeys):
            self.piece_bar.set_selected(i)

    def _zoom(self, factor):
        if self.loaded and not self._full_view():
            self.canvas.zoom_at(factor)
            self._zoom_changed()

    def _confirm_discard(self, then):
        if not self.dirty or not self.loaded:   # nothing imported: nothing to save
            then()
            return
        dlg = Adw.AlertDialog(heading="Save Changes?", body="The current project has unsaved changes.")
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("discard", "Discard")
        dlg.add_response("save", "Save")
        dlg.set_response_appearance("discard", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)
        dlg.set_default_response("save")
        dlg.set_close_response("cancel")

        def resp(_d, r):
            if r == "discard":
                self.dirty = False
                then()
            elif r == "save":
                self.save_project(after=then)
        dlg.connect("response", resp)
        dlg.present(self)

    def _save_window_state(self):
        """Remember the size and maximized state for next time (Wayland decides which monitor)."""
        prefs = AppSettings.load()
        w, h = self.get_default_size()   # the un-maximized size, even while maximized
        prefs.window_maximized = self.is_maximized()
        if w > 0 and h > 0:
            prefs.window_width, prefs.window_height = w, h
        try:
            prefs.save()
        except OSError:
            pass

    def _on_close_request(self, _w):
        self._save_window_state()
        if not (self.loaded and self.dirty):
            return False
        self._confirm_discard(self.close)
        return True

    def close_album(self):
        """Close the project and go back to the welcome page."""
        self.proj, self.project_path, self.loaded, self.dirty = Project(), None, False, False
        self._set_warnings([])
        self._show_editor(False)
        self._update_titles()

    def _on_window_drop(self, _t, f, _x, _y):
        path = _path_of(f)
        if not path:
            return False
        p = Path(path)
        if p.is_dir():
            self.open_wizard(p)
        elif p.suffix.lower() == ".json":
            self._confirm_discard(lambda: self.open_project(p))
        else:
            return False
        return True

    # ---------------------------------------------------------------- file actions
    def _initial_folder(self, dlg):
        start = self.proj.source_folder or (str(self.project_path.parent) if self.project_path else "")
        start = start or AppSettings.load().music_folder
        if start and Path(start).is_dir():
            dlg.set_initial_folder(Gio.File.new_for_path(start))

    def new_output(self) -> Output:
        """The print, cut and burn settings a new project starts with: the ones in Preferences
        (until any are set there, the open project's), and the printer's own calibration."""
        prefs, cur = AppSettings.load(), self.proj.output
        source = {**(prefs.default_output or cur.__dict__),
                  **{k: getattr(cur, k) for k in MACHINE_FIELDS if self.loaded or not prefs.default_output},
                  **{k: v for k, v in prefs.machine.items() if k in MACHINE_FIELDS}}
        plain = Output().__dict__
        good = {k: v for k, v in source.items() if k in plain and (
            type(v) is type(plain[k]) or (type(plain[k]) is float and type(v) is int))}
        out = Project.from_dict({"output": good}).output
        from .cutter import emboss_allowed
        if out.crease_mode == "emboss" and not emboss_allowed(out.cut_mat):    # see cutter.check_settings
            out.crease_mode = "score"
        return out

    def _remember_machine(self):
        """The calibration of the printer, cutter and drive, set in this project, goes to new ones too."""
        now = {k: getattr(self.proj.output, k) for k in MACHINE_FIELDS}
        was, self._machine = self._machine, now
        new = {k: v for k, v in now.items() if was is not None and was[k] != v}
        if new:
            try:
                AppSettings.update(machine={**AppSettings.load().machine, **new})
            except OSError:
                pass

    def _shared_look(self):
        """(style, output) for a new project: see Preferences, New Projects."""
        prefs, style = AppSettings.load(), self.proj.style
        name = prefs.new_album_design
        if name == OWN_STYLE:
            return Style.from_dict(prefs.default_style), self.new_output()
        design = load_design(name) if name else None
        return Style.from_dict(design if design is not None else style.__dict__), self.new_output()

    def new_project(self):
        style, output = self._shared_look()
        self.proj = Project(style=style, output=output)
        self.project_path = None
        self._set_warnings([])
        self.load_into_ui()

    def open_wizard(self, folder: Path | None = None):
        """New Project: set up an album in steps (wizard.py)."""
        if self.wizard is not None:
            if folder:
                self.wizard.read_folder(folder)
            return
        self.wizard = NewProjectWizard(self, folder)
        self.wizard.present(self)

    def start_project(self, proj, warns, case, front, tray_inside, disc):
        """Open the wizard's album with its case and disc choices."""
        proj.style, proj.output = self._shared_look()   # keep the look and the printer setup
        out = proj.output
        out.pieces = []
        out.standard_front, out.tray_back = front, tray_inside
        apply_case(out, case)
        apply_disc_choice(out, disc)
        self.proj, self.project_path, self.dirty = proj, None, True
        self.load_into_ui(keep_dirty=True)
        self._set_warnings(warns)
        self._update_titles()

    def choose_project(self):
        dlg = Gtk.FileDialog(title="Open Project", filters=PROJECT_FILTERS())
        self._initial_folder(dlg)

        def done(d, res):
            try:
                path = _path_of(d.open_finish(res))
            except GLib.Error:
                return
            if path:
                self.open_project(Path(path))
        dlg.open(self, None, done)

    def open_project(self, path: Path):
        try:
            proj = Project.load(path)
        except Exception as e:
            self.toast(f"Couldn't open {path.name}: {e}", timeout=6)
            return
        self.proj = proj
        self.project_path = path
        self._remember_project(path)
        self._set_warnings([])
        self.load_into_ui()
        missing = [k for k in ("front", "back", "inside", "disc", "tray_inside")
                   if getattr(proj.images, k) and not Path(getattr(proj.images, k)).exists()]
        missing += [f"booklet page {i}" for i, pg in enumerate(proj.booklet, 4)
                    if pg.image and not Path(pg.image).exists()]
        if missing:
            self.toast("Some artwork can't be found: " + ", ".join(missing), timeout=6)

    @staticmethod
    def _remember_project(path: Path):
        try:
            AppSettings.update(last_project=str(path))
        except OSError:
            pass

    def _default_name(self, ext):
        base = " - ".join(x for x in (self.proj.artist, self.proj.title) if x) or "cd-insert"
        return "".join(ch for ch in base if ch not in '/\\:*?"<>|') + ext

    def save_project(self, ask=False, after=None):
        def write(path: Path):
            try:
                self.proj.save(path)
            except OSError as e:
                self.toast(f"Couldn't save: {e}", timeout=6)
                return
            self.project_path = path
            self.dirty = False
            self._remember_project(path)
            self._update_titles()
            self.toast(f"Saved {path.name}")
            if after:
                after()

        if self.project_path and not ask:
            write(self.project_path)
            return
        dlg = Gtk.FileDialog(title="Save Project", filters=PROJECT_FILTERS(),
                             initial_name=self._default_name(".discdesign.json"))
        self._initial_folder(dlg)

        def done(d, res):
            try:
                path = _path_of(d.save_finish(res))
            except GLib.Error:
                return
            if path:
                write(Path(path))
        dlg.save(self, None, done)

    def _save_pdf(self, title, initial, produce, message):
        dlg = Gtk.FileDialog(title=title, filters=PDF_FILTERS(), initial_name=initial)
        self._initial_folder(dlg)

        def done(d, res):
            try:
                path = _path_of(d.save_finish(res))
            except GLib.Error:
                return
            if not path:
                self.toast("Choose a location that can be written as a file.")
                return
            self.export_btn.set_sensitive(False)

            def work():
                try:
                    produce(path)
                    err = None
                except Exception as e:
                    err = e
                GLib.idle_add(finish, err)

            def finish(err):
                self.export_btn.set_sensitive(True)
                if err:
                    self.toast(f"Export failed: {err}", timeout=6)
                    return False
                t = Adw.Toast(title=GLib.markup_escape_text(message.format(name=Path(path).name)),
                              button_label="Open", timeout=6)
                t.connect("button-clicked", lambda *_: Gtk.FileLauncher(
                    file=Gio.File.new_for_path(path)).launch(self, None, None))
                self.toasts.add_toast(t)
                return False
            threading.Thread(target=work, daemon=True).start()
        dlg.save(self, None, done)

    def _snapshots(self, need_pieces=True):
        """A copy of the album to render, as the list the renderer takes (several albums can
        print together: the command line does that), or None if none is open."""
        if not self.loaded:
            return None
        if need_pieces and not self.proj.output.pieces:
            self.toast("Turn on at least one piece on the Print page.")
            self.pages.set_visible_child_name("print")
            return None
        return [Project.from_dict(self.proj.to_dict())]

    def _job_title(self, snaps, job) -> str:
        names = "  +  ".join(" - ".join(x for x in (sp.artist, sp.title) if x) or "CD" for sp in snaps)
        return f"{names} ({job_name(snaps[0], job).lower()})"

    def _job_snaps(self, job, pieces=None):
        """The album for a job (see _snapshots), or None with a message. *pieces*: only these inserts."""
        snaps = self._snapshots(need_pieces=False)
        if not snaps:
            return None
        if pieces:
            snaps[0].output.pieces = list(pieces)
        if job in ("inserts", "front", "tray") and not job_pieces(snaps[0], job):
            self.toast("Turn on at least one piece under Inserts on the Print page.")
            self.pages.set_visible_child_name("print")
            return None
        return snaps

    def export_job(self, job, pieces=None, what=""):
        snaps = self._job_snaps(job, pieces)
        if not snaps:
            return
        names = [" - ".join(x for x in (sp.artist, sp.title) if x) or "cd" for sp in snaps]
        name = "".join(ch for ch in " + ".join(names) if ch not in '/\\:*?"<>|') + \
            (f" - {what.lower()}" if what else
             "" if job == "inserts" else f" - {job_name(snaps[0], job).lower()}") + ".pdf"
        self._save_pdf(f"Export {what or job_name(snaps[0], job)} PDF", name, lambda p: render_job(snaps, job, p),
                       "Wrote {name}. Print at 100% / Actual size.")

    def print_job(self, job, pieces=None, then=None):
        """Send a job to its printer (Print page), or through the print dialog if none is set.
        *pieces*: only these inserts; then() follows once it is sent."""
        snaps = self._job_snaps(job, pieces)
        if not snaps:
            return
        on = job        # whose printer and paper: a tray card that shares the front card's has those
        if job == "tray" and shares_sheets(self.proj.output):
            on = "front"
        prefs = AppSettings.load()
        printer = getattr(prefs, f"printer_{on}")
        title = self._job_title(snaps, job)
        n_discs = sum(len(sp.discs) or 1 for sp in snaps) * max(1, self.proj.output.disc_copies)
        note = ""
        if job == "discs":
            note = f" Load the disc tray when the printer asks ({n_discs} disc{'s' if n_discs != 1 else ''})."
        o = self.proj.output
        if pieces and o.cut_marks and shares_sheets(o) and pieces[0] in o.pieces:
            note = " Printed on its own, it isn't where the Cut page expects it: to cut it there, " \
                   "turn the other piece off on the Print page."

        def produce(out, pages=None):
            render_job(snaps, job, out, pages=pages)
        if not printer:      # ask in the print dialog
            if job == "discs":
                self.print_disc(then=then)
                return
            a4 = (o.tray_paper or o.paper if job == "tray" else o.paper if job == "front" else "") == "a4"
            self._print_pdf(title, produce,
                            Gtk.PaperSize.new(Gtk.PAPER_NAME_A4 if a4 else Gtk.PAPER_NAME_LETTER),
                            {"PPDName": "A4" if a4 else "Letter", "Name": "iso_a4" if a4 else "na_letter"},
                            sent_msg="Sent to {printer}." + note, then=then)
            return
        auto = self._auto_duplex(on)
        if auto:      # the printer turns the sheets over itself: no manual rotation
            for sp in snaps:
                sp.output.inside_rotate_180 = sp.output.card_back_rotate_180 = False
        options = dict(DISC_OPTIONS) if job == "discs" else self.paper_options(on)
        self._send_to_printer(printer, title, produce, auto, options, note, then)

    def _send_to_printer(self, printer, title, produce, auto, options, note="", then=None):
        import io
        from . import printing
        self._set_printing(True)
        self.toast(f"Sending to {printer}…", timeout=3)

        def work():
            try:
                pages, buf = [], io.BytesIO()
                produce(buf, pages)
                sent = printing.send(printer, buf.getvalue(), pages, title, auto, options)
                res, err = sent, None
            except Exception as e:
                res, err = None, e
            GLib.idle_add(done, res, err)

        def done(sent, err):
            self._set_printing(False)
            if err is not None:
                self.toast(f"Printing failed: {err}", timeout=8)
            elif sent.held:
                self._turn_sheet(sent, 0, then)
            else:
                pr = self._printer(printer)
                jobs = f"{len(sent.ids)} jobs" if len(sent.ids) > 1 else "the job"
                self.toast(f"Sent {jobs} to {pr.label if pr else printer}." + note, timeout=8)
                if then:
                    then()
            return False
        threading.Thread(target=work, daemon=True).start()

    def _turn_sheet(self, sent, i, then=None):
        """Two-sided by hand: the back of sheet *i* waits in the print queue until the
        printed sheet is back in the tray."""
        from . import printing
        h, n = sent.held[i], len(sent.held)
        dlg = Adw.AlertDialog(
            heading="Turn the Sheet Over" + (f" ({i + 1} of {n})" if n > 1 else ""),
            body=printing.turn_instructions(h.flip) + f"\n\nNext: {h.label or 'the back'}.")
        dlg.add_response("cancel", "Cancel the Rest")
        dlg.add_response("print", "Print the Back")
        dlg.set_response_appearance("print", Adw.ResponseAppearance.SUGGESTED)
        dlg.set_default_response("print")
        dlg.set_close_response("cancel")

        def chosen(d, res):
            if d.choose_finish(res) != "print":
                printing.cancel(sent, i)
                self.toast("Cancelled the rest of the job.")
                return
            try:
                printing.release(h)
            except Exception as e:
                printing.cancel(sent, i + 1)
                self.toast(f"Printing failed: {e}", timeout=8)
                return
            if i + 1 < n:
                self._turn_sheet(sent, i + 1, then)
            else:
                self.toast("Printing the last side.")
                if then:
                    then()
        dlg.choose(self, None, chosen)

    def export_pdf(self):
        """Export every piece that is switched on."""
        snaps = self._snapshots()
        if not snaps:
            return
        names = [" - ".join(x for x in (sp.artist, sp.title) if x) or "cd-insert" for sp in snaps]
        name = "".join(ch for ch in " + ".join(names) if ch not in '/\\:*?"<>|') + ".pdf"
        self._save_pdf("Export PDF", name,
                       lambda p: render_pdf(snaps, p), "Wrote {name}. Print at 100% / Actual size.")

    def print_pieces(self):
        """Print the same pages as Export PDF straight to a printer: the PDF goes
        to CUPS as is, at actual size (scaling would move registration marks)."""
        snaps = self._snapshots()
        if not snaps:
            return
        title = "  +  ".join(" - ".join(x for x in (sp.artist, sp.title) if x) or "CD insert" for sp in snaps)
        a4 = self.proj.output.paper == "a4"
        self._print_pdf(title, lambda path: render_pdf(snaps, path),
                        Gtk.PaperSize.new(Gtk.PAPER_NAME_A4 if a4 else Gtk.PAPER_NAME_LETTER),
                        {"PPDName": "A4" if a4 else "Letter", "Name": "iso_a4" if a4 else "na_letter"})

    def print_disc(self, test=False, then=None):
        """Print each disc's art (or the alignment test) to the disc tray: a
        120 mm square page, media source and type "Disc"."""
        if test:
            out = Project.from_dict({"output": self.proj.output.__dict__}).output
            printer = AppSettings.load().printer_discs
            if printer:
                self._send_to_printer(printer, "Disc alignment test",
                                      lambda buf, pages: disc_test_page(buf, out), False, dict(DISC_OPTIONS),
                                      " Load a spare disc when the printer asks.")
                return
            title, produce = "Disc alignment test", lambda path: disc_test_page(path, out)
            n = 1
        else:
            snaps = self._snapshots(need_pieces=False)
            if not snaps:
                return
            title = "  +  ".join(" - ".join(x for x in (sp.artist, sp.title) if x) or "Disc" for sp in snaps)
            produce = lambda path: render_disc_pdf(snaps, path)  # noqa: E731
            n = sum(len(sp.discs) or 1 for sp in snaps) * max(1, self.proj.output.disc_copies)
        paper = Gtk.PaperSize.new_from_ppd(DISC_PPD_SIZE, "120 × 120 mm (disc)",
                                           120 / 25.4 * 72, 120 / 25.4 * 72)
        self._print_pdf(title, produce, paper,
                        {"PPDName": DISC_PPD_SIZE, "Name": DISC_PPD_SIZE, "DisplayName": "120 × 120 mm",
                         "Width": 120.0, "Height": 120.0},
                        extra=DISC_CUPS_OPTIONS, key="_disc_print_settings",
                        sent_msg=f"Sent to {{printer}}. Load the disc tray when the printer asks "
                                 f"({n} disc{'s' if n > 1 else ''}).", then=then)

    def _print_pdf(self, title, produce, paper, portal_setup, extra=None, key="_print_settings",
                   sent_msg="Sent to {printer}.", then=None):
        """Show the print dialog, render with produce(path), and send the PDF
        to CUPS as is, at actual size. *extra* are CUPS options forced on
        the job; settings are remembered per *key* between prints."""
        extra = extra or {}
        if Path("/.flatpak-info").exists():
            # the runtime's GTK has no CUPS backend: print through the desktop portal
            self._print_portal(title, produce, portal_setup, extra, sent_msg, then)
            return
        dlg = Gtk.PrintUnixDialog(title="Print", transient_for=self, modal=True)
        dlg.set_manual_capabilities(Gtk.PrintCapabilities.PAGE_SET | Gtk.PrintCapabilities.COPIES
                                    | Gtk.PrintCapabilities.COLLATE | Gtk.PrintCapabilities.REVERSE)
        dlg.set_embed_page_setup(False)
        settings = getattr(self, key, None) or Gtk.PrintSettings()

        def force(st):
            st.set("cups-print-scaling", "none")    # actual size, never fit to page
            st.set("cups-fit-to-page", "false")
            for k, v in extra.items():
                st.set(f"cups-{k}", v)
        force(settings)
        dlg.set_settings(settings)
        setup = Gtk.PageSetup()
        setup.set_paper_size(paper)
        dlg.set_page_setup(setup)

        def response(d, resp):
            printer, settings, setup = d.get_selected_printer(), d.get_settings(), d.get_page_setup()
            d.destroy()
            if resp != Gtk.ResponseType.OK or not printer:
                return
            force(settings)
            setattr(self, key, settings)
            if not printer.accepts_pdf():
                self.toast(f"{printer.get_name()} doesn't accept PDF; use Export PDF instead.", timeout=6)
                return
            self._set_printing(True)
            import tempfile
            fd, path = tempfile.mkstemp(prefix="discdesign-", suffix=".pdf")
            import os
            os.close(fd)

            def work():
                try:
                    produce(path)
                    err = None
                except Exception as e:
                    err = e
                GLib.idle_add(send, err)

            def send(err):
                if err:
                    self._set_printing(False)
                    self.toast(f"Printing failed: {err}", timeout=6)
                    return False
                job = Gtk.PrintJob.new(title, printer, settings, setup)
                try:
                    job.set_source_file(path)
                except GLib.Error as e:
                    self._set_printing(False)
                    self.toast(f"Printing failed: {e.message}", timeout=6)
                    return False

                def sent(j, e):
                    self._set_printing(False)
                    try:
                        os.unlink(path)
                    except OSError:
                        pass
                    if e:
                        self.toast(f"Printing failed: {e.message}", timeout=6)
                    else:
                        self.toast(sent_msg.format(printer=printer.get_name()), timeout=8)
                        if then:
                            then()
                job.send(sent)
                return False
            threading.Thread(target=work, daemon=True).start()
        dlg.connect("response", response)
        dlg.present()

    def _print_portal(self, title, produce, portal_setup, extra, sent_msg, then=None):
        """Flatpak: org.freedesktop.portal.Print shows the desktop's print dialog
        (PreparePrint), then takes our PDF as a file descriptor (Print)."""
        import os
        import tempfile
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        portal = Gio.DBusProxy.new_sync(bus, Gio.DBusProxyFlags.NONE, None,
                                        "org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop",
                                        "org.freedesktop.portal.Print", None)
        sender = bus.get_unique_name()[1:].replace(".", "_")
        counter = [0]

        def request(method, args, on_response, fds=None):
            counter[0] += 1
            token = f"discdesign{os.getpid()}_{counter[0]}"
            path = f"/org/freedesktop/portal/desktop/request/{sender}/{token}"
            sub_id = [0]

            def got(_c, _s, _p, _i, _sig, params):
                bus.signal_unsubscribe(sub_id[0])
                code, results = params.unpack()
                on_response(code, results)
            sub_id[0] = bus.signal_subscribe("org.freedesktop.portal.Desktop", "org.freedesktop.portal.Request",
                                             "Response", path, None, Gio.DBusSignalFlags.NO_MATCH_RULE, got)
            args[-1]["handle_token"] = GLib.Variant("s", token)
            variant = GLib.Variant(method[1], tuple(args))
            try:
                if fds is None:
                    portal.call_sync(method[0], variant, Gio.DBusCallFlags.NONE, -1, None)
                else:
                    portal.call_with_unix_fd_list_sync(method[0], variant, Gio.DBusCallFlags.NONE, -1, fds, None)
            except GLib.Error as e:
                bus.signal_unsubscribe(sub_id[0])
                self.toast(f"Printing failed: {e.message}", timeout=6)

        settings = {"cups-print-scaling": GLib.Variant("s", "none"),
                    "cups-fit-to-page": GLib.Variant("s", "false")}
        settings.update({f"cups-{k}": GLib.Variant("s", v) for k, v in extra.items()})
        setup = {k: GLib.Variant("d" if isinstance(v, float) else "s", v) for k, v in portal_setup.items()}

        def prepared(code, results):
            if code != 0:
                return
            token = results.get("token", 0)
            self._set_printing(True)
            fd, path = tempfile.mkstemp(prefix="discdesign-", suffix=".pdf")
            os.close(fd)

            def work():
                try:
                    produce(path)
                    err = None
                except Exception as e:
                    err = e
                GLib.idle_add(send, err)

            def send(err):
                if err:
                    self._set_printing(False)
                    self.toast(f"Printing failed: {err}", timeout=6)
                    return False
                fds = Gio.UnixFDList()
                f = os.open(path, os.O_RDONLY)
                idx = fds.append(f)
                os.close(f)
                os.unlink(path)            # the portal holds its own descriptor

                def done(code, _results):
                    self._set_printing(False)
                    if code == 0:
                        self.toast(sent_msg.format(printer="the printer"), timeout=8)
                        if then:
                            then()
                    elif code == 2:
                        self.toast("Printing failed.", timeout=6)
                request(("Print", "(ssha{sv})"), ["", title, idx, {"token": GLib.Variant("u", token)}],
                        done, fds)
                return False
            threading.Thread(target=work, daemon=True).start()

        request(("PreparePrint", "(ssa{sv}a{sv}a{sv})"),
                ["", title, settings, setup, {"modal": GLib.Variant("b", True)}], prepared)

    def export_calibration(self):
        o = self.proj.output
        x, y = o.label_offset_x_mm, o.label_offset_y_mm
        self._save_pdf("Save Calibration Sheet", "avery8692-calibration.pdf",
                       lambda p: calibration_page(p, x, y), "Wrote {name}. Print it on plain paper.")

    def export_disc(self):
        """Every disc of the album as 120 mm pages for the disc tray."""
        snaps = self._snapshots(need_pieces=False)
        if not snaps:
            return
        names = [" - ".join(x for x in (sp.artist, sp.title) if x) or "disc" for sp in snaps]
        name = "".join(ch for ch in " + ".join(names) if ch not in '/\\:*?"<>|') + " - disc.pdf"
        self._save_pdf("Export Disc PDF", name, lambda p: render_disc_pdf(snaps, p),
                       "Wrote {name}. Print it to the disc tray at 100%, 120 × 120 mm.")

    def export_disc_test(self):
        out = Project.from_dict({"output": self.proj.output.__dict__}).output
        self._save_pdf("Save Disc Tray Alignment Test", "disc-tray-alignment.pdf",
                       lambda p: disc_test_page(p, out), "Wrote {name}. Print it on a spare printable disc.")

    # ---------------------------------------------------------------- disc tray offsets from a scan
    def disc_align(self, from_file=False):
        """Measure the printed alignment test on a flatbed scan (or a scan
        image) and offer the corrected offsets. The test is assumed to have
        been printed with the current diameters and offsets."""
        from . import discalign
        o = self.proj.output
        outer, inner, x0, y0 = disc_geometry(o)

        def run(produce, what):
            self.toast(f"{what}…", timeout=3)

            def work():
                try:
                    res, err = discalign.measure(*produce(), outer=outer, inner=inner), None
                except discalign.AlignError as e:
                    res, err = None, str(e)
                except Exception as e:  # scanner gone, unreadable file …
                    res, err = None, f"{type(e).__name__}: {e}"
                GLib.idle_add(show, res, err)
            threading.Thread(target=work, daemon=True).start()

        def show(res, err):
            if err:
                dlg = Adw.AlertDialog(heading="Couldn't Measure the Disc", body=err)
                dlg.add_response("ok", "OK")
                dlg.present(self)
                return False
            nx, ny = res.offsets(x0, y0)
            dlg = Adw.AlertDialog(
                heading="Disc Offsets Measured",
                body=f"{res.summary()}\n\nThe test was printed with offsets X {x0:+.2f}, Y {y0:+.2f} mm. "
                     f"Corrected: X {nx:+.2f}, Y {ny:+.2f} mm."
                     + ("\n\nThe tray can place a disc about 0.2 mm differently each time, so changes "
                        "smaller than that aren't worth chasing." if max(abs(nx - x0), abs(ny - y0)) < 0.15
                        else ""))
            dlg.add_response("cancel", "Keep Current")
            dlg.add_response("apply", "Apply")
            dlg.set_response_appearance("apply", Adw.ResponseAppearance.SUGGESTED)
            dlg.set_default_response("apply")
            dlg.set_close_response("cancel")

            def respond(_d, r):
                if r == "apply":
                    self.disc_x_row.set_value(max(-5.0, min(5.0, nx)))
                    self.disc_y_row.set_value(max(-5.0, min(5.0, ny)))
                    self.toast(f"Disc offsets set to X {nx:+.2f}, Y {ny:+.2f} mm.")
            dlg.connect("response", respond)
            dlg.present(self)
            return False

        if from_file:
            dlg = Gtk.FileDialog(title="Choose a Scan of the Alignment Test", filters=IMAGE_FILTERS())

            def done(d, res):
                try:
                    path = _path_of(d.open_finish(res))
                except GLib.Error:
                    return
                if not path:
                    self.toast("That location can't be read as a local file.")
                    return

                def load():
                    from PIL import Image
                    img = Image.open(path)
                    img.load()
                    return (img,)
                run(load, "Measuring")
            dlg.open(self, None, done)
            return

        self.toast("Looking for a scanner…", timeout=3)

        def find():
            devs = discalign.scanners()
            GLib.idle_add(found, devs)

        def found(devs):
            if not devs:
                self.toast("No scanner found. It needs SANE's scanimage (and sane-airscan for network "
                           "scanners); or use Measure Offsets from Scan Image.", timeout=8)
                return False
            dev, desc = devs[0]
            dlg = Adw.AlertDialog(
                heading="Scan the Alignment Test",
                body=f"Lay the printed alignment test face down on the glass of {desc}, clear of the "
                     "glass's edges, and close the lid. The test should have been printed with the "
                     "current diameters and offsets.")
            dlg.add_response("cancel", "Cancel")
            dlg.add_response("scan", "Scan")
            dlg.set_response_appearance("scan", Adw.ResponseAppearance.SUGGESTED)
            dlg.set_default_response("scan")
            dlg.set_close_response("cancel")

            def respond(_d, r):
                if r == "scan":
                    def say(msg):
                        GLib.idle_add(lambda: self.toast(msg, timeout=4) and False)
                    run(lambda: discalign.scan_disc(dev, progress=say), "Scanning")
            dlg.connect("response", respond)
            dlg.present(self)
            return False
        threading.Thread(target=find, daemon=True).start()

    def export_duplex_test(self, cards=False):
        """Print the duplex test to the inserts printer, stopping for the sheet to be turned
        over (even on a two-sided printer: it tests turning by hand); with no printer set, save it."""
        paper = self.proj.output.paper
        printer = AppSettings.load().printer_front
        if printer:
            media = "iso_a4_210x297mm" if paper == "a4" else "na_letter_8.5x11in"
            self._send_to_printer(printer, "Duplex test" + (" - cards" if cards else ""),
                                  lambda buf, pages: duplex_test(buf, paper, cards=cards, pages=pages),
                                  False, {"media": media})
            return
        self._save_pdf("Save Card Duplex Test" if cards else "Save Booklet Duplex Test",
                       "duplex-test-cards.pdf" if cards else "duplex-test-booklet.pdf",
                       lambda p: duplex_test(p, paper, cards=cards),
                       "Wrote {name}. Print page 1, reload the sheet, print page 2.")


class App(Adw.Application):
    def __init__(self, source: str | None = None):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.source = source
        self.win = None
        GLib.set_application_name("Disc Design")
        for name, cb in (("about", self._about),
                         ("quit", lambda *_: self.win.close() if self.win else self.quit())):
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", cb)
            self.add_action(act)

    def do_activate(self):
        if self.win is None:
            css = Gtk.CssProvider()
            css.load_from_string(CSS)
            Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css,
                                                      Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            self.win = Window(self)
            self.win.apply_appearance()
            prefs = AppSettings.load()
            if not self.source and prefs.reopen_last and Path(prefs.last_project or "/").is_file():
                self.source = prefs.last_project
        self.win.present()
        if self.source:
            p, self.source = Path(self.source).expanduser(), None
            if p.is_dir():
                self.win.open_wizard(p)
            elif p.exists():
                self.win.open_project(p)
            else:
                self.win.toast(f"{p} doesn't exist")

    def _about(self, *_):
        Adw.AboutDialog(application_name="Disc Design", application_icon=APP_ID, version=__version__,
                        developer_name="MooseOnTehLoose",
                        comments="Design and print CD jewel-case inserts and Avery 8692 disc labels "
                                 "from a folder of audio and artwork.").present(self.win)


def run(source: str | None = None):
    code = App(source).run([sys.argv[0]])
    RENDER_LOCK.acquire(timeout=10)     # a preview still being drawn would crash as pdfium shuts down
    return code
