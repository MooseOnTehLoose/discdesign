"""The New Project wizard: import an album folder, pick the jewel case, pick the disc.

Nothing in the open project changes until Create Project is pressed.
"""
from __future__ import annotations

import threading
from pathlib import Path

from gi.repository import Adw, Gio, GLib, Gtk

from .analyze import analyze_folder
from .model import CASES, Project, fmt_time
from .render import DISC_CHOICES, disc_choice

FRONTS = [("booklet", "Folded Booklet", "Four panels, printed on both sides: cover, track list, credits and notes"),
          ("single", "Front Card", "One card with the cover")]


STEPS = [("album", "Album"), ("case", "Case"), ("disc", "Disc")]


class NewProjectWizard(Adw.Dialog):
    def __init__(self, win, folder: Path | None = None):
        super().__init__(title="New Project", content_width=780, content_height=820)
        self.win = win
        self.proj: Project | None = None
        self.warnings: list[str] = []
        self.created = False
        self._gen = 0            # which folder read is the current one
        self._filling = False
        out = win.new_output()
        self.case = out.case_type if out.case_type in [c[0] for c in CASES] else CASES[0][0]
        self.front = out.standard_front
        self.tray_inside = out.tray_back
        disc = disc_choice(out)
        self.disc = disc if disc in [d[0] for d in DISC_CHOICES] else DISC_CHOICES[0][0]

        self.nav = Adw.NavigationView()
        tv = Adw.ToolbarView(content=self.nav)
        tv.add_bottom_bar(self._step_bar())
        self.set_child(tv)
        self.nav.add(self._album_step())
        self.nav.add(self._case_step())
        self.nav.add(self._disc_step())
        self.nav.connect("notify::visible-page", lambda *_: self._sync_steps())
        self._sync_steps()
        self.connect("closed", self._on_closed)
        if folder:
            self.read_folder(folder)

    # ---------------------------------------------------------------- layout
    def _step(self, n, tag, title):
        """A wizard page and its preferences page."""
        tv = Adw.ToolbarView()
        header = Adw.HeaderBar(show_back_button=False)      # the bar at the bottom goes back
        header.set_title_widget(Adw.WindowTitle(title=title, subtitle=f"Step {n} of {len(STEPS)}"))
        tv.add_top_bar(header)
        page = Adw.PreferencesPage()
        tv.set_content(page)
        return Adw.NavigationPage(title=title, tag=tag, child=tv), page

    def _step_bar(self):
        """Back, the steps (click one to go there) and Next, under every page."""
        self.back_btn = Gtk.Button(label="Back", css_classes=["pill"])
        self.back_btn.connect("clicked", lambda *_: self.go_to(self.step - 1))
        self.next_btn = Gtk.Button(label="Next", css_classes=["pill", "suggested-action"])
        self.next_btn.connect("clicked", lambda *_: self.finish() if self.step == len(STEPS) - 1
                              else self.go_to(self.step + 1))
        self.steps = Adw.ToggleGroup(valign=Gtk.Align.CENTER)
        for i, (tag, name) in enumerate(STEPS):
            self.steps.add(Adw.Toggle(name=tag, label=f"{i + 1}. {name}"))
        self.steps.connect("notify::active", lambda g, _p: self.go_to(g.get_active()))
        return Gtk.CenterBox(start_widget=self.back_btn, center_widget=self.steps, end_widget=self.next_btn,
                             margin_start=18, margin_end=18, margin_top=12, margin_bottom=12)

    @property
    def step(self) -> int:
        page = self.nav.get_visible_page()
        return [tag for tag, _ in STEPS].index(page.get_tag()) if page else 0

    def go_to(self, i: int):
        """Show step *i*. The steps after the first need an album."""
        if i == self.step or not 0 <= i < len(STEPS) or (i and self.proj is None):
            return
        if i < self.step:
            self.nav.pop_to_tag(STEPS[i][0])
        elif i == self.step + 1:
            self.nav.push_by_tag(STEPS[i][0])
        else:
            self.nav.replace_with_tags([tag for tag, _ in STEPS[:i + 1]])

    def _sync_steps(self):
        i = self.step
        self.steps.set_active(i)
        for k in range(1, len(STEPS)):
            self.steps.get_toggle(k).set_enabled(self.proj is not None)
        self.back_btn.set_sensitive(i > 0)
        self.next_btn.set_sensitive(self.proj is not None)
        self.next_btn.set_label("Create Project" if i == len(STEPS) - 1 else "Next")

    @staticmethod
    def _radio(group, options, current, chosen):
        """A list to pick one of (key, title, subtitle) from. Returns its check buttons by key."""
        checks, first = {}, None
        for key, title, sub in options:
            check = Gtk.CheckButton(valign=Gtk.Align.CENTER)
            if first is None:
                first = check
            else:
                check.set_group(first)
            check.set_active(key == current)
            check.connect("toggled", lambda c, k=key: chosen(k) if c.get_active() else None)
            row = Adw.ActionRow(title=title, subtitle=sub, activatable_widget=check)
            row.add_prefix(check)
            group.add(row)
            checks[key] = check
        return checks

    # ---------------------------------------------------------------- step 1: the album
    def _album_step(self):
        nav, page = self._step(1, "album", "Import Album")
        g = Adw.PreferencesGroup(description="Track lists, credits and cover art are read from the album's "
                                             "audio files and artwork.")
        page.add(g)
        self.folder_row = Adw.ActionRow(title="Album Folder", subtitle="None chosen", use_markup=False)
        self.spinner = Adw.Spinner(valign=Gtk.Align.CENTER, visible=False)
        self.folder_row.add_suffix(self.spinner)
        self.choose_btn = Gtk.Button(label="Choose…", valign=Gtk.Align.CENTER)
        self.choose_btn.add_css_class("suggested-action")
        self.choose_btn.connect("clicked", lambda *_: self.choose_folder())
        self.folder_row.add_suffix(self.choose_btn)
        self.folder_row.set_activatable_widget(self.choose_btn)
        g.add(self.folder_row)

        g = self.found_group = Adw.PreferencesGroup(title="Album Details", visible=False,
                                                    description="Correct anything that's wrong. The rest can be "
                                                                "edited later.")
        page.add(g)
        self.summary_row = Adw.ActionRow(use_markup=False)
        self.cover = Gtk.Image(pixel_size=64, margin_top=6, margin_bottom=6)
        self.summary_row.add_prefix(self.cover)
        g.add(self.summary_row)
        self.entries = {}
        for key, title in (("title", "Album Title"), ("artist", "Artist"), ("year", "Year")):
            row = Adw.EntryRow(title=title)
            row.connect("changed", lambda r, k=key: None if self._filling or self.proj is None
                        else setattr(self.proj, k, r.get_text()))
            g.add(row)
            self.entries[key] = row

        g = self.online_group = Adw.PreferencesGroup(visible=False)
        page.add(g)
        self.lookup_row = Adw.ActionRow(title="Credits, Samples and Biography", use_markup=False,
                                        subtitle="Optional: from MusicBrainz, Wikipedia and your other sources")
        self.lookup_spinner = Adw.Spinner(valign=Gtk.Align.CENTER, visible=False)
        self.lookup_row.add_suffix(self.lookup_spinner)
        self.lookup_btn = Gtk.Button(label="Look Up Online", valign=Gtk.Align.CENTER)
        self.lookup_btn.connect("clicked", lambda *_: self.lookup())
        self.lookup_row.add_suffix(self.lookup_btn)
        g.add(self.lookup_row)
        self.warn_group = Adw.PreferencesGroup(title="Notes", visible=False)
        page.add(self.warn_group)
        self.warn_rows = []
        return nav

    def choose_folder(self):
        from .gui import _path_of
        dlg = Gtk.FileDialog(title="Choose Album Folder")
        self.win._initial_folder(dlg)

        def done(d, res):
            try:
                path = _path_of(d.select_folder_finish(res))
            except GLib.Error:
                return
            if path:
                self.read_folder(Path(path))
            else:
                self.folder_row.set_subtitle("That location can't be opened as a folder.")
        dlg.select_folder(self.win, None, done)

    def read_folder(self, path: Path):
        """Analyze in a background thread: network shares can be slow."""
        self._gen += 1
        gen = self._gen
        self.proj, self.warnings = None, []
        self.go_to(0)
        self._sync_steps()
        for g in (self.found_group, self.online_group, self.warn_group):
            g.set_visible(False)
        self.folder_row.set_subtitle(f"Reading {path}…")
        self.spinner.set_visible(True)

        def work():
            try:
                proj, warns, err = *analyze_folder(path), None
            except Exception as e:
                proj, warns, err = None, [], e
            GLib.idle_add(done, proj, warns, err)

        def done(proj, warns, err):
            if gen != self._gen:      # another folder was chosen, or the wizard closed
                return False
            self.spinner.set_visible(False)
            if err is not None:
                self.folder_row.set_subtitle(f"Couldn't read {path.name}: {err}")
                return False
            self.folder_row.set_subtitle(str(path))
            self.choose_btn.set_label("Change…")
            self.choose_btn.remove_css_class("suggested-action")
            self.proj, self.warnings = proj, warns
            self._show_album()
            self._sync_steps()
            return False
        threading.Thread(target=work, daemon=True).start()

    def _show_album(self):
        from .gui import _thumbnail
        p = self.proj
        self._fill_entries()
        n, d = len(p.all_tracks), len(p.discs)
        self.summary_row.set_title(f"{n} track{'s' if n != 1 else ''} on {d} disc{'s' if d != 1 else ''}, "
                                   + fmt_time(sum(x.total_seconds for x in p.discs)))
        tex = _thumbnail(p.images.front) if p.images.front else None
        if tex:
            self.cover.set_from_paintable(tex)
        else:
            self.cover.set_from_icon_name("image-x-generic-symbolic")
        self.summary_row.set_subtitle("Cover art found" if tex else "No cover art found: add it on the Artwork page")
        self.found_group.set_visible(True)
        self.online_group.set_visible(True)
        self._set_looking_up(False)
        for row in self.warn_rows:
            self.warn_group.remove(row)
        self.warn_rows = [Adw.ActionRow(title=w, use_markup=False) for w in self.warnings]
        for row in self.warn_rows:
            self.warn_group.add(row)
        self.warn_group.set_visible(bool(self.warn_rows))

    def _fill_entries(self):
        self._filling = True
        for key, row in self.entries.items():
            row.set_text(getattr(self.proj, key) or "")
        self._filling = False

    def _set_looking_up(self, on, text="Optional: from MusicBrainz, Wikipedia and your other sources"):
        self.lookup_spinner.set_visible(on)
        self.lookup_btn.set_sensitive(not on)
        self.lookup_row.set_subtitle("Looking up… you can carry on meanwhile" if on else text)

    def lookup(self):
        proj = self.proj
        if not (proj.title or proj.all_tracks):
            self._set_looking_up(False, "Give the album a title first.")
            return
        self._set_looking_up(True)

        def done(text, added):
            if self.created:          # finished before the lookup did: update the editor
                self.win.lookup_finished(proj, text, added)
            elif self.proj is proj:
                self._set_looking_up(False, text)
                self._fill_entries()
        self.win.run_lookup(proj, done)

    # ---------------------------------------------------------------- step 2: the case
    def _case_step(self):
        nav, page = self._step(2, "case", "Jewel Case")
        g = Adw.PreferencesGroup(title="Case")
        page.add(g)
        self.case_checks = self._radio(g, CASES, self.case, self._case_chosen)
        g = self.front_group = Adw.PreferencesGroup(title="Front Insert")
        page.add(g)
        self.front_checks = self._radio(g, FRONTS, self.front, lambda k: setattr(self, "front", k))
        g = self.inside_group = Adw.PreferencesGroup(title="Tray Card")
        page.add(g)
        self.inside_row = Adw.SwitchRow(title="Print the Inside Too", active=self.tray_inside,
                                        subtitle="Art under the disc, seen through the clear tray (two-sided)")
        self.inside_row.connect("notify::active", lambda r, _p: setattr(self, "tray_inside", r.get_active()))
        g.add(self.inside_row)
        g = self.slim_group = Adw.PreferencesGroup(title="Insert")
        page.add(g)
        row = Adw.ActionRow(title="Slim Insert", subtitle="Selected for you: the one insert that fits a slim case. "
                                                          "Back and front in one piece, folded in half")
        row.add_prefix(Gtk.Image(icon_name="object-select-symbolic"))
        g.add(row)
        self._case_chosen(self.case)
        return nav

    def _case_chosen(self, case):
        self.case = case
        self.front_group.set_visible(case != "slim")
        self.inside_group.set_visible(case == "clear")
        self.slim_group.set_visible(case == "slim")

    # ---------------------------------------------------------------- step 3: the disc
    def _disc_step(self):
        nav, page = self._step(3, "disc", "Disc")
        g = Adw.PreferencesGroup(title="Disc Type",
                                 description="Sets how the disc is printed, its printable area and its colour "
                                             "correction.")
        page.add(g)
        self.disc_checks = self._radio(g, DISC_CHOICES, self.disc, lambda k: setattr(self, "disc", k))
        return nav

    # ---------------------------------------------------------------- done
    def finish(self):
        def create():
            self.created = True
            self.win.start_project(self.proj, self.warnings, case=self.case, front=self.front,
                                   tray_inside=self.tray_inside, disc=self.disc)
            self.close()
        self.win._confirm_discard(create)     # the project this one replaces

    def _on_closed(self, *_):
        self._gen += 1
        if not self.created:
            self.proj = None
        self.win.wizard = None
