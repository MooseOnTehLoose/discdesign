"""GTK 4 + libadwaita editor with live preview.

File choosers go through Gtk.FileDialog, which uses the desktop's file chooser
portal: network locations (SMB, SFTP, NFS, WebDAV) and bookmarks from Files
work, including inside the Flatpak sandbox.
"""
from __future__ import annotations

import sys
import threading
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk  # noqa: E402

from . import __version__  # noqa: E402
from .analyze import analyze_folder  # noqa: E402
from .fonts import FAMILIES  # noqa: E402
from .model import Disc, Project, Track, fmt_time  # noqa: E402
from .render import (DISC_INNER_RANGE, DISC_OUTER_RANGE, PIECES, calibration_page,  # noqa: E402
                     disc_geometry, disc_test_page, duplex_test, preview_keys, render_disc_pdf, render_pdf,
                     render_preview_pdf)

APP_ID = "io.github.MooseOnTehLoose.discdesign"

# Disc tray job: the PPD page size and options of a Canon driverless queue
# (the TS702a's IPP media-col-database: 120 x 120 mm, source and type "disc").
DISC_PPD_SIZE = "120x120mm"
# High quality: Normal prints discs much too light and flat (see cli.DISC_LP_OPTIONS).
DISC_CUPS_OPTIONS = {"PageSize": DISC_PPD_SIZE, "InputSlot": "Disc", "MediaType": "Disc",
                     "cupsPrintQuality": "High"}

THEMES = {
    "Midnight": ("#101418", "#f2f2f2", "#e0a84a"),
    "Paper": ("#f6f3ec", "#1d1d1d", "#b0412e"),
    "Ocean": ("#0e2a3a", "#eaf6ff", "#5fd1c4"),
    "Mono": ("#ffffff", "#000000", "#000000"),
    "Neon": ("#120b1e", "#f5f0ff", "#ff4fa3"),
}
FRONT_MODES = [("booklet", "Folded booklet (2-sided)"), ("single", "Single card")]
PAPERS = [("letter", "US Letter"), ("a4", "A4")]
CUT_MATS = [("sticky", "Adhesive mat"), ("es", "Electrostatic (ES) mat")]
BURN_SPEEDS = [(0, "Drive's choice"), (4, "4×"), (8, "8×"), (16, "16×"), (24, "24×"), (40, "40×")]
BURN_GAPS = [(0.0, "No pause (as the files are)"), (2.0, "2-second pause")]
CREASE_MODES = [("emboss", "Embossing tool"), ("score", "Light blade score"),
                ("perforate", "Perforate"), ("off", "Off")]
IMAGE_SLOTS = [("front", "Front Cover", "Booklet front, slim front, and the disc label if no disc art"),
               ("back", "Back / Tray", "Tray card and slim-case back background"),
               ("inside", "Booklet Inside", "Background for the credits panel"),
               ("disc", "Disc Label", "Art for the Avery 8692 labels")]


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


def pdf_to_texture(data: bytes, long_edge: int = 1800):
    """Rasterize the first PDF page; returns (bytes, width, height) RGB."""
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(data)
    try:
        page = doc[0]
        w, h = page.get_size()
        img = page.render(scale=long_edge / max(w, h)).to_pil().convert("RGB")
    finally:
        doc.close()
    return img.tobytes(), img.width, img.height


def _rgba_hex(rgba: Gdk.RGBA) -> str:
    return "#{:02x}{:02x}{:02x}".format(*(round(c * 255) for c in (rgba.red, rgba.green, rgba.blue)))


def _rgba(hexstr: str) -> Gdk.RGBA:
    c = Gdk.RGBA()
    if not c.parse(hexstr or "#000000"):
        c.parse("#000000")
    return c


def _path_of(f: Gio.File | None) -> str | None:
    """Local path for a chosen file. Network locations come back as FUSE paths
    (GVFS on the host, the document portal in Flatpak)."""
    return f.get_path() if f is not None else None


def _thumbnail(path: str, size: int = 112):
    """Small centre-cropped square texture of an image, or None."""
    from PIL import Image, ImageOps
    try:
        with Image.open(path) as im:
            im = ImageOps.fit(ImageOps.exif_transpose(im).convert("RGB"), (size, size))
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


class Slot:
    """One loaded album. Two can be open; they print together."""

    def __init__(self):
        self.proj = Project()
        self.loaded = False
        self.path: Path | None = None
        self.dirty = False
        self.warnings: list[str] = []
        self.busy = False


MAX_ALBUMS = 2


