"""The Preferences window: every app-wide setting, and what new projects start with."""
from __future__ import annotations

import threading
from dataclasses import asdict


from gi.repository import Adw, Gdk, GLib, Gtk

from . import shortcuts
from .fonts import families
from .model import CASES, Output, Style, TrackLayout, apply_case
from .render import (DISC_CHOICES, DISC_INNER_RANGE, DISC_MEDIA, DISC_OUTER_RANGE,
                     apply_disc_choice, disc_choice)
from .settings import BIO_SOURCES, MACHINE_FIELDS, OWN_STYLE, AppSettings, list_designs

# these say what a project is, so changing the default leaves the open project alone
STRUCTURE = {"pieces", "case_type", "disc_kind", "standard_front", "single_back", "tray_back"}
TRACK_PIECES = [("tray", "Tray Card"), ("booklet_in", "Booklet Inside"), ("card_back", "Card Back"),
                ("slim", "Slim Insert"), ("disc", "Disc")]
TRACK_SIZES = [(0.0, "Automatic")] + [(float(k), f"{k} pt") for k in (5, 6, 7, 8, 9, 10, 11, 12, 14, 16)]


class Preferences(Adw.Window):
    def __init__(self, win):
        w, h = win.get_width(), win.get_height()
        super().__init__(title="Preferences", transient_for=win, modal=True,
                         default_width=w if w > 0 else 1320, default_height=h if h > 0 else 860)
        self.set_size_request(720, 480)
        if win.is_maximized():
            self.maximize()
        self.win = win
        self._touched = False           # the open project was changed too
        self._loading = True
        self._loaders = []              # fill the rows in from self.out and self.style
        self.read()

        self.stack = Gtk.Stack()
        self.toasts = Adw.ToastOverlay(child=self.stack)
        self.sidebar = Gtk.ListBox(css_classes=["navigation-sidebar"])
        self.sidebar.connect("row-selected", lambda _l, r: r and self.show_page(r.get_name()))
        self.content_title = Adw.WindowTitle(title="")
        side = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=self.sidebar, hscrollbar_policy=Gtk.PolicyType.NEVER))
        side.add_top_bar(Adw.HeaderBar(show_title=True))
        body = Adw.ToolbarView(content=self.toasts)
        body.add_top_bar(Adw.HeaderBar(title_widget=self.content_title))
        self.split = Adw.NavigationSplitView(
            sidebar=Adw.NavigationPage(title="Preferences", child=side),
            content=Adw.NavigationPage(title="Settings", child=body),
            min_sidebar_width=220, max_sidebar_width=260)
        self.set_content(self.split)

        self.pages = {}
        for key, title, icon, build in (
                ("general", "General", "preferences-system-symbolic", self._general),
                ("shortcuts", "Keyboard Shortcuts", "input-keyboard-symbolic", self._shortcuts),
                ("projects", "New Projects", "document-new-symbolic", self._projects),
                ("style", "New Project Style", "applications-graphics-symbolic", self._style),
                ("printing", "Printing", "printer-symbolic", self._printing),
                ("labels", "Disc Labels", "view-paged-symbolic", self._labels),
                ("discs", "Disc", "media-optical-symbolic", self._discs),
                ("cutting", "Cutting", "edit-cut-symbolic", self._cutting),
                ("burning", "Burning", "media-record-symbolic", self._burning),
                ("lookup", "Online Lookup", "network-workgroup-symbolic", self._lookup)):
            page = Adw.PreferencesPage()
            build(page)
            self.stack.add_named(page, key)
            self.pages[key] = title
            box = Gtk.Box(spacing=12)
            box.append(Gtk.Image(icon_name=icon))
            box.append(Gtk.Label(label=title, xalign=0))
            self.sidebar.append(Gtk.ListBoxRow(child=box, name=key))
        self.refresh()
        self.sidebar.select_row(self.sidebar.get_row_at_index(0))
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", lambda _c, k, *_: k == Gdk.KEY_Escape and (self.close() or True))
        self.add_controller(keys)
        self.connect("close-request", self._on_close)

    def show_page(self, key: str):
        self.stack.set_visible_child_name(key)
        self.content_title.set_title(self.pages[key])
        self.split.set_show_content(True)
        for i in range(len(self.pages)):
            row = self.sidebar.get_row_at_index(i)
            if row.get_name() == key and not row.is_selected():
                self.sidebar.select_row(row)

    # ---------------------------------------------------------------- the values
    def read(self):
        """What a new project would get now."""
        prefs = AppSettings.load()
        self.out = self.win.new_output()
        self.style = Style.from_dict(prefs.default_style or self.win.proj.style.__dict__)

    def refresh(self):
        self._loading = True
        try:
            for fn in self._loaders:
                fn()
        finally:
            self._loading = False

    def toast(self, text):
        self.toasts.add_toast(Adw.Toast(title=GLib.markup_escape_text(text), timeout=5))

    def save(self, **values) -> AppSettings:
        try:
            return AppSettings.update(**values)
        except OSError as e:
            self.toast(f"Couldn't save that: {e}")
            return AppSettings.load()

    def edit_out(self, fn):
        """Change the print, cut and burn settings of new projects, and of the open one."""
        if self._loading:
            return
        before = asdict(self.out)
        fn(self.out)
        after = asdict(self.out)
        new = {k: v for k, v in after.items() if before[k] != v}
        from .cutter import emboss_allowed
        if self.out.crease_mode == "emboss" and not emboss_allowed(self.out.cut_mat):  # cutter.check_settings
            self.out.crease_mode = "score"
            after["crease_mode"] = "score"
            new = {k: v for k, v in after.items() if before[k] != v}
            self.toast("The embossing tool needs the embossing mat, which isn't supported yet: fold lines "
                       "use a light blade score")
        if not new:
            return
        machine = dict(AppSettings.load().machine)
        plain = asdict(Output())
        machine.update({k: after[k] for k in MACHINE_FIELDS if k in new or after[k] != plain[k]})
        self.save(default_output={k: v for k, v in after.items() if k not in MACHINE_FIELDS}, machine=machine)
        if self.win.loaded:
            for k, v in new.items():
                if k not in STRUCTURE and getattr(self.win.proj.output, k) != v:
                    setattr(self.win.proj.output, k, v)
                    self._touched = True
        self.refresh()

    def edit_style(self, fn):
        if self._loading:
            return
        fn(self.style)
        self.save(default_style=asdict(self.style))
        self.refresh()

    def _on_close(self, _w):
        self.win.preferences_closed(self._touched)
        return False

    # ---------------------------------------------------------------- rows
    def group(self, page, title="", description=""):
        g = Adw.PreferencesGroup(title=title, description=description)
        page.add(g)
        return g

    @staticmethod
    def _add(group, row):
        (group.add_row if isinstance(group, Adw.ExpanderRow) else group.add)(row)
        return row

    def switch(self, g, title, get, put, subtitle=""):
        row = self._add(g, Adw.SwitchRow(title=title, subtitle=subtitle))
        row.connect("notify::active", lambda r, _p: None if self._loading else put(r.get_active()))
        self._loaders.append(lambda: row.set_active(bool(get())))
        return row

    def combo(self, g, title, options, get, put, subtitle=""):
        keys = [k for k, _ in options]
        row = self._add(g, Adw.ComboRow(title=title, subtitle=subtitle,
                                        model=Gtk.StringList.new([label for _, label in options])))
        row.connect("notify::selected", lambda r, _p: None if self._loading or not 0 <= r.get_selected() < len(keys)
                    else put(keys[r.get_selected()]))
        self._loaders.append(lambda: row.set_selected(keys.index(get()) if get() in keys else 0))
        return row

    def spin(self, g, title, lo, hi, step, digits, get, put, subtitle=""):
        row = self._add(g, Adw.SpinRow.new_with_range(lo, hi, step))
        row.set_title(title)
        row.set_subtitle(subtitle)
        row.set_digits(digits)
        row.connect("notify::value", lambda r, _p: None if self._loading else put(
            int(round(r.get_value())) if digits == 0 else round(r.get_value(), digits)))
        self._loaders.append(lambda: row.set_value(float(get())))
        return row

    def color(self, g, title, get, put):
        from .gui import _rgba, _rgba_hex
        row = self._add(g, Adw.ActionRow(title=title))
        btn = Gtk.ColorDialogButton(dialog=Gtk.ColorDialog(with_alpha=False), valign=Gtk.Align.CENTER)
        btn.connect("notify::rgba", lambda b, _p: None if self._loading else put(_rgba_hex(b.get_rgba())))
        row.add_suffix(btn)
        row.set_activatable_widget(btn)
        row.button = btn
        self._loaders.append(lambda: btn.set_rgba(_rgba(get())))
        return row

    # rows for one field of Output (o_...) or Style (s_...)
    def _bound(self, kind, field, scale=1):
        obj = (lambda: self.out) if kind == "o" else (lambda: self.style)
        edit = self.edit_out if kind == "o" else self.edit_style

        def get():
            v = getattr(obj(), field)
            return round(v * scale, 4) if scale != 1 else v
        return get, lambda v: edit(lambda x: setattr(x, field, v / scale if scale != 1 else v))

    def button(self, g, title, icon, cb):
        row = Adw.ButtonRow(title=title, start_icon_name=icon)
        row.connect("activated", lambda *_: cb())
        return self._add(g, row)

    # ---------------------------------------------------------------- pages
    def _general(self, page):
        prefs = AppSettings.load
        g = self.group(page, "Appearance")
        self.combo(g, "Colour Scheme", [("system", "Follow the System"), ("light", "Light"), ("dark", "Dark")],
                   lambda: prefs().appearance,
                   lambda v: (self.save(appearance=v), self.win.apply_appearance()))
        g = self.group(page, "Projects")
        self.switch(g, "Reopen the Last Project", lambda: prefs().reopen_last,
                    lambda v: self.save(reopen_last=v), "When Disc Design starts")
        self.folder_row = Adw.ActionRow(title="Music Folder", use_markup=False)
        choose = Gtk.Button(label="Choose…", valign=Gtk.Align.CENTER)
        choose.connect("clicked", lambda *_: self._choose_folder())
        clear = Gtk.Button(icon_name="edit-clear-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Forget this folder",
                           css_classes=["flat"])
        clear.connect("clicked", lambda *_: (self.save(music_folder=""), self.refresh()))
        self.folder_row.add_suffix(clear)
        self.folder_row.add_suffix(choose)
        g.add(self.folder_row)

        def show_folder():
            f = prefs().music_folder
            self.folder_row.set_subtitle(f or "Not set. File dialogs start here when no project is open")
            clear.set_visible(bool(f))
        self._loaders.append(show_folder)
        g = self.group(page, "Editing", "How far the arrow keys move the selected element.")
        self.spin(g, "Arrow Keys", 0.1, 10, 0.1, 1, lambda: prefs().nudge_mm, lambda v: self.save(nudge_mm=v),
                  "Millimetres")
        self.spin(g, "Arrow Keys with Shift", 0.5, 50, 0.5, 1, lambda: prefs().nudge_big_mm,
                  lambda v: self.save(nudge_big_mm=v), "Millimetres")
        g = self.group(page, "Reset")
        self.button(g, "Reset All Preferences…", "edit-undo-symbolic", self._confirm_reset)

    def _choose_folder(self):
        from .gui import _path_of
        dlg = Gtk.FileDialog(title="Choose Music Folder")

        def done(d, res):
            try:
                path = _path_of(d.select_folder_finish(res))
            except GLib.Error:
                return
            if path:
                self.save(music_folder=path)
                self.refresh()
        dlg.select_folder(self, None, done)

    def _confirm_reset(self):
        dlg = Adw.AlertDialog(heading="Reset All Preferences?",
                              body="Shortcuts, printers, calibration and what new projects start with go back to "
                                   "Disc Design's defaults. Projects, saved designs and your Discogs and Last.fm "
                                   "keys are kept.")
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("reset", "Reset")
        dlg.set_response_appearance("reset", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.connect("response", lambda _d, r: self.reset_all() if r == "reset" else None)
        dlg.present(self)

    def reset_all(self):
        old, new = AppSettings.load(), AppSettings()
        for k in ("lastfm_api_key", "discogs_token", "window_width", "window_height", "window_maximized",
                  "last_project"):
            setattr(new, k, getattr(old, k))
        try:
            new.save()
        except OSError as e:
            self.toast(f"Couldn't save that: {e}")
        self.out, self.style = Output(), Style()
        self.refresh()
        self.win.apply_shortcuts()
        self.win.apply_appearance()
        self.toast("Preferences are back to their defaults.")

    # ---- shortcuts
    def _shortcuts(self, page):
        g = self.group(page, "", "Click a shortcut to change it. Taking one that's in use moves it here.")
        self.button(g, "Reset All Shortcuts", "edit-undo-symbolic", lambda: (
            self.save(shortcuts={}), self.win.apply_shortcuts(), self.refresh()))
        self.shortcut_rows = {}
        for title, rows in shortcuts.SHORTCUTS.items():
            g = self.group(page, title)
            for action, name, _ in rows:
                row = Adw.ActionRow(title=name, activatable=True, use_markup=False)
                label = Gtk.Label(css_classes=["dim-label"])
                undo = Gtk.Button(icon_name="edit-undo-symbolic", valign=Gtk.Align.CENTER, css_classes=["flat"],
                                  tooltip_text="Back to the default")
                undo.connect("clicked", lambda _b, a=action: self.set_shortcut(a, shortcuts.defaults()[a]))
                row.add_suffix(label)
                row.add_suffix(undo)
                row.connect("activated", lambda _r, a=action, n=name: self._capture(a, n))
                g.add(row)
                self.shortcut_rows[action] = (row, label, undo)
        self._loaders.append(self._show_shortcuts)
        g = self.group(page, "In the Preview", "These can't be changed.")
        for name, keys in (("Move the Selected Element", "Arrow keys, further with Shift"),
                           ("Close the Element's Settings", "Escape"), ("Zoom", "Scroll"),
                           ("Pan", "Drag empty space, or drag with the middle button")):
            row = Adw.ActionRow(title=name)
            row.add_suffix(Gtk.Label(label=keys, css_classes=["dim-label"]))
            g.add(row)

    def _show_shortcuts(self):
        base = shortcuts.defaults()
        for action, accels in shortcuts.current().items():
            _row, label, undo = self.shortcut_rows[action]
            label.set_label(accel_text(accels) or "None")
            undo.set_visible(accels != base[action])

    def set_shortcut(self, action, accels):
        try:
            lost = shortcuts.assign(action, accels)
        except OSError as e:
            self.toast(f"Couldn't save that: {e}")
            return
        self.win.apply_shortcuts()
        self.refresh()
        if lost:
            self.toast(f"No longer the shortcut for {', '.join(lost)}.")

    def _capture(self, action, name):
        """Ask for the new shortcut's keys."""
        dlg = Adw.Dialog(title="Set Shortcut", content_width=420)
        status = Adw.StatusPage(icon_name="input-keyboard-symbolic", title=GLib.markup_escape_text(name),
                                description="Press the new shortcut.\nBackspace for none, Escape to cancel.")
        tv = Adw.ToolbarView(content=status)
        tv.add_top_bar(Adw.HeaderBar())
        dlg.set_child(tv)
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)

        def pressed(_c, keyval, _code, state):
            mods = state & Gtk.accelerator_get_default_mod_mask()
            if keyval == Gdk.KEY_Escape and not mods:
                dlg.close()
            elif keyval == Gdk.KEY_BackSpace and not mods:
                self.set_shortcut(action, [])
                dlg.close()
            else:
                accel, why = read_accel(keyval, mods)
                if accel:
                    self.set_shortcut(action, [accel])
                    dlg.close()
                elif why:
                    status.set_description(why)
            return True
        keys.connect("key-pressed", pressed)
        dlg.add_controller(keys)
        dlg.set_focusable(True)
        self.win.apply_shortcuts(off=True)      # so that pressing one in use doesn't run it
        dlg.connect("closed", lambda *_: self.win.apply_shortcuts())
        dlg.press = pressed
        self.capture = dlg
        dlg.present(self)
        dlg.grab_focus()

    # ---- new projects
    def _projects(self, page):
        g = self.group(page, "Case", "What the New Project steps suggest. The open project keeps its own.")
        self.combo(g, "Jewel Case", [(k, n) for k, n, _ in CASES], lambda: self.out.case_type or "clear",
                   lambda v: self.edit_out(lambda o: apply_case(o, v)))
        from .gui import FRONT_MODES
        self.combo(g, "Front", FRONT_MODES, *self._bound("o", "standard_front"))
        self.switch(g, "Track List on Card Back", *self._bound("o", "single_back"), "For a single front card")
        self.switch(g, "Print Tray Card Inside", *self._bound("o", "tray_back"), "Seen through a clear tray")
        self.combo(g, "Disc Type", [(k, n) for k, n, _ in DISC_CHOICES], lambda: disc_choice(self.out),
                   lambda v: self.edit_out(lambda o: apply_disc_choice(o, v)))
        g = self.group(page, "Look")
        names = list_designs()
        self.design_row = self.combo(
            g, "New Projects Look Like", [("", "The Open Project"), (OWN_STYLE, "New Project Style, in Preferences")]
            + [(n, n) for n in names], lambda: AppSettings.load().new_album_design,
            lambda v: (self.save(new_album_design=v), self.refresh()),
            "The first copies the open project, or uses Disc Design's look if none is open")

    # ---- style
    def _style(self, page):
        from .gui import TEXT_EFFECTS, THEMES
        g = self.group(page, "", "The look new projects start with. The open project isn't changed: "
                                 "its look is on the Style page.")
        self.switch(g, "Use This Style for New Projects", lambda: AppSettings.load().new_album_design == OWN_STYLE,
                    lambda v: (self.save(new_album_design=OWN_STYLE if v else "",
                                         default_style=asdict(self.style)), self.refresh()))
        self.copy_style_row = self.button(g, "Copy the Open Project's Style", "edit-copy-symbolic", self.copy_style)
        self._loaders.append(lambda: self.copy_style_row.set_sensitive(self.win.loaded))
        s = lambda field, scale=1: self._bound("s", field, scale)  # noqa: E731
        groups = []

        def group(title, description=""):
            groups.append(self.group(page, title, description))
            return groups[-1]
        g = group("Colours")
        themes = [("", "Custom")] + [(k, k) for k in THEMES]
        self.combo(g, "Theme", themes, lambda: next(
            (k for k, v in THEMES.items() if v == (self.style.background, self.style.text, self.style.accent)), ""),
            lambda v: v and self.edit_style(lambda x: (setattr(x, "background", THEMES[v][0]),
                                                       setattr(x, "text", THEMES[v][1]),
                                                       setattr(x, "accent", THEMES[v][2]))))
        self.color(g, "Background", *s("background"))
        self.color(g, "Text", *s("text"))
        self.color(g, "Accent", *s("accent"))
        g = group("Text")
        self.font_row = self.combo(g, "Font", [(f, f) for f in families()], *s("font"))
        self.combo(g, "Text Effect", TEXT_EFFECTS, *s("text_effect"))
        self.color(g, "Effect Colour", *s("effect_color"))
        self.combo(g, "Box Corners", [("rounded", "Rounded"), ("square", "Square")], *s("box_shape"))
        self.spin(g, "Effect Strength", 0, 100, 5, 0, *s("effect_strength", 100), "Percent")
        self.spin(g, "Darken Art Behind Text", 0, 90, 5, 0, *s("image_dim", 100), "Percent")
        self.switch(g, "Track Lengths", *s("show_durations"))
        g = group("Front Cover and Booklet")
        self.switch(g, "Title on Front Cover", *s("title_on_front"))
        self.switch(g, "Bar Behind Title", *s("title_bar"))
        self.color(g, "Bar Colour", lambda: self.style.title_bar_color or self.style.background,
                   s("title_bar_color")[1])
        self.switch(g, "Artist Biography", *s("show_bio"))
        self.switch(g, "Samples QR Code", *s("samples_qr"))
        self.switch(g, "Bandcamp QR Code", *s("bandcamp_qr"))
        g = group("Disc")
        self.switch(g, "Curved Text", *s("disc_text_curved"))
        self.spin(g, "Distance from Edge", 3.5, 48, 0.5, 1, *s("disc_text_mm"), "Millimetres, curved text")
        self.switch(g, "Bar Behind Text", *s("disc_bar"))
        self.color(g, "Bar Colour", *s("disc_bar_color"))
        self.spin(g, "Straight Bar Width", 1, 40, 0.5, 1, *s("disc_bar_mm"), "Millimetres")
        self.spin(g, "Ring Width", 1, 40, 0.5, 1, *s("disc_arc_mm"), "Millimetres, behind curved text")
        self.spin(g, "Top Ring", 0, 180, 5, 0, *s("disc_arc_top"), "Degrees")
        self.spin(g, "Bottom Ring", 0, 180, 5, 0, *s("disc_arc_bottom"), "Degrees")
        self.spin(g, "End Radius", 0, 20, 0.5, 1, *s("disc_arc_radius"), "Millimetres")
        self.switch(g, "Track List on Label", *s("disc_show_tracks"))
        self.switch(g, "Accent Ring", *s("disc_hub_ring"))
        self.spin(g, "Accent Ring Width", 0.1, 20, 0.1, 1, *s("disc_ring_mm"), "Millimetres")
        g = group("Track Lists")
        for piece, title in TRACK_PIECES:
            box = Adw.ExpanderRow(title=title)
            g.add(box)
            if piece == "tray":
                self.switch(box, "Track Details", *s("tray_track_credits"), "Credits and samples under each track")
                self.switch(box, "Album Credits", *s("tray_credits"))
            elif piece == "booklet_in":
                self.switch(box, "Track Details", *s("show_track_credits"), "Credits and samples under each track")
            for name, field, row, args in (
                    ("Columns", "columns", self.combo, ([(0, "Automatic")] + [(n, str(n)) for n in (1, 2, 3, 4)],)),
                    ("Largest Text Size", "size", self.combo, (TRACK_SIZES,)),
                    ("Line Spacing", "spacing", self.spin, (80, 200, 5, 0)),
                    ("Position", "align", self.combo, ([("top", "Top"), ("middle", "Middle")],)),
                    ("Track Numbers", "numbers", self.switch, ())):
                row(box, name, *args, *self._track_field(piece, field))
        self._loaders.append(lambda: [x.set_sensitive(AppSettings.load().new_album_design == OWN_STYLE)
                                      for x in groups])

    def _track_field(self, piece, field):
        k = 100 if field == "spacing" else 1

        def put(v):
            def change(style):
                tl: TrackLayout = style.track_layout(piece)
                setattr(tl, field, v / 100 if k == 100 else v)
                style.set_track_layout(piece, tl)
            self.edit_style(change)
        return (lambda: getattr(self.style.track_layout(piece), field) * k), put

    def copy_style(self):
        self.style = Style.from_dict(asdict(self.win.proj.style))
        self.save(default_style=asdict(self.style), new_album_design=OWN_STYLE)
        self.refresh()
        self.toast("New projects will look like the open one does now.")

    # ---- printing, cutting, burning
    BOTH = "For new projects, and applied to the open one as you change them."

    def _printer_row(self, g, job):
        printers = getattr(self.win, "_printers", None) or []
        cur = getattr(AppSettings.load(), f"printer_{job}")
        options = [("", "Ask Each Time")] + [(p.name, p.label) for p in printers]
        if cur and cur not in [k for k, _ in options]:
            options.append((cur, f"{cur} (not found)"))
        self.combo(g, "Printer", options, lambda: getattr(AppSettings.load(), f"printer_{job}"),
                   lambda v: (self.save(**{f"printer_{job}": v}), self.win._refresh_printer_rows(),
                              paper_rows()))
        rows = []
        for kind, title in (("MediaType", "Paper Type"), ("InputSlot", "Paper Source")):
            if job in self.win.DUPLEX_PREFS:
                row = self._add(g, Adw.ComboRow(title=title))
                row.connect("notify::selected", lambda r, _p, k=kind: chosen(r, k))
                rows.append((kind, row))
        busy = [False]

        def chosen(row, kind):
            choices = self.win.paper_choices(job, kind)
            if not busy[0] and row.get_selected() < len(choices):
                self.win.set_paper(job, kind, choices[row.get_selected()][0])
                self.win._refresh_paper_rows()

        def paper_rows():
            """What the chosen printer offers."""
            busy[0] = True
            for kind, row in rows:
                choices = self.win.paper_choices(job, kind)
                row.set_visible(bool(choices))
                row.set_model(Gtk.StringList.new([n for _, n in choices]))
                keys, now = [k for k, _ in choices], self.win.paper_options(job).get(kind, "")
                row.set_selected(keys.index(now) if now in keys else 0)
            busy[0] = False
        self._loaders.append(paper_rows)

    def _printing(self, page):
        from .gui import PAPERS
        o = lambda field, scale=1: self._bound("o", field, scale)  # noqa: E731
        for job, title, text, attr in (
                ("front", "Booklet and Front", "Booklets, front cards and slim inserts. ", "auto_duplex"),
                ("tray", "Tray Card", "", "auto_duplex_tray")):
            g = self.group(page, title, text + self.BOTH)
            self._printer_row(g, job)
            if job == "front":
                self.combo(g, "Paper Size", PAPERS, *o("paper"))
            else:
                self.combo(g, "Paper Size", PAPERS, lambda: self.out.tray_paper or self.out.paper,
                           lambda v: self.edit_out(lambda x: setattr(x, "tray_paper", v)))
            self.switch(g, "Print Both Sides Automatically", lambda a=attr: getattr(AppSettings.load(), a),
                        lambda v, a=attr, j=job: (self.save(**{a: v}), self.win._duplex_rows[j].set_active(v)),
                        "On printers that turn the sheet over themselves")
        g = self.group(page, "Sheets")
        self.switch(g, "Registration Marks", *o("cut_marks"), "To cut the sheets out on a Silhouette Cameo")
        self.switch(g, "Crop Marks", *o("crop_marks"), "When there are no registration marks")
        self.spin(g, "Bleed", 0, 6, 0.5, 1, *o("bleed_mm"), "Millimetres of artwork past the cut line")
        g = self.group(page, "Two-Sided by Hand")
        self.switch(g, "Rotate Booklet Inside 180°", *o("inside_rotate_180"), "By hand, if the inside comes out upside down")
        self.switch(g, "Rotate Card Backs 180°", *o("card_back_rotate_180"), "By hand, if card backs come out upside down")

    def _labels(self, page):
        from .gui import LABEL_POSITIONS
        o = lambda field, scale=1: self._bound("o", field, scale)  # noqa: E731
        g = self.group(page, "Avery 8692 Sheets", self.BOTH)
        self._printer_row(g, "labels")
        self.combo(g, "Label Position", LABEL_POSITIONS, *o("label_position"))
        self.spin(g, "Sheets", 1, 20, 1, 0, *o("label_copies"))
        g = self.group(page, "Alignment", "Your printer's own, so every new project gets it.")
        self.spin(g, "Offset X", -10, 10, 0.5, 1, *o("label_offset_x_mm"), "Millimetres, + moves right")
        self.spin(g, "Offset Y", -10, 10, 0.5, 1, *o("label_offset_y_mm"), "Millimetres, + moves down")

    def _discs(self, page):
        o = lambda field, scale=1: self._bound("o", field, scale)  # noqa: E731
        g = self.group(page, "Printing", self.BOTH)
        self._printer_row(g, "discs")
        self.spin(g, "Copies of Each Disc", 1, 50, 1, 0, *o("disc_copies"))
        self.combo(g, "Disc Surface", DISC_MEDIA, *o("disc_media"))
        self.spin(g, "Tone Correction", 0, 100, 5, 0, *o("disc_tone", 100), "Percent")
        g = self.group(page, "Disc Size", "The disc type, under New Projects, sets these too.")
        self.spin(g, "Printable Diameter", *DISC_OUTER_RANGE, 0.5, 1, *o("disc_outer_mm"), "Millimetres")
        self.spin(g, "Hub Diameter", *DISC_INNER_RANGE, 0.5, 1, *o("disc_inner_mm"), "Millimetres")
        g = self.group(page, "Alignment", "Your printer's own, so every new project gets it.")
        self.spin(g, "Offset X", -5, 5, 0.05, 2, *o("disc_offset_x_mm"), "Millimetres, + moves right")
        self.spin(g, "Offset Y", -5, 5, 0.05, 2, *o("disc_offset_y_mm"), "Millimetres, + moves down")

    def _cutting(self, page):
        from .cutter import MATERIALS, TESTED_MATERIALS
        from .gui import CREASE_MODES, CUT_MATS
        o = lambda field, scale=1: self._bound("o", field, scale)  # noqa: E731

        def material(key):
            def change(x):
                x.cut_material = key
                m = MATERIALS.get(key)
                if m:
                    _, x.cut_mat, x.cut_force, x.cut_speed, x.cut_depth, x.cut_passes, fold, fold_force = m
                    if fold:
                        x.crease_mode, x.crease_force = fold, fold_force
            self.edit_out(change)
            if key in MATERIALS and key not in TESTED_MATERIALS:
                self.toast("Untested starting point: cut the test sheet first")
        g = self.group(page, "Blade (Tool 1)", "Silhouette Cameo. " + self.BOTH)
        row = self.combo(g, "Material", [("custom", "Custom")] + [(k, v[0]) for k, v in MATERIALS.items()],
                         lambda: self.out.cut_material, material)
        row.set_use_subtitle(True)
        self.combo(g, "Cutting Mat", CUT_MATS, *o("cut_mat"))
        self.spin(g, "Force", 1, 33, 1, 0, *o("cut_force"))
        self.spin(g, "Speed", 1, 30, 1, 0, *o("cut_speed"))
        self.spin(g, "AutoBlade Depth", 0, 10, 1, 0, *o("cut_depth"), "0 leaves the blade as it is")
        self.spin(g, "Passes", 1, 4, 1, 0, *o("cut_passes"))
        g = self.group(page, "Fold Lines")
        self.combo(g, "Crease With", CREASE_MODES, *o("crease_mode"))
        self.spin(g, "Crease Force", 1, 33, 1, 0, *o("crease_force"))
        self.spin(g, "Crease Speed", 1, 30, 1, 0, *o("crease_speed"))
        g = self.group(page, "Cutter", "Your cutter's own, so every new project gets it.")
        self.spin(g, "Embossing Tool Holder", 1, 2, 1, 0, *o("crease_holder"))
        self.spin(g, "Nudge Right", -20, 20, 0.5, 1, *o("cut_offset_x"), "Millimetres (negative: left)")
        self.spin(g, "Nudge Down", -20, 20, 0.5, 1, *o("cut_offset_y"), "Millimetres (negative: up)")

    def _burning(self, page):
        from .gui import BURN_GAPS, BURN_SPEEDS
        o = lambda field, scale=1: self._bound("o", field, scale)  # noqa: E731
        g = self.group(page, "Audio CDs", self.BOTH)
        self.combo(g, "Write Speed", BURN_SPEEDS, *o("burn_speed"), "Slower can suit cheap or old discs")
        self.combo(g, "Between Tracks", BURN_GAPS, *o("burn_gap"))
        self.switch(g, "CD-TEXT", *o("burn_cd_text"), "Album and track titles for players that show them")

    # ---- online lookup
    def _lookup(self, page):
        g = self.group(page, "About the Artist",
                       "Look Up Online tries the sources switched on here, in this order, and uses the first "
                       "biography found. The artist is matched through their MusicBrainz entry, never by name "
                       "alone, so a namesake's text is never used.")
        for key, label, needs in BIO_SOURCES:
            self.switch(g, label, lambda k=key: getattr(AppSettings.load(), f"use_{k}"),
                        lambda v, k=key: self.save(**{f"use_{k}": v}), needs)
        self._key_group(page, "discogs_token", "Discogs",
                        "Artist profiles, often short. Needs a free personal access token, kept on "
                        "this computer only.",
                        "Token", "Generate a Free Token",
                        "Sign in to Discogs, then Settings → Developers → Generate new token.",
                        "https://www.discogs.com/settings/developers", check_discogs)
        self._key_group(page, "lastfm_api_key", "Last.fm",
                        "Fan-written biographies. New API keys need a Last.fm Pro subscription; "
                        "a key you already have still works.",
                        "API Key", "Get an API Key",
                        "Create an API account and copy the “API key” (not the shared secret).",
                        "https://www.last.fm/api/account/create", check_lastfm)

    def _key_group(self, page, attr, title, description, field, link_title, link_sub, link_url, checker):
        """One service's key: the field, a Check button, a link."""
        g = self.group(page, title, description)
        value = getattr(AppSettings.load(), attr)
        row = Adw.PasswordEntryRow(title=field, text=value)
        check = Gtk.Button(label="Check", valign=Gtk.Align.CENTER, sensitive=bool(value), css_classes=["flat"],
                           tooltip_text=f"Ask {title} whether it accepts this {field.lower()}")
        row.add_suffix(check)
        g.add(row)
        status = Adw.ActionRow(title="Not checked yet", subtitle="Press Check to test it", visible=bool(value))
        g.add(status)

        def changed(r):
            text = r.get_text().strip()
            self.save(**{attr: text})
            check.set_sensitive(bool(text))
            status.set_visible(bool(text))
            status.set_title("Not checked yet")
            status.set_subtitle("Press Check to test it")
        row.connect("changed", changed)

        def do_check(_b):
            text = row.get_text().strip()
            check.set_sensitive(False)
            status.set_title("Checking…")
            status.set_subtitle("")

            def work():
                try:
                    GLib.idle_add(done, checker(text), None)
                except Exception as e:
                    GLib.idle_add(done, None, e)

            def done(ok_text, err):
                check.set_sensitive(True)
                status.set_title("Works" if err is None else "Not accepted")
                status.set_subtitle(GLib.markup_escape_text(ok_text if err is None else str(err)))
                return False
            threading.Thread(target=work, daemon=True).start()
        check.connect("clicked", do_check)
        link = Adw.ActionRow(title=link_title, subtitle=link_sub, activatable=True)
        link.add_suffix(Gtk.Image(icon_name="adw-external-link-symbolic"))
        link.connect("activated", lambda *_: Gtk.UriLauncher.new(link_url).launch(self, None, None))
        g.add(link)


