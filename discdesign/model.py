"""Project data model: everything needed to print one album's inserts and labels.

A project is saved as plain JSON so it can be edited by hand or kept next to
the audio files.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path


@dataclass
class Track:
    number: int = 0
    title: str = ""
    artist: str = ""          # only shown when it differs from the album artist
    duration: float = 0.0     # seconds
    credits: str = ""         # e.g. "Written by A. Person"
    source: str = ""          # audio file the track came from (relative to the album folder)
    start: float = 0.0        # seconds into that file where the track starts (cue sheets)
    samples: list[str] = field(default_factory=list)  # e.g. '"Juicy Fruit" by Mtume (1983)'
    sample_urls: dict[str, str] = field(default_factory=dict)  # sample text -> its WhoSampled page
    whosampled_url: str = ""  # this track's WhoSampled page
    mbid: str = ""            # MusicBrainz recording id (from tags or an online lookup)


@dataclass
class Disc:
    number: int = 1
    title: str = ""           # optional subtitle, e.g. "Live in Berlin"
    tracks: list[Track] = field(default_factory=list)

    @property
    def total_seconds(self) -> float:
        return sum(t.duration for t in self.tracks)


MAX_CROP_ZOOM = 8.0


def clean_crop(crop) -> list[float]:
    """An image's [zoom, centre x, centre y]: zoom from 1 (as much of it as its shape allows),
    the centre of what is kept as a fraction of the image. Empty: not moved or zoomed."""
    try:
        zoom, x, y = (float(v) for v in crop)
    except (TypeError, ValueError):
        return []
    if not all(abs(v) < 1e6 for v in (zoom, x, y)):     # inf and nan too
        return []
    return [max(1.0, min(MAX_CROP_ZOOM, zoom)), max(0.0, min(1.0, x)), max(0.0, min(1.0, y))]


@dataclass
class Images:
    front: str = ""           # front cover / booklet front
    back: str = ""            # tray card / slim-case back background
    inside: str = ""          # booklet inside background
    disc: str = ""            # disc label art (falls back to front)
    tray_inside: str = ""     # inside of the tray card, seen through a clear tray (falls back to inside, front)
    crops: dict[str, list[float]] = field(default_factory=dict)   # the ones moved or zoomed: see clean_crop


@dataclass
class BookletPage:
    """An added booklet page (Project.booklet): a picture, a heading and text, or any of them."""
    image: str = ""
    crop: list[float] = field(default_factory=list)     # as in Images.crops
    heading: str = ""
    text: str = ""


@dataclass
class ElementStyle:
    """One design element's changes from the album style (see render.element)."""
    dx: float = 0.0          # moved right, mm (in the piece's own frame)
    dy: float = 0.0          # moved up, mm
    scale: float = 1.0       # size, x the layout's own size
    font: str = ""           # "" = the album font; else a family (Sans | Serif | Mono ...)
    color: str = ""          # "" = the colour the design gives it
    effect: str = ""         # "" = the album's text effect; else as Style.text_effect
    effect_color: str = ""   # "" = the album's outline colour
    effect_strength: float = -1.0   # < 0 = the album's; else as Style.effect_strength
    effect_mx: float = 0.0   # the effect reaches this much further out at the sides, mm (< 0: closer)
    effect_my: float = 0.0   # and above and below (box, frosted, blur and scrim)
    box_shape: str = ""      # "" = the album's box corners; rounded | square
    hidden: bool = False

    @classmethod
    def from_dict(cls, d) -> "ElementStyle":
        if not isinstance(d, dict):
            return cls()
        names = {f.name: type(f.default) for f in fields(cls)}
        out = {}
        for k, v in d.items():
            if k in names:
                if names[k] is float and isinstance(v, (int, float)) and not isinstance(v, bool):
                    out[k] = float(v)
                elif isinstance(v, names[k]):
                    out[k] = v
        return cls(**out)

    def to_dict(self) -> dict:
        """Only what differs from the defaults (so a design file stays readable)."""
        default = ElementStyle()
        return {f.name: getattr(self, f.name) for f in fields(self)
                if getattr(self, f.name) != getattr(default, f.name)}


