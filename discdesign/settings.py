"""App-wide settings (not saved in projects): keyboard shortcuts, printers, what new projects
start with, online lookup preferences and keys, the window's size, and saved designs (a Style, element changes included, to reuse on any album).

Kept as JSON in $XDG_CONFIG_HOME/discdesign/settings.json (inside the Flatpak that is
~/.var/app/<app id>/config/discdesign), readable only by the user because it can hold
an API key.
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "discdesign" / "settings.json"
DESIGNS = CONFIG.parent / "designs"     # one <name>.json per saved design

# where "About the Artist" text can come from, tried in this order (fullest text first):
# key, label, what it needs
BIO_SOURCES = [
    ("wikipedia", "Wikipedia", "Free"),
    ("lastfm", "Last.fm", "API key; new keys need a Last.fm Pro subscription"),
    ("discogs", "Discogs", "Free personal access token"),
    ("librefm", "Libre.fm", "Free, no key; short texts"),
]

OWN_STYLE = "@style"        # AppSettings.new_album_design: new projects use default_style

# Output fields that belong to the printer, cutter or drive rather than to an album: every new
# project gets them as they were last set
MACHINE_FIELDS = ("label_offset_x_mm", "label_offset_y_mm", "disc_offset_x_mm", "disc_offset_y_mm",
                  "inside_rotate_180", "card_back_rotate_180", "cutter", "cut_offset_x", "cut_offset_y",
                  "crease_holder", "burn_device")


@dataclass
class AppSettings:
    use_wikipedia: bool = True
    use_lastfm: bool = False
    use_discogs: bool = True        # used once a token is set
    use_librefm: bool = True
    lastfm_api_key: str = ""
    discogs_token: str = ""
    # the main window as it was last closed
    window_width: int = 1320
    window_height: int = 860
    window_maximized: bool = False
    # what new projects look like: a saved design, OWN_STYLE = default_style, "" = like the open one
    new_album_design: str = ""
    default_style: dict = field(default_factory=dict)       # model.Style fields
    default_output: dict = field(default_factory=dict)      # model.Output fields; {} = like the open project
    machine: dict = field(default_factory=dict)             # MACHINE_FIELDS, as last set anywhere
    shortcuts: dict = field(default_factory=dict)           # action -> [accelerators], where changed
    appearance: str = "system"      # system | light | dark
    reopen_last: bool = False       # open the last project when the app starts
    last_project: str = ""
    music_folder: str = ""          # where file dialogs start when no project is open
    nudge_mm: float = 0.5           # arrow keys move an element this far
    nudge_big_mm: float = 5.0       # and with Shift
    # the printer each print job goes to (a CUPS queue; "" = choose in the print dialog)
    printer_front: str = ""         # the booklet, front card or slim insert
    printer_tray: str = ""          # the tray card
    printer_labels: str = ""
    printer_discs: str = ""
    # the paper in it: job -> {"MediaType": ..., "InputSlot": ...}, as the printer names them
    printer_paper: dict = field(default_factory=dict)
    auto_duplex: bool = True        # let a two-sided printer print both sides: the front's
    auto_duplex_tray: bool = True   # and the tray card's

    def bio_sources(self) -> list[str]:
        """The enabled biography sources, in the order they are tried."""
        return [k for k, _, _ in BIO_SOURCES if getattr(self, f"use_{k}")]

    @classmethod
    def load(cls) -> "AppSettings":
        try:
            data = json.loads(CONFIG.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls()
        if not isinstance(data, dict):
            return cls()
        if "printer_inserts" in data:       # older settings: one printer for all the inserts
            for job in ("front", "tray"):
                data.setdefault(f"printer_{job}", data["printer_inserts"])
            data.setdefault("auto_duplex_tray", data.get("auto_duplex", True))
        types = {k: type(v) for k, v in cls().__dict__.items()}
        data = {k: float(v) if types.get(k) is float and type(v) is int else v for k, v in data.items()}
        return cls(**{k: v for k, v in data.items() if k in types and isinstance(v, types[k])})

    @classmethod
    def update(cls, **values) -> "AppSettings":
        """Change some settings, leaving what other windows saved since alone."""
        prefs = cls.load()
        for k, v in values.items():
            setattr(prefs, k, v)
        prefs.save()
        return prefs

    def save(self) -> None:
        CONFIG.parent.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(asdict(self), f, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, CONFIG)



# ---------------------------------------------------------------- saved designs

def _design_file(name: str) -> Path:
    safe = "".join(ch if ch.isalnum() or ch in " -_.()&'" else "_" for ch in name.strip())
    return DESIGNS / f"{safe.strip(' .') or 'design'}.json"


def list_designs() -> list[str]:
    """Names of the saved designs, sorted."""
    names = []
    for f in DESIGNS.glob("*.json") if DESIGNS.is_dir() else []:
        try:
            names.append(str(json.loads(f.read_text(encoding="utf-8")).get("name") or f.stem))
        except (OSError, ValueError, AttributeError):
            continue
    return sorted(set(names), key=str.casefold)


def load_design(name: str) -> dict | None:
    """The saved design's Style as a dict (Style.from_dict reads it), or None."""
    try:
        data = json.loads(_design_file(name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    style = data.get("style") if isinstance(data, dict) else None
    return style if isinstance(style, dict) else None


def save_design(name: str, style: dict) -> bool:
    """Save (or replace) a design. Returns True if it replaced one of the same name."""
    f = _design_file(name)
    existed = f.exists()
    DESIGNS.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps({"name": name.strip(), "style": style}, indent=2, ensure_ascii=False),
                   encoding="utf-8")
    os.replace(tmp, f)
    return existed


def delete_design(name: str) -> None:
    try:
        _design_file(name).unlink()
    except FileNotFoundError:
        pass