def accel_text(accels: list[str]) -> str:
    """The first accelerator, as people read it: Ctrl+Shift+S."""
    for a in accels:
        ok, key, mods = Gtk.accelerator_parse(a)
        if ok:
            return Gtk.accelerator_get_label(key, mods)
    return ""


def read_accel(keyval, mods) -> tuple[str, str]:
    """(accelerator, "") for a key press, or ("", why it can't be one; empty while only
    modifiers are down)."""
    if keyval == Gdk.KEY_ISO_Left_Tab:
        keyval = Gdk.KEY_Tab
    lower = Gdk.keyval_to_lower(keyval)
    M = Gdk.ModifierType
    if lower == keyval and mods & M.SHIFT_MASK and 0x20 < keyval < 0x7f and not chr(keyval).isalnum():
        mods &= ~M.SHIFT_MASK       # Shift only made the symbol
    if not Gtk.accelerator_valid(lower, mods):
        return "", ""
    function = Gdk.KEY_F1 <= lower <= Gdk.KEY_F35
    if not function and not mods & (M.CONTROL_MASK | M.ALT_MASK | M.SUPER_MASK):
        return "", "Use Ctrl, Alt or Super with it, or a function key, so that typing still works."
    return Gtk.accelerator_name(lower, mods), ""


def check_discogs(token: str) -> str:
    from . import lookup
    me = lookup.discogs_call(lookup.Client(), token, "oauth/identity", cache=False)
    if not me.get("username"):
        raise lookup.OnlineError("Discogs didn't accept the token")
    return f"Signed in to Discogs as {me['username']}"


def check_lastfm(key: str) -> str:
    from . import lookup
    lookup.lastfm_call(lookup.Client(), key, cache=False, method="artist.getinfo", artist="Cher")
    return "Last.fm accepts the key"