@dataclass
class TrackLayout:
    """How one piece lays its track list out (Style.track_layouts)."""
    columns: int = 0         # 1 to 4; 0 = as many as suit the piece
    size: float = 0.0        # largest text size, points; 0 = automatic. Long lists still shrink to fit
    spacing: float = 1.0     # line height of the tracks, x the normal one
    numbers: bool = True     # track numbers
    align: str = "top"       # top | middle: where a list shorter than its space goes

    @classmethod
    def from_dict(cls, d) -> "TrackLayout":
        out = cls()
        if not isinstance(d, dict):
            return out

        def num(key, lo, hi):
            v = d.get(key)
            return min(max(v, lo), hi) if isinstance(v, (int, float)) and not isinstance(v, bool) else None
        if num("columns", 0, 4) is not None:
            out.columns = int(num("columns", 0, 4))
        if num("size", 4, 20) is not None and d["size"] > 0:
            out.size = float(num("size", 4, 20))
        if num("spacing", 0.8, 2) is not None:
            out.spacing = float(num("spacing", 0.8, 2))
        if isinstance(d.get("numbers"), bool):
            out.numbers = d["numbers"]
        if d.get("align") in ("top", "middle"):
            out.align = d["align"]
        return out

    def to_dict(self) -> dict:
        """Only what differs from the defaults."""
        return {f.name: getattr(self, f.name) for f in fields(self) if getattr(self, f.name) != f.default}


@dataclass
class Style:
    font: str = "Sans"                  # Sans | Serif | Mono, or any installed TrueType family
    background: str = "#101418"
    text: str = "#f2f2f2"
    accent: str = "#e0a84a"
    title_on_front: bool = True         # overlay title/artist on the front cover
    title_bar: bool = False             # a bar across the cover art, behind that title and artist
    title_bar_color: str = ""           # "" = the background colour, which the text is readable on
    show_track_credits: bool = True     # credits and samples under each track (not the tray card's)
    tray_track_credits: bool = False    # and on the tray card, which has less room
    tray_credits: bool = False          # the album's credits on the tray card, under the track list
    show_durations: bool = True
    disc_text_curved: bool = True       # arc the title around the disc label
    disc_text_mm: float = 8.3           # curved text: from the disc's printed edge to the middle of the line
    # behind the disc's title and artist: a bar across the disc (straight text), or an arc
    # behind each, on one circle (curved text)
    disc_bar: bool = False
    disc_bar_color: str = "#000000"
    disc_bar_mm: float = 14.5           # the straight bar's height
    disc_arc_mm: float = 8.0            # the arcs' width
    disc_arc_top: float = 120.0         # how far each arc goes round, degrees (both 180: a full ring)
    disc_arc_bottom: float = 120.0
    disc_arc_radius: float = 0.0        # rounds the arcs' ends, mm (0: square; half the width: fully round)
    disc_show_tracks: bool = False      # print a short track list on the disc
    disc_hub_ring: bool = False         # accent-coloured ring around the disc's hub
    disc_ring_mm: float = 0.3           # and its width
    # makes text readable on busy art: none | outline | box | frosted (blurred art in a
    # tinted box) | blur (the art blurred behind it) | scrim (a soft-edged shade)
    text_effect: str = "none"
    effect_color: str = "#000000"       # colour of that outline or box, frosted tint or scrim
    effect_strength: float = 0.5        # 0..1: how strong frosted, blur and scrim are
    box_shape: str = "rounded"          # the box's corners: rounded | square
    # per-element changes, by element id (e.g. "tray/back.tracklist"): ElementStyle dicts
    elements: dict[str, dict] = field(default_factory=dict)
    # the track list's layout by piece (tray | booklet_in | card_back | slim | disc): TrackLayout dicts
    track_layouts: dict[str, dict] = field(default_factory=dict)

    def track_layout(self, piece: str) -> TrackLayout:
        return TrackLayout.from_dict(self.track_layouts.get(piece))

    def set_track_layout(self, piece: str, tl: TrackLayout) -> None:
        d = tl.to_dict()
        if d:
            self.track_layouts[piece] = d
        else:
            self.track_layouts.pop(piece, None)

    def element(self, eid: str) -> ElementStyle:
        return ElementStyle.from_dict(self.elements.get(eid))

    def set_element(self, eid: str, es: ElementStyle) -> None:
        d = es.to_dict()
        if d:
            self.elements[eid] = d
        else:
            self.elements.pop(eid, None)

    @classmethod
    def from_dict(cls, d) -> "Style":
        if not isinstance(d, dict):
            return cls()
        names = {f.name for f in fields(cls)}
        st = cls(**{k: v for k, v in d.items() if k in names and k not in ("elements", "track_layouts")})
        els = d.get("elements")
        if isinstance(els, dict):
            st.elements = {k: ElementStyle.from_dict(v).to_dict() for k, v in els.items()
                           if isinstance(k, str)}
            st.elements = {k: v for k, v in st.elements.items() if v}
        tls = d.get("track_layouts")
        if isinstance(tls, dict):
            st.track_layouts = {k: TrackLayout.from_dict(v).to_dict() for k, v in tls.items()
                                if isinstance(k, str)}
            st.track_layouts = {k: v for k, v in st.track_layouts.items() if v}
        if "tray_credits" not in d and d.get("show_track_credits") is False:
            st.tray_credits = True      # older projects: the tray card gave these instead
        return st
    show_bio: bool = True               # artist biography on the booklet's outside back
    samples_qr: bool = True             # QR code to samples_url on the booklet's outside back
    bandcamp_qr: bool = True            # QR code to bandcamp_url, beside it
    image_dim: float = 0.35             # 0..1 darkening behind text on images


