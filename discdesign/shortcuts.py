"""Keyboard shortcuts: every action that can have one, its default, and the user's changes."""
from __future__ import annotations

from .settings import AppSettings

PAGES = [("album", "Album"), ("style", "Style"), ("print", "Print"), ("cut", "Cut"), ("burn", "Burn")]

# group -> [(action, title, default accelerators)]
SHORTCUTS = {
    "Project": [
        ("win.new-project", "New Project", ["<Control>n"]),
        ("win.new", "New Blank Project", []),
        ("win.open-project", "Open Project", ["<Control>o"]),
        ("win.save", "Save Project", ["<Control>s"]),
        ("win.save-as", "Save Project As", ["<Control><Shift>s"]),
        ("win.close-album", "Close Project", ["<Control>w"]),
    ],
    "Printing": [
        ("win.print", "Print What's Selected", ["<Control>p"]),
        ("win.print-all", "Print All", ["<Control><Shift>p"]),
        ("win.export", "Export What's Selected as PDF", ["<Control>e"]),
        ("win.print-front", "Print Booklet or Front", []),
        ("win.print-tray", "Print Tray Card", []),
        ("win.print-labels", "Print Disc Labels", []),
        ("win.print-discs", "Print on Discs", []),
        ("win.print-test-sheet", "Print the Cut Test Sheet", []),
        ("win.cut-test-sheet", "Cut the Test Sheet", []),
    ],
    "View": [(f"win.page-{key}", f"{title} Page", [f"<Alt>{i + 1}"]) for i, (key, title) in enumerate(PAGES)] + [
        ("win.piece-previous", "Previous Piece", ["<Control>Page_Up"]),
        ("win.piece-next", "Next Piece", ["<Control>Page_Down"]),
        ("win.zoom-in", "Zoom In", ["<Control>plus", "<Control>equal", "<Control>KP_Add"]),
        ("win.zoom-out", "Zoom Out", ["<Control>minus", "<Control>KP_Subtract"]),
        ("win.zoom-fit", "Show the Whole Piece", ["<Control>0", "<Control>KP_0"]),
    ],
    "Album": [
        ("win.lookup", "Look Up Online", []),
        ("win.find-samples", "Find Samples", []),
        ("win.paste-samples", "Paste Samples", []),
    ],
    "App": [
        ("win.preferences", "Preferences", ["<Control>comma"]),
        ("win.show-help-overlay", "Keyboard Shortcuts", ["<Control>question"]),
        ("app.quit", "Quit", ["<Control>q"]),
    ],
}


def defaults() -> dict[str, list[str]]:
    return {action: accels for rows in SHORTCUTS.values() for action, _, accels in rows}


def current(prefs: AppSettings | None = None) -> dict[str, list[str]]:
    """action -> its accelerators, the user's changes applied."""
    changed = (prefs or AppSettings.load()).shortcuts
    out = {}
    for action, accels in defaults().items():
        own = changed.get(action)
        out[action] = [a for a in own if isinstance(a, str)] if isinstance(own, list) else list(accels)
    return out


def assign(action: str, accels: list[str]) -> list[str]:
    """Give *action* these accelerators, taking them from any action that has them now.
    Returns the titles of the actions that lost one."""
    prefs = AppSettings.load()
    now, base = current(prefs), defaults()
    titles = {a: t for rows in SHORTCUTS.values() for a, t, _ in rows}
    lost = []
    for other, theirs in now.items():
        if other != action and set(theirs) & set(accels):
            now[other] = [a for a in theirs if a not in accels]
            lost.append(titles[other])
    now[action] = list(accels)
    prefs.shortcuts = {a: v for a, v in now.items() if v != base[a]}
    prefs.save()
    return lost