class Window(Adw.ApplicationWindow):
    # the active album's state
    proj = property(lambda self: self.slot.proj, lambda self, v: setattr(self.slot, "proj", v))
    project_path = property(lambda self: self.slot.path, lambda self, v: setattr(self.slot, "path", v))
    dirty = property(lambda self: self.slot.dirty, lambda self, v: setattr(self.slot, "dirty", v))
    _warnings = property(lambda self: self.slot.warnings, lambda self, v: setattr(self.slot, "warnings", v))
    slot = property(lambda self: self.slots[self.active])

    def __init__(self, app: Adw.Application):
        super().__init__(application=app, title="Disc Design")
        self.set_default_size(1320, 860)
        self.set_size_request(960, 640)
        self.slots = [Slot() for _ in range(MAX_ALBUMS)]
        self.active = 0
        self._loading = False
        self._preview_src = None
        self._preview_gen = 0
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
        header.pack_start(Gtk.Button(icon_name="folder-open-symbolic", action_name="win.open-folder",
                                     tooltip_text="Open Album Folder (Ctrl+O)"))
        self.album_toggle = Adw.ToggleGroup(valign=Gtk.Align.CENTER)
        for i in range(MAX_ALBUMS):
            self.album_toggle.add(Adw.Toggle(name=str(i), label=f"Album {i + 1}"))
        self.album_toggle.set_active_name("0")
        self.album_toggle.connect("notify::active-name", self._on_album_toggle)
        header.pack_start(self.album_toggle)
        menu = Gio.Menu()
        sec = Gio.Menu()
        sec.append("Open Album Folder…", "win.open-folder")
        sec.append("Open Project…", "win.open-project")
        sec.append("New Blank Project", "win.new")
        sec.append("Save Project", "win.save")
        sec.append("Save Project As…", "win.save-as")
        sec.append("Remove This Album", "win.close-album")
        menu.append_section(None, sec)
        sec = Gio.Menu()
        sec.append("Label Calibration Sheet…", "win.calibration")
        sec.append("Booklet Duplex Test Sheet…", "win.duplex-test")
        sec.append("Card Duplex Test Sheet…", "win.duplex-test-cards")
        sec.append("Disc Tray Alignment Test…", "win.disc-test")
        menu.append_section(None, sec)
        sec = Gio.Menu()
        sec.append("Keyboard Shortcuts", "win.show-help-overlay")
        sec.append("About Disc Design", "app.about")
        menu.append_section(None, sec)
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu,
                                       tooltip_text="Main Menu", primary=True))
        export_menu = Gio.Menu()
        export_menu.append("Export Both Albums", "win.export-both")
        export_menu.append("Export This Album Only", "win.export-one")
        print_sec = Gio.Menu()
        print_sec.append("Print Both Albums…", "win.print-both")
        print_sec.append("Print This Album Only…", "win.print-one")
        export_menu.append_section(None, print_sec)
        disc_sec = Gio.Menu()
        disc_sec.append("Export Printable Disc PDF…", "win.export-disc")
        disc_sec.append("Print on Disc…", "win.print-disc")
        export_menu.append_section(None, disc_sec)
        self.export_btn = Adw.SplitButton(label="Export PDF", action_name="win.export", menu_model=export_menu,
                                          tooltip_text="Export the selected pieces as a print-ready PDF (Ctrl+E)",
                                          dropdown_tooltip="More Export Options")
        self.export_btn.add_css_class("suggested-action")
        header.pack_end(self.export_btn)
        self.print_btn = Gtk.Button(icon_name="printer-symbolic", action_name="win.print",
                                    tooltip_text="Print the selected pieces directly (Ctrl+P)")
        header.pack_end(self.print_btn)

        self.pages = Adw.ViewStack()
        self.switcher = Adw.ViewSwitcher(stack=self.pages, policy=Adw.ViewSwitcherPolicy.WIDE)
        header.set_title_widget(self.switcher)
        bp = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 1180sp"))
        v = GObject.Value(Adw.ViewSwitcherPolicy, Adw.ViewSwitcherPolicy.NARROW)
        bp.add_setter(self.switcher, "policy", v)  # icons over labels when space is short
        self.add_breakpoint(bp)

        self.banner = Adw.Banner(button_label="Details")
        self.banner.connect("button-clicked", lambda *_: self._show_warnings())
        tv.add_top_bar(self.banner)

        # ---- body: welcome / busy / editor
        self.body = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        tv.set_content(self.body)
        self.body.add_named(self._build_welcome(), "welcome")
        self.body.add_named(self._build_welcome2(), "welcome2")
        self.busy_page = Adw.StatusPage(title="Reading Album…")
        self.busy_page.set_child(Adw.Spinner(halign=Gtk.Align.CENTER, width_request=48, height_request=48))
        self.body.add_named(self.busy_page, "busy")

        paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL, shrink_start_child=False,
                          shrink_end_child=False, resize_start_child=False, position=500)
        paned.set_start_child(self.pages)
        paned.set_end_child(self._build_preview())
        self.body.add_named(paned, "editor")

        self._build_album_page()
        self._build_tracks_page()
        self._build_art_page()
        self._build_style_page()
        self._build_print_page()
        self._build_cut_page()
        self._build_burn_page()
        self._install_actions()
        self._show_editor(False)

        # drop a folder (or a project file) anywhere on the window
        drop = Gtk.DropTarget.new(Gio.File, Gdk.DragAction.COPY)
        drop.connect("drop", self._on_window_drop)
        self.add_controller(drop)
        self.connect("close-request", self._on_close_request)

    # ================================================================ layout helpers
    def _page(self, name, title, icon):
        page = Adw.PreferencesPage()
        self.pages.add_titled_with_icon(page, name, title, icon)
        return page

    def _entry(self, group, title, getter, setter):
        row = Adw.EntryRow(title=title)
        row.connect("changed", lambda r: self._edit(lambda: setter(r.get_text())))
        group.add(row)
        self._entry_rows.append(row)
        self._loaders.append(lambda: row.set_text(getter() or ""))
        return row

    def _switch(self, group, title, getter, setter, subtitle=""):
        row = Adw.SwitchRow(title=title, subtitle=subtitle)
        row.connect("notify::active", lambda r, _p: self._edit(lambda: setter(r.get_active())))
        group.add(row)
        self._loaders.append(lambda: row.set_active(bool(getter())))
        return row

    def _combo(self, group, title, options, getter, setter, subtitle="", after=None):
        keys = [k for k, _ in options]
        row = Adw.ComboRow(title=title, subtitle=subtitle,
                           model=Gtk.StringList.new([label for _, label in options]))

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

    def _textview(self, group, getter, setter, height=150):
        tv = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=10, bottom_margin=10,
                          left_margin=12, right_margin=12, accepts_tab=False)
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
                            description="Open a folder with an album's audio files and artwork.\n"
                                        "Track lists, credits and cover art are filled in for you.\n"
                                        "Network shares from Files work too, or drop a folder here.")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, halign=Gtk.Align.CENTER)
        for label, action, classes in (("Open Album Folder…", "win.open-folder", ["pill", "suggested-action"]),
                                       ("Open Project…", "win.open-project", ["pill"]),
                                       ("Start Blank", "win.new", ["flat"])):
            b = Gtk.Button(label=label, action_name=action)
            for c in classes:
                b.add_css_class(c)
            box.append(b)
        sp.set_child(box)
        return sp

    def _build_welcome2(self):
        sp = Adw.StatusPage(icon_name="media-optical-symbolic", title="Second Album",
                            description="Load another album to print both together: two single front "
                                        "cards on one sheet, and both disc labels on one Avery 8692 sheet.\n"
                                        "Print settings are shared by both albums.")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, halign=Gtk.Align.CENTER)
        for label, action, classes in (("Open Album Folder…", "win.open-folder", ["pill", "suggested-action"]),
                                       ("Open Project…", "win.open-project", ["pill"]),
                                       ("Start Blank", "win.new", ["flat"])):
            b = Gtk.Button(label=label, action_name=action)
            for c in classes:
                b.add_css_class(c)
            box.append(b)
        sp.set_child(box)
        return sp

    def _build_album_page(self):
        page = self._page("album", "Album", "media-optical-symbolic")
        g = Adw.PreferencesGroup(title="Album")
        page.add(g)
        p = lambda: self.proj
        for key, title in [("title", "Album Title"), ("artist", "Artist"), ("year", "Year"),
                           ("genre", "Genre"), ("label", "Record Label"), ("catalog", "Catalog Number")]:
            self._entry(g, title, lambda k=key: getattr(p(), k), lambda v, k=key: setattr(p(), k, v))
        g = Adw.PreferencesGroup(title="Credits",
                                 description="One credit per line. Printed in the booklet and slim insert.")
        page.add(g)
        self._textview(g, lambda: "\n".join(p().credits),
                       lambda s: setattr(p(), "credits", [ln for ln in s.splitlines() if ln.strip()]))
        g = Adw.PreferencesGroup(title="Liner Notes", description="Printed on the booklet's inside panel.")
        page.add(g)
        self._textview(g, lambda: p().notes, lambda s: setattr(p(), "notes", s), height=180)

    # ---------------------------------------------------------------- tracks
    def _build_tracks_page(self):
        page = self._page("tracks", "Tracks", "view-list-symbolic")
        g = Adw.PreferencesGroup(title="Disc")
        page.add(g)
        btns = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER)
        add = Gtk.Button(icon_name="list-add-symbolic", tooltip_text="Add Disc")
        add.add_css_class("flat")
        add.connect("clicked", lambda *_: self.add_disc())
        self.rm_disc_btn = Gtk.Button(icon_name="list-remove-symbolic", tooltip_text="Remove This Disc")
        self.rm_disc_btn.add_css_class("flat")
        self.rm_disc_btn.connect("clicked", lambda *_: self.remove_disc())
        btns.append(add)
        btns.append(self.rm_disc_btn)
        g.set_header_suffix(btns)
        self.disc_row = Adw.ComboRow(title="Disc")
        self.disc_row.connect("notify::selected", self._on_disc_selected)
        g.add(self.disc_row)
        self.disc_title_row = Adw.EntryRow(title="Disc Subtitle (optional)")
        self.disc_title_row.connect("changed", lambda r: self._edit(
            lambda: setattr(self._disc(), "title", r.get_text())))
        g.add(self.disc_title_row)

        self.tracks_group = Adw.PreferencesGroup(title="Tracks")
        page.add(self.tracks_group)
        tb = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER)
        renum = Gtk.Button(label="Renumber", tooltip_text="Number tracks 1, 2, 3… in list order")
        renum.add_css_class("flat")
        renum.connect("clicked", lambda *_: self.renumber())
        addt = Gtk.Button(icon_name="list-add-symbolic", tooltip_text="Add Track")
        addt.add_css_class("flat")
        addt.connect("clicked", lambda *_: self.add_track())
        tb.append(renum)
        tb.append(addt)
        self.tracks_group.set_header_suffix(tb)
        self.track_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.track_list.add_css_class("boxed-list")
        self.tracks_group.add(self.track_list)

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
            self.disc_row.set_model(Gtk.StringList.new([f"Disc {x.number}" for x in self.proj.discs]))
            self.disc_row.set_selected(self.cur_disc)
            self.disc_title_row.set_text(d.title)
            self.rm_disc_btn.set_sensitive(len(self.proj.discs) > 1)
        finally:
            self._loading = was

    def refresh_tracks(self):
        self.refresh_discs()
        self.track_list.remove_all()
        d = self._disc()
        for i, t in enumerate(d.tracks):
            self.track_list.append(self._track_row(i, t))
        if not d.tracks:
            empty = Adw.ActionRow(title="No tracks", subtitle="Use + to add one")
            empty.add_css_class("dim-label")
            self.track_list.append(empty)
        self._update_disc_summary()

    def _update_disc_summary(self):
        d = self._disc()
        total = d.total_seconds
        desc = f"{len(d.tracks)} tracks · {fmt_time(total)}"
        if total > 80 * 60:
            desc += " · too long for an 80-minute CD-R"
        elif total > 74 * 60:
            desc += " · needs an 80-minute blank"
        self.tracks_group.set_description(desc)

    @staticmethod
    def _track_title(t: Track):
        return f"{t.number}. {t.title or 'Untitled'}"

    @staticmethod
    def _track_subtitle(t: Track):
        return " · ".join(b for b in (t.artist, fmt_time(t.duration) if t.duration else "", t.credits) if b)

    def _track_row(self, i: int, t: Track):
        row = Adw.ExpanderRow(use_markup=False)  # set before any text: titles are plain text
        row.set_title(self._track_title(t))
        row.set_subtitle(self._track_subtitle(t))
        row.set_expanded(i in self.expanded)
        row.connect("notify::expanded", lambda r, _p: (self.expanded.add(i) if r.get_expanded()
                                                        else self.expanded.discard(i)))

        def relabel():
            row.set_title(self._track_title(t))
            row.set_subtitle(self._track_subtitle(t))
            self._update_disc_summary()

        def set_and_relabel(attr, value):
            setattr(t, attr, value)
            relabel()
            self.changed()

        num = Adw.SpinRow.new_with_range(1, 99, 1)
        num.set_title("Number")
        num.set_value(max(1, t.number))
        num.connect("notify::value", lambda r, _p: set_and_relabel("number", int(r.get_value())))
        row.add_row(num)
        for attr, label in (("title", "Title"), ("artist", "Artist (only if different from album artist)"),
                            ("credits", "Credits, e.g. “Written by …”")):
            e = Adw.EntryRow(title=label, text=getattr(t, attr))
            e.connect("changed", lambda r, a=attr: set_and_relabel(a, r.get_text()))
            row.add_row(e)
        tm = Adw.EntryRow(title="Length (m:ss)", text=fmt_time(t.duration) if t.duration else "")

        def time_changed(r):
            v = parse_time(r.get_text())
            if v is None and r.get_text().strip():
                r.add_css_class("error")
                return
            r.remove_css_class("error")
            set_and_relabel("duration", v or 0.0)
        tm.connect("changed", time_changed)
        row.add_row(tm)

        tools = Gtk.Box(spacing=4, valign=Gtk.Align.CENTER)
        n = len(self._disc().tracks)
        for icon, tip, cb, ok in (("go-up-symbolic", "Move Up", lambda *_: self.move_track(i, -1), i > 0),
                                  ("go-down-symbolic", "Move Down", lambda *_: self.move_track(i, 1), i < n - 1),
                                  ("user-trash-symbolic", "Delete Track", lambda *_: self.delete_track(i), True)):
            b = Gtk.Button(icon_name=icon, tooltip_text=tip, sensitive=ok)
            b.add_css_class("flat")
            b.connect("clicked", cb)
            tools.append(b)
        row.add_suffix(tools)
        if t.source:
            row.set_tooltip_text(t.source)
        return row

    def add_track(self):
        d = self._disc()
        d.tracks.append(Track(number=len(d.tracks) + 1, title="New Track"))
        self.expanded = {len(d.tracks) - 1}
        self.refresh_tracks()
        self.changed()

    def delete_track(self, i):
        d = self._disc()
        if 0 <= i < len(d.tracks):
            del d.tracks[i]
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
    def _build_art_page(self):
        page = self._page("art", "Artwork", "image-x-generic-symbolic")
        g = Adw.PreferencesGroup(title="Artwork",
                                 description="Choose an image or drag one onto a row. "
                                             "Images are cropped to fill each panel.")
        page.add(g)
        self.art_rows = {}
        for key, title, sub in IMAGE_SLOTS:
            row = Adw.ActionRow(use_markup=False)
            row.set_title(title)
            row.set_subtitle(sub)
            pic = Gtk.Image(pixel_size=56, icon_name="image-x-generic-symbolic",
                            valign=Gtk.Align.CENTER, margin_top=6, margin_bottom=6)
            pic.add_css_class("dim-label")
            row.add_prefix(pic)
            choose = Gtk.Button(icon_name="document-open-symbolic", tooltip_text="Choose Image…",
                                valign=Gtk.Align.CENTER)
            choose.add_css_class("flat")
            choose.connect("clicked", lambda *_, k=key: self.pick_image(k))
            clear = Gtk.Button(icon_name="edit-clear-symbolic", tooltip_text="Remove Image",
                               valign=Gtk.Align.CENTER)
            clear.add_css_class("flat")
            clear.connect("clicked", lambda *_, k=key: self.set_image(k, ""))
            row.add_suffix(choose)
            row.add_suffix(clear)
            drop = Gtk.DropTarget.new(Gio.File, Gdk.DragAction.COPY)
            drop.connect("drop", self._on_art_drop, key)
            row.add_controller(drop)
            g.add(row)
            self.art_rows[key] = (row, pic, clear, sub)

    def _on_art_drop(self, _t, f, _x, _y, key):
        path = _path_of(f)
        if not path or Path(path).is_dir():
            return False
        self.set_image(key, path)
        return True

    def update_art_rows(self):
        for key, (row, pic, clear, sub) in self.art_rows.items():
            path = getattr(self.proj.images, key)
            tex = _thumbnail(path) if path else None
            if tex:
                pic.set_from_paintable(tex)
                pic.remove_css_class("dim-label")
            else:
                pic.set_from_icon_name("image-missing-symbolic" if path else "image-x-generic-symbolic")
                pic.add_css_class("dim-label")
            row.set_subtitle(Path(path).name if path else sub)
            row.set_tooltip_text(path or None)
            clear.set_sensitive(bool(path))

    def set_image(self, key, path):
        setattr(self.proj.images, key, path)
        self.update_art_rows()
        self.changed()

    def pick_image(self, key):
        dlg = Gtk.FileDialog(title="Choose Image", filters=IMAGE_FILTERS())
        start = getattr(self.proj.images, key) or self.proj.source_folder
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
                self.set_image(key, path)
            else:
                self.toast("That location can't be read as a local file.")
        dlg.open(self, None, done)

    # ---------------------------------------------------------------- style
    def _build_style_page(self):
        page = self._page("style", "Style", "applications-graphics-symbolic")
        st = lambda: self.proj.style
        g = Adw.PreferencesGroup(title="Colours")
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
                lambda: setattr(st(), k, _rgba_hex(b.get_rgba()))))
            row.add_suffix(btn)
            row.set_activatable_widget(btn)
            g.add(row)
            self.color_buttons[key] = btn
            self._loaders.append(lambda b=btn, k=key: b.set_rgba(_rgba(getattr(st(), k))))

        g = Adw.PreferencesGroup(title="Text")
        page.add(g)
        self._combo(g, "Font", [(f, f) for f in FAMILIES], lambda: st().font, lambda v: setattr(st(), "font", v))
        self._switch(g, "Title on Front Cover", lambda: st().title_on_front,
                     lambda v: setattr(st(), "title_on_front", v), "Print title and artist over the cover art")
        self._switch(g, "Track Lengths", lambda: st().show_durations, lambda v: setattr(st(), "show_durations", v))
        self._switch(g, "Per-Track Credits", lambda: st().show_track_credits,
                     lambda v: setattr(st(), "show_track_credits", v))
        dim = Adw.ActionRow(title="Darken Art Behind Text")
        scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 0.9, 0.05)
        scale.set_size_request(180, -1)
        scale.set_valign(Gtk.Align.CENTER)
        scale.connect("value-changed", lambda s: self._edit(
            lambda: setattr(st(), "image_dim", round(s.get_value(), 2))))
        dim.add_suffix(scale)
        g.add(dim)
        self._loaders.append(lambda: scale.set_value(st().image_dim))

        g = Adw.PreferencesGroup(title="Disc Label")
        page.add(g)
        self._switch(g, "Curved Text", lambda: st().disc_text_curved,
                     lambda v: setattr(st(), "disc_text_curved", v), "Arc the title and artist around the label")
        self._switch(g, "Track List on Label", lambda: st().disc_show_tracks,
                     lambda v: setattr(st(), "disc_show_tracks", v))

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
        out = lambda: self.proj.output
        g = Adw.PreferencesGroup(title="Include in PDF")
        page.add(g)
        for key, label in PIECES.items():
            def setter(v, k=key):
                pieces = set(out().pieces) - {k} | ({k} if v else set())
                out().pieces = [p for p in PIECES if p in pieces]
            self._switch(g, label, lambda k=key: k in out().pieces, setter)

        g = Adw.PreferencesGroup(title="Inserts")
        page.add(g)
        self._combo(g, "Standard Case Front", FRONT_MODES, lambda: out().standard_front,
                    lambda v: setattr(out(), "standard_front", v), after=self._front_mode_changed)
        self.single_back_row = self._switch(
            g, "Track List on Card Back", lambda: out().single_back,
            lambda v: setattr(out(), "single_back", v),
            "Single card: print the track list on its back, seen inside the lid when the case is open")
        self.single_back_row.connect("notify::active", lambda *_: None if self._loading else self.refresh_preview_keys())
        self._combo(g, "Paper", PAPERS, lambda: out().paper, lambda v: setattr(out(), "paper", v),
                    "Disc labels always use US Letter")
        self._switch(g, "Crop and Fold Marks", lambda: out().crop_marks, lambda v: setattr(out(), "crop_marks", v))
        self._spin(g, "Bleed", 0, 6, 0.5, 1, lambda: out().bleed_mm, lambda v: setattr(out(), "bleed_mm", v),
                   "Millimetres of artwork past the cut line")

        g = Adw.PreferencesGroup(
            title="Two-Sided Printing",
            description="Printers without automatic two-sided printing, like the Canon PIXMA G620: print "
                        "the first side, put the sheet back in, then print the second side. The booklet "
                        "(landscape) and the card sheet (portrait) turn over differently, so each has its own "
                        "test sheet and setting. Run the tests on plain paper first.")
        page.add(g)
        self._switch(g, "Rotate Booklet Inside 180°", lambda: out().inside_rotate_180,
                     lambda v: setattr(out(), "inside_rotate_180", v),
                     "Turn on if the booklet test's SIDE 2 came out upside down")
        g.add(Adw.ButtonRow(title="Save Booklet Duplex Test…", start_icon_name="document-save-symbolic",
                            action_name="win.duplex-test"))
        self._switch(g, "Rotate Card Backs 180°", lambda: out().card_back_rotate_180,
                     lambda v: setattr(out(), "card_back_rotate_180", v),
                     "Turn on if the card test's SIDE 2 came out upside down")
        g.add(Adw.ButtonRow(title="Save Card Duplex Test…", start_icon_name="document-save-symbolic",
                            action_name="win.duplex-test-cards"))

        g = Adw.PreferencesGroup(
            title="Avery 8692 Disc Labels",
            description="Print the calibration sheet on plain paper, lay it over a label sheet against a "
                        "window and measure how far off the circles are (ticks are 1 mm apart).")
        page.add(g)
        self._spin(g, "Offset X", -10, 10, 0.5, 1, lambda: out().label_offset_x_mm,
                   lambda v: setattr(out(), "label_offset_x_mm", v), "Millimetres, + moves right")
        self._spin(g, "Offset Y", -10, 10, 0.5, 1, lambda: out().label_offset_y_mm,
                   lambda v: setattr(out(), "label_offset_y_mm", v), "Millimetres, + moves down")
        self._spin(g, "Sheets", 1, 20, 1, 0, lambda: out().label_copies,
                   lambda v: setattr(out(), "label_copies", int(v)))
        g.add(Adw.ButtonRow(title="Save Calibration Sheet…", start_icon_name="document-save-symbolic",
                            action_name="win.calibration"))

        g = Adw.PreferencesGroup(
            title="Printable Discs",
            description="Print straight onto inkjet-printable discs in a Canon disc tray (TS702a "
                        "multi-purpose tray). Each disc of each album is one print. Send the job first; "
                        "load the tray only when the printer asks for it. Nothing prints outside the "
                        "printable diameter: ink past the disc's edge ends up on the tray.")
        page.add(g)
        self._spin(g, "Printable Diameter", *DISC_OUTER_RANGE, 0.5, 1, lambda: out().disc_outer_mm,
                   lambda v: setattr(out(), "disc_outer_mm", v), "Millimetres across the outer edge (disc: 120)")
        self._spin(g, "Hub Diameter", *DISC_INNER_RANGE, 0.5, 1, lambda: out().disc_inner_mm,
                   lambda v: setattr(out(), "disc_inner_mm", v),
                   "Unprinted centre, millimetres: about 41 for most discs, 22 for hub-printable ones")
        self.disc_x_row = self._spin(g, "Disc Offset X", -5, 5, 0.05, 2, lambda: out().disc_offset_x_mm,
                   lambda v: setattr(out(), "disc_offset_x_mm", v), "Millimetres, + moves the print right")
        self.disc_y_row = self._spin(g, "Disc Offset Y", -5, 5, 0.05, 2, lambda: out().disc_offset_y_mm,
                   lambda v: setattr(out(), "disc_offset_y_mm", v),
                   "Millimetres, + moves the print down (away from TOP on the test)")
        self._spin(g, "Copies of Each Disc", 1, 50, 1, 0, lambda: out().disc_copies,
                   lambda v: setattr(out(), "disc_copies", int(v)))
        self._spin(g, "Tone Correction", 0, 100, 5, 0, lambda: round(out().disc_tone * 100),
                   lambda v: setattr(out(), "disc_tone", v / 100),
                   "Percent. Discs print lighter and flatter than paper; this darkens the midtones "
                   "to compensate (tuned on a Canon TS702a). The preview shows the design itself.")
        g.add(Adw.ButtonRow(title="Print on Disc…", start_icon_name="printer-symbolic",
                            action_name="win.print-disc"))
        g.add(Adw.ButtonRow(title="Export Printable Disc PDF…", start_icon_name="document-save-symbolic",
                            action_name="win.export-disc"))
        g.add(Adw.ButtonRow(title="Print Alignment Test on Disc…", start_icon_name="printer-symbolic",
                            action_name="win.print-disc-test"))
        g.add(Adw.ButtonRow(title="Measure Offsets from Scan…", start_icon_name="scanner-symbolic",
                            action_name="win.disc-align-scan"))
        g.add(Adw.ButtonRow(title="Measure Offsets from Scan Image…", start_icon_name="image-x-generic-symbolic",
                            action_name="win.disc-align-image"))

        page.add(Adw.PreferencesGroup(
            title="Printer Settings",
            description="Print at 100% (“Actual size”), never “Fit to page”, with borderless printing off. "
                        "Load card stock and label sheets one at a time in the rear tray, with a matching "
                        "media type (e.g. Matte Photo Paper for labels)."))

    # ---------------------------------------------------------------- cut (Silhouette Cameo)
    def _build_cut_page(self):
        page = self._page("cut", "Cut", "edit-cut-symbolic")
        out = lambda: self.proj.output
        g = Adw.PreferencesGroup(
            title="Print &amp; Cut",
            description="Cut the printed inserts out on a Silhouette Cameo and crease their fold lines. "
                        "Turn on registration marks, export and print the PDF, then put the printed sheet "
                        "on a 12×12 in cutting mat with the black square at the top-left and load it.")
        page.add(g)
        self.regmark_row = self._switch(
            g, "Registration Marks", lambda: out().cut_marks, lambda v: setattr(out(), "cut_marks", v),
            "Print Silhouette marks on the pages to cut (crop marks are left off)")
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
        g.add(Adw.ButtonRow(title="Test Cut…", start_icon_name="edit-cut-symbolic", action_name="win.test-cut"))

        g = Adw.PreferencesGroup(
            title="Blade (Tool 1)",
            description="Glossy photo paper on the ES mat is tested at force 25, speed 5, AutoBlade depth 8. "
                        "For other paper, do a test cut on a scrap first: the triangle should lift out "
                        "cleanly and the mat stay unscored.")
        page.add(g)
        from .cutter import MATERIALS
        rows = {}

        def apply_material():
            m = MATERIALS.get(out().cut_material)
            if not m:
                return
            _, mat, force, speed, depth, passes, fold, fold_force = m
            rows["mat"].set_selected([k for k, _ in CUT_MATS].index(mat))
            for key, v in (("force", force), ("speed", speed), ("depth", depth), ("passes", passes)):
                rows[key].set_value(v)
            if fold and "fold" in rows:
                rows["fold"].set_selected([k for k, _ in CREASE_MODES].index(fold))
                rows["fold_force"].set_value(fold_force)
        self._combo(g, "Material", [("custom", "Custom")] + [(k, v[0]) for k, v in MATERIALS.items()],
                    lambda: out().cut_material, lambda v: setattr(out(), "cut_material", v),
                    "Fills in the settings below", after=apply_material)
        rows["mat"] = self._combo(g, "Cutting Mat", CUT_MATS, lambda: out().cut_mat,
                                  lambda v: setattr(out(), "cut_mat", v))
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
            description="Creased before cutting. The embossing tool gives the cleanest fold; a light blade "
                        "score or a perforation works without it.")
        page.add(g)
        rows["fold"] = self._combo(g, "Crease With", CREASE_MODES, lambda: out().crease_mode,
                                   lambda v: setattr(out(), "crease_mode", v))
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
        """The albums in the PDF that Export makes (both when two are loaded)."""
        slots = self._loaded_slots() or [self.slot]
        snaps = []
        for sl in slots:
            sp = Project.from_dict(sl.proj.to_dict())
            sp.output = Project.from_dict({"output": self.proj.output.__dict__}).output
            snaps.append(sp)
        return snaps

    def refresh_cut_sheets(self):
        if not self.slot.loaded:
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
            both = len(batch) > 1
            marks = self.proj.output.cut_marks
            self.cut_group.set_description(
                (f"Error: {err}" if err else
                 ("Pages of the PDF from Export Both." if both else "Pages of the exported PDF.") +
                 ("" if marks else " Turn on Registration Marks and export again before cutting.")))
            for sh in sheets:
                row = Adw.ActionRow(title=f"Page {sh.page}: {sh.title}", use_markup=False)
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

    def save_cut_commands(self, sheet):
        from .cutter import build_job, job_text
        text = job_text(build_job(sheet, self._settings()))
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
        from .cutter import build_job
        self._confirm_cut(
            f"Cut Page {sheet.page}?",
            f"{sheet.title}: {sheet.summary}.\n\nPut the printed page {sheet.page} face up on the 12×12 in mat, "
            "black square at the top-left corner, and load the mat with the arrow button."
            + ("\n\nFold lines are creased with the embossing tool in tool "
               f"{self.proj.output.crease_holder}, so have it fitted." if sheet.creases and
               self.proj.output.crease_mode == "emboss" else ""),
            build_job(sheet, self._settings()), f"page {sheet.page}")

    def test_cut(self):
        from .cutter import build_test_cut
        self._confirm_cut(
            "Test Cut?",
            "Cuts a 10 mm square with a triangle inside, 10 mm in from the top-left corner of the mat. "
            "Put a scrap of the card stock there and load the mat.",
            build_test_cut(self._settings()), "test cut")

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
                done = what if what.startswith("page") else f"the {what}"   # "page 1", "the test cut"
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
        if not hasattr(self, "burn_info_row") or not self.slot.loaded:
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
    def _build_preview(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.add_css_class("view")
        bar = Gtk.Box(spacing=8, margin_start=12, margin_end=12, margin_top=8, margin_bottom=8)
        self.preview_title = Adw.WindowTitle(title="", subtitle="", hexpand=True, halign=Gtk.Align.START)
        bar.append(self.preview_title)
        self.preview_spinner = Adw.Spinner(visible=False)
        bar.append(self.preview_spinner)
        self.preview_dd = Gtk.DropDown(tooltip_text="Piece to preview")
        self.preview_dd.connect("notify::selected", lambda *_: self.schedule_preview(0))
        bar.append(self.preview_dd)
        box.append(bar)
        box.append(Gtk.Separator())
        self.preview_error = Gtk.Label(wrap=True, visible=False, margin_top=12, css_classes=["error"])
        box.append(self.preview_error)
        self.picture = Gtk.Picture(content_fit=Gtk.ContentFit.CONTAIN, can_shrink=True, hexpand=True,
                                   vexpand=True, margin_start=18, margin_end=18, margin_top=18, margin_bottom=18)
        box.append(self.picture)
        self._pkeys = []
        self.refresh_preview_keys()
        return box

    def refresh_preview_keys(self):
        sel = self.preview_dd.get_selected()
        cur = self._pkeys[sel][0] if self._pkeys and sel < len(self._pkeys) else None
        self._pkeys = preview_keys(self.proj, len(self._loaded_slots()))
        keys = [k for k, _ in self._pkeys]
        self.preview_dd.set_model(Gtk.StringList.new([label for _, label in self._pkeys]))
        self.preview_dd.set_selected(keys.index(cur) if cur in keys else 0)

    def schedule_preview(self, delay=300):
        if self._preview_src:
            GLib.source_remove(self._preview_src)
        self._preview_src = GLib.timeout_add(delay, self._render_preview)

    def _render_preview(self):
        self._preview_src = None
        i = self.preview_dd.get_selected()
        if not self._pkeys or i >= len(self._pkeys):
            return False
        key = self._pkeys[i][0]
        snap = Project.from_dict(self.proj.to_dict())
        snap.output = self.proj.output
        batch = [Project.from_dict(sl.proj.to_dict()) for sl in self._loaded_slots()] or [snap]
        self._preview_gen += 1
        gen = self._preview_gen
        self.preview_spinner.set_visible(True)

        def work():
            try:
                res, err = pdf_to_texture(render_preview_pdf(snap, key, batch)), None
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
        data, w, h = res
        self.picture.set_paintable(
            Gdk.MemoryTexture.new(w, h, Gdk.MemoryFormat.R8G8B8, GLib.Bytes.new(data), w * 3))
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
        self._update_titles()
        self.schedule_preview()
        if self.pages.get_visible_child_name() == "cut":
            if getattr(self, "_cut_src", None):
                GLib.source_remove(self._cut_src)
            self._cut_src = GLib.timeout_add(400, lambda: (setattr(self, "_cut_src", None),
                                                           self.refresh_cut_sheets(), False)[2])

    def _update_titles(self):
        p = self.proj
        self.preview_title.set_title(p.title or "Untitled")
        self.preview_title.set_subtitle(p.artist or "")
        mark = "• " if self.dirty else ""
        self.set_title(f"{mark}{p.title} – Disc Design" if p.title else "Disc Design")
        for i, sl in enumerate(self.slots):
            t = self.album_toggle.get_toggle_by_name(str(i))
            name = sl.proj.title if sl.loaded and sl.proj.title else f"Album {i + 1}"
            if len(name) > 14:
                name = name[:13].rstrip() + "…"
            t.set_label(("• " if sl.dirty else "") + name)
            t.set_tooltip(f"Album {i + 1}: " + (" - ".join(x for x in (sl.proj.artist, sl.proj.title) if x)
                                                 or "untitled") if sl.loaded else
                          f"Album {i + 1}: empty. Load an album to print two at once.")
        both = len(self._loaded_slots()) > 1
        self.export_btn.set_label("Export Both" if both else "Export PDF")
        self.lookup_action("export-both").set_enabled(both)
        self.lookup_action("print-both").set_enabled(both)
        self.lookup_action("close-album").set_enabled(self.slot.loaded)

    def _loaded_slots(self) -> list[Slot]:
        return [sl for sl in self.slots if sl.loaded]

    def _other_loaded(self) -> Slot | None:
        return next((sl for sl in self.slots if sl is not self.slot and sl.loaded), None)

    def _on_album_toggle(self, group, _p):
        i = int(group.get_active_name() or 0)
        if i != self.active:
            self.switch_album(i)

    def switch_album(self, i: int):
        self.active = i
        if self.album_toggle.get_active_name() != str(i):
            self.album_toggle.set_active_name(str(i))
        if self.slot.busy:
            self.body.set_visible_child_name("busy")
            self.switcher.set_visible(False)
        elif self.slot.loaded:
            self.load_into_ui(keep_dirty=True)
        else:
            self._show_editor(False)
        self._set_warnings(self._warnings)
        self._update_titles()

    def _front_mode_changed(self):
        self.single_back_row.set_sensitive(self.proj.output.standard_front == "single")
        self.refresh_preview_keys()

    def load_into_ui(self, keep_dirty=False):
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
        self.single_back_row.set_sensitive(self.proj.output.standard_front == "single")
        self.refresh_preview_keys()
        if not keep_dirty:
            self.dirty = False
        self.slot.loaded = True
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
        self.body.set_visible_child_name("editor" if on else ("welcome" if self.active == 0 else "welcome2"))
        self.switcher.set_visible(on)
        for name in ("save", "save-as"):
            act = self.lookup_action(name)
            if act:
                act.set_enabled(on)
        for name in ("export", "print", "print-one"):
            act = self.lookup_action(name)
            if act:
                act.set_enabled(bool(self._loaded_slots()))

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
        app = self.get_application()
        for name, cb, accels in [
            ("open-folder", lambda *_: self._confirm_discard(self.choose_folder), ["<Control>o"]),
            ("open-project", lambda *_: self._confirm_discard(self.choose_project), ["<Control><Shift>o"]),
            ("new", lambda *_: self._confirm_discard(self.new_project), ["<Control>n"]),
            ("save", lambda *_: self.save_project(), ["<Control>s"]),
            ("save-as", lambda *_: self.save_project(ask=True), ["<Control><Shift>s"]),
            ("export", lambda *_: self.export_pdf(), ["<Control>e"]),
            ("export-both", lambda *_: self.export_pdf(both=True), []),
            ("export-one", lambda *_: self.export_pdf(both=False), ["<Control><Shift>e"]),
            ("print", lambda *_: self.print_pieces(), ["<Control>p"]),
            ("print-both", lambda *_: self.print_pieces(both=True), []),
            ("print-one", lambda *_: self.print_pieces(both=False), ["<Control><Shift>p"]),
            ("close-album", lambda *_: self._confirm_discard(self.close_album), []),
            ("album-1", lambda *_: self.switch_album(0), ["<Control>1"]),
            ("album-2", lambda *_: self.switch_album(1), ["<Control>2"]),
            ("calibration", lambda *_: self.export_calibration(), []),
            ("duplex-test", lambda *_: self.export_duplex_test(), []),
            ("duplex-test-cards", lambda *_: self.export_duplex_test(cards=True), []),
            ("test-cut", lambda *_: self.test_cut(), []),
            ("export-disc", lambda *_: self.export_disc(), []),
            ("print-disc", lambda *_: self.print_disc(), []),
            ("print-disc-test", lambda *_: self.print_disc(test=True), []),
            ("disc-test", lambda *_: self.export_disc_test(), []),
            ("disc-align-scan", lambda *_: self.disc_align(), []),
            ("disc-align-image", lambda *_: self.disc_align(from_file=True), []),
        ]:
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", cb)
            self.add_action(act)
            if accels:
                app.set_accels_for_action(f"win.{name}", accels)
        self.set_help_overlay(self._shortcuts())

    @staticmethod
    def _shortcuts():
        win = Gtk.ShortcutsWindow(modal=True)
        sec = Gtk.ShortcutsSection(visible=True)
        grp = Gtk.ShortcutsGroup(title="General")
        for accel, title in [("<Control>o", "Open album folder"), ("<Control><Shift>o", "Open project"),
                             ("<Control>n", "New blank project"), ("<Control>s", "Save project"),
                             ("<Control><Shift>s", "Save project as"),
                             ("<Control>e", "Export PDF (both albums when two are loaded)"),
                             ("<Control><Shift>e", "Export this album only"),
                             ("<Control>1", "Album 1"), ("<Control>2", "Album 2"),
                             ("<Control>q", "Quit")]:
            grp.add_shortcut(Gtk.ShortcutsShortcut(accelerator=accel, title=title))
        sec.add_group(grp)
        win.add_section(sec)
        return win

    def _confirm_discard(self, then):
        if not self.dirty:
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

    def _on_close_request(self, _w):
        dirty = [i for i, sl in enumerate(self.slots) if sl.loaded and sl.dirty]
        if not dirty:
            return False
        if self.active not in dirty:
            self.switch_album(dirty[0])
        self._confirm_discard(self.close)  # close() asks again for the next unsaved album
        return True

    def close_album(self):
        """Empty the current album slot; a second album moves up to slot 1."""
        self.slots[self.active] = Slot()
        if self.active == 0 and self.slots[1].loaded:
            self.slots[0], self.slots[1] = self.slots[1], Slot()
        self.switch_album(0 if not self.slots[self.active].loaded else self.active)
        if not self.slot.loaded:
            self._show_editor(False)
        self._update_titles()

    def _on_window_drop(self, _t, f, _x, _y):
        path = _path_of(f)
        if not path:
            return False
        p = Path(path)
        if p.is_dir():
            self._confirm_discard(lambda: self.open_folder(p))
        elif p.suffix.lower() == ".json":
            self._confirm_discard(lambda: self.open_project(p))
        else:
            return False
        return True

    # ---------------------------------------------------------------- file actions
    def _initial_folder(self, dlg):
        start = self.proj.source_folder or (str(self.project_path.parent) if self.project_path else "")
        if start and Path(start).is_dir():
            dlg.set_initial_folder(Gio.File.new_for_path(start))

    def _shared_look(self):
        """(style, output) for an album loaded into the current slot: print
        settings are shared with the other album; the look carries over."""
        other = self._other_loaded()
        style = self.proj.style if self.slot.loaded else (other.proj.style if other else self.proj.style)
        output = other.proj.output if other else self.proj.output
        return Project.from_dict({"style": style.__dict__}).style, output

    def new_project(self):
        style, output = self._shared_look()
        self.proj = Project(style=style, output=output)
        self.project_path = None
        self._set_warnings([])
        self.load_into_ui()

    def choose_folder(self):
        dlg = Gtk.FileDialog(title="Open Album Folder")
        self._initial_folder(dlg)

        def done(d, res):
            try:
                path = _path_of(d.select_folder_finish(res))
            except GLib.Error:
                return
            if path:
                self.open_folder(Path(path))
            else:
                self.toast("That location can't be opened as a folder.")
        dlg.select_folder(self, None, done)

    def open_folder(self, path: Path):
        """Analyze in a background thread: network shares can be slow."""
        slot = self.slot
        slot.busy = True
        self.busy_page.set_description(GLib.markup_escape_text(str(path)))
        self.body.set_visible_child_name("busy")
        self.switcher.set_visible(False)
        keep_style, keep_out = self._shared_look()

        def work():
            try:
                proj, warns, err = *analyze_folder(path), None
            except Exception as e:
                proj, warns, err = None, [], e
            GLib.idle_add(finish, proj, warns, err)

        def finish(proj, warns, err):
            slot.busy = False
            if err is not None:
                if slot is self.slot:
                    self._show_editor(slot.loaded)
                self.toast(f"Couldn't read {path.name}: {err}", timeout=6)
                return False
            proj.style, proj.output = keep_style, keep_out  # keep the look; share printer setup
            slot.proj, slot.path, slot.warnings, slot.loaded = proj, None, warns, True
            slot.dirty = True
            if slot is self.slot:
                self.load_into_ui(keep_dirty=True)
                self._set_warnings(warns)
            self._update_titles()
            self.toast(f"Found {len(proj.all_tracks)} tracks on {len(proj.discs)} disc(s) in {path.name}")
            return False
        threading.Thread(target=work, daemon=True).start()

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
        other = self._other_loaded()
        if other:  # print settings are shared with the album already open
            proj.output = other.proj.output
        self.proj = proj
        self.project_path = path
        self._set_warnings([])
        self.load_into_ui()
        missing = [k for k in ("front", "back", "inside", "disc")
                   if getattr(proj.images, k) and not Path(getattr(proj.images, k)).exists()]
        if missing:
            self.toast("Some artwork can't be found: " + ", ".join(missing), timeout=6)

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

    def _snapshots(self, both: bool | None, need_pieces=True):
        """Copies of the album(s) to render: the current one, or both (the
        default when two are loaded), sharing the current output settings."""
        loaded = self._loaded_slots()
        if both is None:
            both = len(loaded) > 1
        slots = loaded if both else [self.slot]
        if not slots or not slots[0].loaded:
            return None
        if need_pieces and not self.proj.output.pieces:
            self.toast("Turn on at least one piece on the Print page.")
            self.pages.set_visible_child_name("print")
            return None
        snaps = []
        for sl in slots:
            snap = Project.from_dict(sl.proj.to_dict())
            snap.output = Project.from_dict({"output": self.proj.output.__dict__}).output
            snaps.append(snap)
        return snaps

    def export_pdf(self, both: bool | None = None):
        """Export the current album, or both albums together (the default when
        two are loaded): their single cards and disc labels then share sheets."""
        snaps = self._snapshots(both)
        if not snaps:
            return
        names = [" - ".join(x for x in (sp.artist, sp.title) if x) or "cd-insert" for sp in snaps]
        name = "".join(ch for ch in " + ".join(names) if ch not in '/\\:*?"<>|') + ".pdf"
        self._save_pdf("Export Both Albums" if len(snaps) > 1 else "Export PDF", name,
                       lambda p: render_pdf(snaps, p), "Wrote {name}. Print at 100% / Actual size.")

    def print_pieces(self, both: bool | None = None):
        """Print the same pages as Export PDF straight to a printer: the PDF goes
        to CUPS as is, at actual size (scaling would move registration marks)."""
        snaps = self._snapshots(both)
        if not snaps:
            return
        title = "  +  ".join(" - ".join(x for x in (sp.artist, sp.title) if x) or "CD insert" for sp in snaps)
        a4 = self.proj.output.paper == "a4"
        self._print_pdf(title, lambda path: render_pdf(snaps, path),
                        Gtk.PaperSize.new(Gtk.PAPER_NAME_A4 if a4 else Gtk.PAPER_NAME_LETTER),
                        {"PPDName": "A4" if a4 else "Letter", "Name": "iso_a4" if a4 else "na_letter"})

    def print_disc(self, both: bool | None = None, test=False):
        """Print each disc's art (or the alignment test) to the disc tray: a
        120 mm square page, media source and type "Disc"."""
        if test:
            out = Project.from_dict({"output": self.proj.output.__dict__}).output
            title, produce = "Disc alignment test", lambda path: disc_test_page(path, out)
            n = 1
        else:
            snaps = self._snapshots(both, need_pieces=False)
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
                                 f"({n} disc{'s' if n > 1 else ''}).")

    def _print_pdf(self, title, produce, paper, portal_setup, extra=None, key="_print_settings",
                   sent_msg="Sent to {printer}."):
        """Show the print dialog, render with produce(path), and send the PDF
        to CUPS as is, at actual size. *extra* are CUPS options forced on
        the job; settings are remembered per *key* between prints."""
        extra = extra or {}
        if Path("/.flatpak-info").exists():
            # the runtime's GTK has no CUPS backend: print through the desktop portal
            self._print_portal(title, produce, portal_setup, extra, sent_msg)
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
            self.print_btn.set_sensitive(False)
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
                    self.print_btn.set_sensitive(True)
                    self.toast(f"Printing failed: {err}", timeout=6)
                    return False
                job = Gtk.PrintJob.new(title, printer, settings, setup)
                try:
                    job.set_source_file(path)
                except GLib.Error as e:
                    self.print_btn.set_sensitive(True)
                    self.toast(f"Printing failed: {e.message}", timeout=6)
                    return False

                def sent(j, e):
                    self.print_btn.set_sensitive(True)
                    try:
                        os.unlink(path)
                    except OSError:
                        pass
                    if e:
                        self.toast(f"Printing failed: {e.message}", timeout=6)
                    else:
                        self.toast(sent_msg.format(printer=printer.get_name()), timeout=8)
                job.send(sent)
                return False
            threading.Thread(target=work, daemon=True).start()
        dlg.connect("response", response)
        dlg.present()

    def _print_portal(self, title, produce, portal_setup, extra, sent_msg):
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
            self.print_btn.set_sensitive(False)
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
                    self.print_btn.set_sensitive(True)
                    self.toast(f"Printing failed: {err}", timeout=6)
                    return False
                fds = Gio.UnixFDList()
                f = os.open(path, os.O_RDONLY)
                idx = fds.append(f)
                os.close(f)
                os.unlink(path)            # the portal holds its own descriptor

                def done(code, _results):
                    self.print_btn.set_sensitive(True)
                    if code == 0:
                        self.toast(sent_msg.format(printer="the printer"), timeout=8)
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

    def export_disc(self, both: bool | None = None):
        """Every disc of the album(s) as 120 mm pages for the disc tray."""
        snaps = self._snapshots(both, need_pieces=False)
        if not snaps:
            return
        names = [" - ".join(x for x in (sp.artist, sp.title) if x) or "disc" for sp in snaps]
        name = "".join(ch for ch in " + ".join(names) if ch not in '/\\:*?"<>|') + " - printable disc.pdf"
        self._save_pdf("Export Printable Disc PDF", name, lambda p: render_disc_pdf(snaps, p),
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
        paper = self.proj.output.paper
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
        self.set_accels_for_action("app.quit", ["<Control>q"])

    def do_activate(self):
        if self.win is None:
            self.win = Window(self)
        self.win.present()
        if self.source:
            p, self.source = Path(self.source).expanduser(), None
            if p.is_dir():
                self.win.open_folder(p)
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
    return App(source).run([sys.argv[0]])