# jewel cases: key, name, what it takes. "" in Output.case_type = never chosen (older projects)
CASES = [
    ("clear", "Regular Jewel Case", "Clear tray: the tray card's inside shows under the disc"),
    ("black", "Black Jewel Case", "Black tray holding the disc, which hides the tray card's inside"),
    ("slim", "Slim Case", "Thin case with one folded insert and no tray card"),
]


@dataclass
class Output:
    paper: str = "letter"               # letter | a4
    standard_front: str = "booklet"     # booklet (4-panel, folded) | single (one card)
    single_back: bool = False           # single card: track list printed on its back
    tray_paper: str = ""                # the tray card's paper size; "" = the same
    share_sheets: bool = True           # a single front card and the tray card share a sheet (and its paper)
    tray_back: bool = False             # tray card: art printed on its inside (seen through a clear tray)
    pieces: list[str] = field(default_factory=lambda: [
        "standard_front", "standard_tray", "disc_labels"])   # slim: its own case, chosen instead
    case_type: str = ""                 # clear | black | slim (CASES); "" = not chosen
    disc_kind: str = ""                 # label (plain CD-R) | printed (printable disc); "" = not chosen
    crop_marks: bool = True
    # Manual duplex (e.g. Canon PIXMA G620, which has no auto-duplexer): if the
    # booklet's second side comes out upside down after reloading, set this.
    inside_rotate_180: bool = False
    # The same for single-card backs. Cards print portrait and turn over
    # left-right (long edge), the booklet prints landscape (short edge), so a
    # printer can need one rotated and not the other.
    card_back_rotate_180: bool = False
    bleed_mm: float = 3.0
    # Avery 8692 printer calibration, millimetres (+x right, +y down)
    label_offset_x_mm: float = 0.0
    label_offset_y_mm: float = 0.0
    label_position: int = 1             # where the first label goes: 1 top, 2 bottom, 0 = fill both
    label_copies: int = 1               # sheets of disc labels to print
    # ---- printing straight onto printable discs (Canon disc tray, e.g. TS702a)
    # printable discs: the default is the CMC Pro WaterShield template (render.DISC_TYPES)
    disc_outer_mm: float = 117.5        # printable diameter
    disc_inner_mm: float = 24.0         # hub left unprinted (non-hub-printable discs: ~41)
    disc_offset_x_mm: float = 0.0       # tray alignment, + moves the print right
    disc_offset_y_mm: float = 0.0       # + moves the print down (toward the disc's bottom)
    disc_copies: int = 1                # times to print each disc
    disc_tone: float = 1.0              # 0..1: correct for how the disc's surface prints
    disc_media: str = "glossy"          # glossy | matte: the disc's surface (render.DISC_RESPONSES)
    # ---- Silhouette Cameo print & cut
    cut_marks: bool = True              # print registration marks (and no crop marks)
    cutter: str = ""                    # Bluetooth name or address of the Cameo
    # defaults are the tested glossy photo paper preset (cutter.MATERIALS)
    cut_force: int = 25                 # 1-33
    cut_speed: int = 5                  # 1-30
    cut_depth: int = 8                  # AutoBlade depth 1-10 (0 = leave as is)
    cut_passes: int = 1
    cut_material: str = "glossy-photo-es"  # blade preset (cutter.MATERIALS) or custom
    cut_mat: str = "es"                 # sticky (adhesive) or es (electrostatic)
    cut_offset_x: float = 0.0           # nudge cuts right (+) / left (-), mm
    cut_offset_y: float = 0.0           # nudge cuts down (+) / up (-), mm
    # fold lines: emboss (embossing/scoring tool), score (light blade pass),
    # perforate (dashed cut) or off
    crease_mode: str = "score"          # the glossy preset's tested light score
    crease_holder: int = 2              # tool holder for the embossing tool
    crease_force: int = 15
    crease_speed: int = 3
    # ---- audio CD burning
    burn_device: str = ""               # e.g. /dev/sr0 (empty: the first writer found)
    burn_speed: int = 0                 # 0 = the drive's choice
    burn_gap: float = 0.0               # seconds between tracks (0 = gapless, as the files are)
    burn_cd_text: bool = True


def apply_case(out: Output, case: str) -> None:
    """Choose the jewel case, and switch the insert pieces to ones that fit it."""
    out.case_type = case
    rest = [k for k in out.pieces if k not in ("standard_front", "standard_tray", "slim")]
    if case == "slim":
        out.pieces = ["slim"] + rest
    else:
        std = [k for k in ("standard_front", "standard_tray") if k in out.pieces]
        out.pieces = (std or ["standard_front", "standard_tray"]) + rest
    if case != "clear":
        out.tray_back = False           # nothing to see it through


BOOKLET_SIZES = (4, 8, 12, 16, 20, 24)     # each folded sheet makes 4 pages


@dataclass
class Project:
    title: str = ""
    artist: str = ""
    year: str = ""
    genre: str = ""
    label: str = ""                     # record label
    catalog: str = ""
    notes: str = ""                     # free text, printed in the booklet
    credits: list[str] = field(default_factory=list)   # album-wide credit lines
    bio: str = ""                       # about the artist, printed on the booklet's back
    sources: list[str] = field(default_factory=list)   # attribution for looked-up text
    mbid: str = ""                      # MusicBrainz release id
    artist_mbid: str = ""               # MusicBrainz artist id (album artist)
    samples_url: str = ""               # the album's samples page (WhoSampled), printed as a QR code
    bandcamp_url: str = ""              # the album's (or artist's) Bandcamp page, also a QR code
    discs: list[Disc] = field(default_factory=lambda: [Disc()])
    images: Images = field(default_factory=Images)
    booklet_pages: int = 4              # pages of the folded booklet, cover included (BOOKLET_SIZES)
    booklet: list[BookletPage] = field(default_factory=list)   # pages 4, 5 ... up to the one before the last
    style: Style = field(default_factory=Style)
    output: Output = field(default_factory=Output)
    source_folder: str = ""

    # ---- convenience -------------------------------------------------
    @property
    def all_tracks(self) -> list[Track]:
        return [t for d in self.discs for t in d.tracks]

    @property
    def multi_disc(self) -> bool:
        return len(self.discs) > 1

    def booklet_page(self, n: int) -> BookletPage:
        """Added page *n* (4 or more) of the booklet, to read or change."""
        while len(self.booklet) < n - 3:
            self.booklet.append(BookletPage())
        return self.booklet[n - 4]

    # ---- persistence -------------------------------------------------
    def to_dict(self) -> dict:
        return asdict(self)

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False),
                              encoding="utf-8")

    @classmethod
    def from_dict(cls, d: dict) -> "Project":
        def build(klass, data):
            if not isinstance(data, dict):
                return klass()
            names = {f.name for f in fields(klass)}
            return klass(**{k: v for k, v in data.items() if k in names})

        p = build(cls, {k: v for k, v in d.items()
                        if k not in ("discs", "images", "booklet", "style", "output")})
        p.images = build(Images, d.get("images"))
        crops = p.images.crops if isinstance(p.images.crops, dict) else {}
        p.images.crops = {k: c for k, c in ((k, clean_crop(v)) for k, v in crops.items()) if c}
        extra = d.get("booklet")
        p.booklet = [build(BookletPage, x) for x in extra] if isinstance(extra, list) else []
        for pg in p.booklet:
            pg.crop = clean_crop(pg.crop)
        if p.booklet_pages not in BOOKLET_SIZES:
            p.booklet_pages = 4
        p.style = Style.from_dict(d.get("style"))
        p.output = build(Output, d.get("output"))
        if p.output.case_type not in [c[0] for c in CASES]:
            p.output.case_type = ""
        if p.output.label_position not in (0, 1, 2):
            p.output.label_position = 1
        if p.output.disc_kind not in ("label", "printed"):
            p.output.disc_kind = ""
        pcs = p.output.pieces
        if "slim" in pcs and ("standard_front" in pcs or "standard_tray" in pcs):
            p.output.pieces = [k for k in pcs if k != "slim"]   # older projects: one case or the other
        discs = []
        for dd in d.get("discs") or []:
            disc = build(Disc, {k: v for k, v in dd.items() if k != "tracks"})
            disc.tracks = [build(Track, t) for t in dd.get("tracks") or []]
            discs.append(disc)
        p.discs = discs or [Disc()]
        return p

    @classmethod
    def load(cls, path: str | Path) -> "Project":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


def fmt_time(seconds: float) -> str:
    s = int(round(seconds))
    if s >= 3600:
        return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"
    return f"{s // 60}:{s % 60:02d}"
