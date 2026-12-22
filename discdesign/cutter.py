"""Silhouette Cameo print & cut.

The exported PDF carries Silhouette "type 1" registration marks (a filled
square at the top-left, L-shaped marks at the top-right and bottom-left).
After the sheet is printed it goes on a 12x12 in cutting mat with the square
at the top-left; the Cameo's optical sensor finds the marks, then this module
creases the fold lines and cuts every piece out along its trim line.

Talks GPGL (Graphtec's plotter language) to the cutter over Bluetooth LE.
Command details follow the open-source inkscape-silhouette and Robocut
drivers, checked on a Cameo 5:

  * every command ends with ETX (0x03); escape queries (ESC EOT/ENQ/NAK) don't
  * 20 machine units per millimetre, origin top-left, coordinates sent Y first
  * after a successful registration search the origin is the top-left mark
"""
from __future__ import annotations

import asyncio
import io
import threading
import time
from dataclasses import dataclass, field

from reportlab.lib.colors import black
from reportlab.lib.units import mm

# ------------------------------------------------------------------ registration marks
# Silhouette type-1 marks: inset 10 mm, 0.5 mm thick, 5 mm square. The usual L arms are
# 20 mm long; we use 10 mm (sent with TB51) so two tray cards fit centred.
REG_INSET = 10.0
REG_SQUARE = 5.0
REG_ARM = 10.0
REG_STROKE = 0.5
# Where the registration search starts, this far (mm) before the expected mark:
# across from the paper's left edge (the Cameo 5 sweeps side to side and missed
# the square from 5 mm), down from 5 mm above it. Both tested on a Cameo 5.
REG_SEARCH_X = 10.0
REG_SEARCH_Y = 5.0
# Cutting mats: (TG mat code, registration search shift (x, y) mm, cut correction (x, y) mm).
# Mat codes, both tested on a Cameo 5: 1 = 12x12 adhesive, 12 = 12x12 electrostatic (ES).
# With the right code the Cameo allows for where each mat holds the paper, so no
# corrections are needed (sent as code 1, the ES mat put the marks ~20 mm right and
# the cuts 30 mm off).
# Blade presets, all on the ES mat (the adhesive mat tears photo paper):
#   key -> (label, mat, force, speed, AutoBlade depth, passes, fold mode or None to leave as is, fold force)
# Only those in TESTED_MATERIALS are proven on a Cameo 5; the rest are starting points
# (Silhouette Studio's legacy card stock row is force 20 / speed 4 / depth 3; thinner paper
# gets less force, and a lighter score so the fold line doesn't cut through).
MATERIALS = {
    "plain-paper-es": ("Plain paper (20–24 lb)", "es", 12, 5, 3, 1, "score", 8),
    "photo-light-es": ("Light photo paper (30 lb, booklets)", "es", 18, 5, 5, 1, "score", 10),
    # 0.22 mm glossy, new AutoBlade: clean at speed 5 with the corner lead-in; folds scored depth 1 force 15
    "glossy-photo-es": ("Glossy photo paper (heavy)", "es", 25, 5, 8, 1, "score", 15),
    "satin-photo-es": ("Satin / lustre photo paper", "es", 25, 5, 8, 1, "score", 15),
    "matte-photo-es": ("Matte photo paper (heavy)", "es", 25, 5, 8, 1, "score", 15),
    "cardstock-es": ("Cardstock (65–110 lb)", "es", 22, 4, 5, 1, "score", 15),
}
TESTED_MATERIALS = {"glossy-photo-es"}

MATS = {
    "sticky": (1, (0.0, 0.0), (0.0, 0.0)),
    "es": (12, (0.0, 0.0), (0.0, 0.0)),
}
SU = 20                 # machine units per mm
CUT_LEAD = 5.0          # closed cuts overshoot their start corner by this much (mm)

MAT_12X12_SU = 6096     # 12 in in machine units (508/in)
ETX = b"\x03"


def draw_regmarks(c, W: float, H: float):
    """Draw the marks on a reportlab canvas page of W x H mm (y up)."""
    c.saveState()
    c.setFillColor(black)
    c.setStrokeColor(black)
    c.setLineWidth(REG_STROKE * mm)
    c.setLineCap(0)
    top = H - REG_INSET
    c.rect(REG_INSET * mm, (top - REG_SQUARE) * mm, REG_SQUARE * mm, REG_SQUARE * mm, stroke=0, fill=1)
    # top-right L: arms to the left and down; bottom-left L: arms to the right and up
    for (cx, cy, dx, dy) in ((W - REG_INSET, top, -1, -1), (REG_INSET, REG_INSET, 1, 1)):
        p = c.beginPath()
        p.moveTo((cx + dx * REG_ARM) * mm, cy * mm)
        p.lineTo(cx * mm, cy * mm)
        p.lineTo(cx * mm, (cy + dy * REG_ARM) * mm)
        c.drawPath(p, stroke=1, fill=0)
    c.restoreState()


def mark_zones(W: float, H: float) -> list[tuple[float, float, float, float]]:
    """Areas (x0, y0, x1, y1 in mm, y down from the top) the marks occupy,
    with a little clearance, which artwork must stay out of."""
    i, a, pad = REG_INSET, REG_ARM, 2.0
    return [(i - pad, i - pad, i + REG_SQUARE + pad, i + REG_SQUARE + pad),
            (W - i - a - pad, i - pad, W - i + pad, i + a + pad),
            (i - pad, H - i - a - pad, i + a + pad, H - i + pad)]


# ------------------------------------------------------------------ cut sheets
@dataclass
class CutSheet:
    page: int                     # 1-based page number in the exported PDF
    title: str
    w: float                      # page size, mm
    h: float
    cuts: list[list[tuple[float, float]]] = field(default_factory=list)     # mm, y down
    creases: list[list[tuple[float, float]]] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    crease_forces: list[int] = field(default_factory=list)  # per fold line (test sheet); else the setting

    @property
    def summary(self) -> str:
        n, f = len(self.cuts), len(self.creases)
        parts = [f"{n} piece{'s' if n != 1 else ''}"]
        if f:
            parts.append(f"{f} fold line{'s' if f != 1 else ''}")
        return ", ".join(parts)


def _short(title: str) -> str:
    t = title.split(":")[0].split(" (")[0].split(" - ")[0]
    return t.replace("Standard case booklet", "Booklet outside")


def cut_sheets(projects, pieces: list[str] | None = None) -> list[CutSheet]:
    """The pages of the exported PDF that have something to cut, in order.
    Uses the same layout as render_pdf, so page numbers and positions match."""
    from .render import render_pdf
    log: list[dict] = []
    # always the print & cut layout: the sheets being cut were exported with marks
    render_pdf(projects, io.BytesIO(), pieces=pieces, log=log, cut_marks=True)
    sheets: dict[int, CutSheet] = {}
    for e in log:
        W, H = e["size"][0] / mm, e["size"][1] / mm
        pc = e["piece"]
        x0 = e["x"] / mm
        y0 = H - e["y"] / mm - pc.h          # top of the trim box, from the page top
        sh = sheets.get(e["page"])
        if sh is None:
            sh = sheets[e["page"]] = CutSheet(e["page"], "", W, H)
        titles = [t for t in sh.title.split(" + ") if t]
        if _short(pc.title) not in titles:
            titles.append(_short(pc.title))
        sh.title = " + ".join(titles)
        x1, y1 = x0 + pc.w, y0 + pc.h
        sh.cuts.append([(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)])
        for f in pc.folds:
            sh.creases.append([(x0 + f, y0), (x0 + f, y1)])
        bleed = projects[0].output.bleed_mm if isinstance(projects, (list, tuple)) else projects.output.bleed_mm
        box = (x0 - bleed, y0 - bleed, x1 + bleed, y1 + bleed)
        for z in mark_zones(W, H):
            if box[0] < z[2] and z[0] < box[2] and box[1] < z[3] and z[1] < box[3]:
                sh.problems.append(f"{_short(pc.title)} overlaps a registration mark")
                break
    out = sorted(sheets.values(), key=lambda s: s.page)
    for sh in out:
        w, h = sh.w - 2 * REG_INSET, sh.h - 2 * REG_INSET
        for path in sh.cuts + sh.creases:
            if any(not (0 <= x - REG_INSET <= w and 0 <= y - REG_INSET <= h) for x, y in path):
                sh.problems.append("a cut line is outside the registration marks")
                break
        sh.cuts.sort(key=lambda p: (round(p[0][1]), p[0][0]))  # top to bottom
    return out


# ------------------------------------------------------------------ GPGL job
@dataclass
class Cmd:
    text: str                     # command without ETX, or escape bytes as latin-1
    esc: bool = False             # escape sequence: no ETX
    reply: bool = False           # read a reply after sending
    timeout: float = 5.0
    note: str = ""                # progress message
    unload: bool = False          # from here on an unloaded mat is expected

    def encode(self) -> bytes:
        return self.text.encode("latin-1") + (b"" if self.esc else ETX)


@dataclass
class CutSettings:
    force: int = 20
    speed: int = 4
    depth: int = 3
    passes: int = 1
    crease_mode: str = "emboss"   # emboss | score | perforate | off
    crease_holder: int = 2
    crease_force: int = 20
    crease_speed: int = 3
    mat: str = "sticky"
    offset_x: float = 0.0     # nudge every cut right (+) / left (-), mm
    offset_y: float = 0.0     # nudge every cut down (+) / up (-), mm
    search_x: float = 0.0     # extra shift of the registration search start, mm
    search_y: float = 0.0

    @classmethod
    def from_output(cls, o) -> "CutSettings":
        return cls(o.cut_force, o.cut_speed, o.cut_depth, o.cut_passes, o.crease_mode,
                   o.crease_holder, o.crease_force, o.crease_speed,
                   getattr(o, "cut_mat", "sticky"), getattr(o, "cut_offset_x", 0.0),
                   getattr(o, "cut_offset_y", 0.0))


def _clamp(v, lo, hi):
    return max(lo, min(hi, int(round(v))))


def _tool(holder: int, force: int, speed: int, blade: bool) -> list[Cmd]:
    """Tool set-up for Cameo 4/5, as inkscape-silhouette sends it."""
    h, f, s = holder, _clamp(force, 1, 33), _clamp(speed, 1, 30)
    corners = [Cmd(f"FF1,0,{h}"), Cmd(f"FF1,1,{h}")] if blade else [Cmd(f"FF0,0,{h}"), Cmd(f"FF0,0,{h}")]
    return [Cmd(f"J{h}"), Cmd(f"FX{f},{h}"), Cmd("TJ0"), Cmd(f"!{s},{h}"), Cmd(f"FC0,1,{h}"),
            Cmd(f"FE0,{h}"), *corners, Cmd(f"FX{f},{h}"), Cmd("TJ3"),
            Cmd(f"FC{18 if blade else 0},1,{h}")]


def _su(v: float) -> int:
    return int(round(v * SU))


def _path_cmds(path, ox: float, oy: float, overcut: float = 0.0, retrace_top: bool = False) -> list[Cmd]:
    pts = [(x - ox, y - oy) for x, y in path]
    if overcut and len(pts) > 2 and pts[0] == pts[-1]:
        # Closed cuts start and end at the top-left corner, overshooting it by
        # `overcut` mm on both sides: in along the top edge from outside the piece,
        # out along the left edge past it. Mat slip during the cut then shows as a
        # small cross in the waste outside the corner instead of an uncut notch or a
        # step in an edge (both seen on a Cameo 5 with the ES mat).
        ring = pts[:-1]
        n = len(ring)
        k = min(range(n), key=lambda i: ring[i][0] + ring[i][1])
        ring = ring[k:] + ring[:k]
        v0, v1, vl = ring[0], ring[1], ring[-1]

        def unit(a, b):
            d = ((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2) ** 0.5 or 1
            return (b[0] - a[0]) / d, (b[1] - a[1]) / d
        ux, uy = unit(v0, v1)      # direction of the first edge
        wx, wy = unit(vl, v0)      # direction of the last edge, arriving at v0
        pts = ([(v0[0] - ux * overcut, v0[1] - uy * overcut)] + ring + [v0]
               + [(v0[0] + wx * overcut, v0[1] + wy * overcut)])
        if retrace_top:
            # a second stroke along the first (top) edge, lead-in to lead-out: on
            # glossy paper the top edge kept coming out not quite cut through
            extra = [pts[0], (v1[0] + ux * overcut, v1[1] + uy * overcut)]
            return _path_cmds(pts, 0, 0) + _path_cmds(extra, 0, 0)
    out = [Cmd(f"M{_su(pts[0][1])},{_su(pts[0][0])}")]
    out += [Cmd(f"D{_su(y)},{_su(x)}") for x, y in pts[1:]]
    return out


def _dashes(path, on=1.5, off=1.0):
    """Split a polyline into short dashes (perforation)."""
    out = []
    for (ax, ay), (bx, by) in zip(path, path[1:]):
        L = ((bx - ax) ** 2 + (by - ay) ** 2) ** 0.5
        t = 0.0
        while t < L:
            t1 = min(t + on, L)
            out.append([(ax + (bx - ax) * t / L, ay + (by - ay) * t / L),
                        (ax + (bx - ax) * t1 / L, ay + (by - ay) * t1 / L)])
            t = t1 + off
    return out


def _start(mat: str = "sticky") -> list[Cmd]:
    return [Cmd("\x1b\x04", esc=True, note="Initializing"),
            Cmd("FG", reply=True, timeout=10, note="Reading the cutter's version"),
            Cmd("TB71", reply=True), Cmd("FA", reply=True),
            # 12x12 in mat, portrait
            Cmd(f"TG{MATS.get(mat, MATS['sticky'])[0]}"), Cmd("FN0"), Cmd("TB50,0"), Cmd("\\0,0"), Cmd(f"Z{MAT_12X12_SU},{MAT_12X12_SU}"),
            Cmd("H", note="Homing"),     # return the head to its home position first
            Cmd("\x1b\x15", esc=True, reply=True, timeout=2, note="Checking the tools")]


def _end(below_mm: float, unload: bool = True) -> list[Cmd]:
    cmds = [Cmd(f"M{_su(below_mm)},0"), Cmd("SO0")]
    if unload:
        # eject the mat: with zeros a Cameo 5 unloads the mat as its arrow button does (tested)
        cmds += [Cmd("AH0,0,0", note="Unloading the mat", unload=True)]
    return cmds


def _register(sheet: CutSheet, st: CutSettings) -> list[Cmd]:
    """Find the sheet's registration marks: from here on the origin is the top-left mark."""
    w, h = sheet.w - 2 * REG_INSET, sheet.h - 2 * REG_INSET
    _, (sx, sy), _ = MATS.get(st.mat, MATS["sticky"])
    sx, sy = sx + st.search_x, sy + st.search_y
    return [Cmd("TB99"), Cmd("TB52,2"), Cmd(f"TB51,{_su(REG_ARM)}"), Cmd(f"TB53,{_su(REG_STROKE)}"),
            Cmd("TB55,1"),
            Cmd(f"TB123,{_su(h)},{_su(w)},{max(0, _su(REG_INSET - REG_SEARCH_Y + sy))},{max(0, _su(REG_INSET - REG_SEARCH_X + sx))}",
                reply=True, timeout=120, note="Finding the registration marks")]


# Mats the embossing tool may be used on: only Silhouette's embossing mat, which isn't
# supported yet (its mat code is unknown). On heavy glossy photo paper (2026-12-21) the tool
# stalled the ES mat at force 30 and made it lose its grip at 23; on a light grip adhesive mat
# it skipped from 21 and locked up at 25. Cutting mats don't give under the tip.
EMBOSS_MATS: set[str] = set()
NO_EMBOSS = ("The embossing tool needs Silhouette's embossing mat, which Disc Design doesn't support yet: "
             "on cutting mats it drags the mat until it skips or locks up. Crease with a light blade "
             "score instead.")


def emboss_allowed(mat: str) -> bool:
    return mat in EMBOSS_MATS


def check_settings(st: CutSettings):
    """Refuse combinations that are known to go wrong on the cutter."""
    if st.crease_mode == "emboss" and not emboss_allowed(st.mat):
        raise CutterError(NO_EMBOSS)


def build_job(sheet: CutSheet, st: CutSettings) -> list[Cmd]:
    """Commands to register on *sheet*'s marks, crease its folds and cut it out. The embossing
    tool is selected once; only its force changes between fold lines."""
    if sheet.creases:
        check_settings(st)
    _, _, (ex, ey) = MATS.get(st.mat, MATS["sticky"])
    ox, oy = REG_INSET + ex - st.offset_x, REG_INSET + ey - st.offset_y
    cmds = _start(st.mat)
    cmds += _tool(1, st.force, st.speed, blade=True)
    cmds += _register(sheet, st)
    creases = sheet.creases if st.crease_mode != "off" else []
    forces = [_clamp(sheet.crease_forces[i] if i < len(sheet.crease_forces) else st.crease_force,
                     1, CREASE_MAX_FORCE) for i in range(len(creases))]
    several = len(set(forces)) > 1
    if creases and st.crease_mode == "emboss":
        last = forces[0]
        tool = _tool(st.crease_holder, last, st.crease_speed, blade=False)
        tool[0].note = "Creasing fold lines" + (f" at force {last}" if several else "")
        cmds += tool
        for p, f in zip(creases, forces):
            if f != last:
                last = f
                cmds.append(Cmd(f"FX{f},{st.crease_holder}", note=f"Creasing fold lines at force {f}"))
            cmds += _path_cmds(p, ox, oy)
    elif creases and st.crease_mode == "score":
        last = None
        for p, f in zip(creases, forces):
            if f != last:
                last = f
                cmds += _tool(1, f, st.crease_speed, blade=True)
                cmds.append(Cmd("TF1,1", note="Scoring fold lines" + (f" at force {f}" if several else "")))
            cmds += _path_cmds(p, ox, oy)
    elif creases and st.crease_mode == "perforate":
        cmds.append(Cmd("J1", note="Perforating fold lines"))
        for p in creases:
            for d in _dashes(p):
                cmds += _path_cmds(d, ox, oy)
    cmds += _tool(1, st.force, st.speed, blade=True)
    if st.depth:
        cmds.append(Cmd(f"TF{_clamp(st.depth, 1, 10)},1"))
    cmds[-1].note = "Cutting"
    for _ in range(max(1, st.passes)):
        for p in sheet.cuts:
            cmds += _path_cmds(p, ox, oy, overcut=CUT_LEAD)
    cmds += _end(sheet.h - 2 * REG_INSET + 10)
    return cmds


# ------------------------------------------------------------------ test sheet
# Every test is a printed sheet with registration marks: the Cameo finds them on the paper
# before anything touches it, so no cut lands off the paper (a test sent to a fixed place on
# the mat, without marks, cut into the ES mat on 2026-12-21).
# The embossing tool is refused on every cutting mat (check_settings), so the whole force range
# is allowed for what remains
CREASE_MAX_FORCE = 33
TEST_CREASE_FORCES = (10, 15, 20, 25, 30)


def test_sheet(paper: str = "letter", forces=TEST_CREASE_FORCES) -> CutSheet:
    """A test cut (a square with a triangle inside) and a strip with a fold line for each
    force, laid out inside the registration marks."""
    from .render import PAPER
    W, H = PAPER.get(paper, PAPER["letter"])
    forces = [min(int(f), CREASE_MAX_FORCE) for f in forces][:9]
    sh = CutSheet(0, "Test sheet", W, H)
    x, y = 30.0, 40.0
    sh.cuts.append([(x + 5, y + 15), (x + 10, y + 5), (x + 15, y + 15), (x + 5, y + 15)])   # the triangle first
    sh.cuts.append([(x, y), (x + 20, y), (x + 20, y + 20), (x, y + 20), (x, y)])
    sx, sy, tall = 70.0, 40.0, 80.0
    # 18 mm apart, closer when there are many, so the strip ends 25 mm in from the right edge
    gap = min(18.0, (W - 25 - sx - 18) / max(1, len(forces) - 1))
    w = 2 * 9 + gap * (len(forces) - 1)
    sh.cuts.append([(sx, sy), (sx + w, sy), (sx + w, sy + tall), (sx, sy + tall), (sx, sy)])
    for k, f in enumerate(forces):
        cx = sx + 9 + gap * k
        sh.creases.append([(cx, sy + 2), (cx, sy + tall - 2)])
        sh.crease_forces.append(f)
    return sh


def render_test_sheet(out, paper: str = "letter", forces=TEST_CREASE_FORCES, pages: list | None = None):
    """The test sheet as a one-page PDF: marks, light guides where it will cut and crease,
    each fold line's force, and what to do."""
    from reportlab.lib.colors import Color
    from reportlab.pdfgen import canvas
    sh = test_sheet(paper, forces)
    W, H = sh.w, sh.h
    c = canvas.Canvas(out, pagesize=(W * mm, H * mm))
    c.setTitle("Disc Design cut test sheet")
    draw_regmarks(c, W, H)
    Y = lambda v: (H - v) * mm  # noqa: E731  (the sheet's y runs down)
    c.setStrokeColor(Color(.6, .6, .6))
    c.setLineWidth(.2 * mm)
    for path in sh.cuts:
        p = c.beginPath()
        p.moveTo(path[0][0] * mm, Y(path[0][1]))
        for px, py in path[1:]:
            p.lineTo(px * mm, Y(py))
        c.drawPath(p, stroke=1, fill=0)
    c.setDash(1.5 * mm, 1.5 * mm)
    for path in sh.creases:
        c.line(path[0][0] * mm, Y(path[0][1]), path[1][0] * mm, Y(path[1][1]))
    c.setDash()
    c.setFillColor(black)
    c.setFont("Helvetica-Bold", 9)
    for path, f in zip(sh.creases, sh.crease_forces):
        c.drawString((path[0][0] + 1.5) * mm, Y(path[0][1] + 6), str(f))
    sq = sh.cuts[1]
    c.setFont("Helvetica", 7)
    c.drawString(sq[0][0] * mm, Y(sq[2][1] + 5), "Test cut")
    strip = sh.cuts[2]
    c.drawString(strip[0][0] * mm, Y(strip[2][1] + 5), "Fold lines: the number is the force")
    c.setFont("Helvetica-Bold", 11)
    top = strip[2][1] + 22
    c.drawString(30 * mm, Y(top), "Cut test sheet")
    c.setFont("Helvetica", 9)
    lines = [
        "1. Put this sheet on the cutting mat with the black square at the top-left, as for any print & cut sheet.",
        "2. Load the mat and press Cut next to Test Sheet (Cut page). The Cameo finds the marks before it cuts.",
        "3. The triangle should lift out of the square cleanly, with the mat unmarked.",
        "4. Fold the strip along each line. The lowest force that folds cleanly, without cracking the surface,",
        "    is the one to use as Crease Force.",
        "",
        "Tool: ______________________    Force that worked: ________",
    ]
    for k, line in enumerate(lines):
        c.drawString(30 * mm, Y(top + 7 + 5 * k), line)
    c.showPage()
    c.save()
    if pages is not None:
        pages[:] = [{"label": "Cut test sheet", "side": "single", "flip": False}]
    return sh


def build_test_sheet(st: CutSettings, paper: str = "letter", forces=TEST_CREASE_FORCES) -> list[Cmd]:
    """The test sheet's cut job: registration on its marks, then the fold lines, then the cuts."""
    return build_job(test_sheet(paper, forces), st)


def unregistered(cmds: list[Cmd]) -> bool:
    """Whether the job would move a tool on the mat before finding registration marks."""
    for c in cmds:
        if c.text.startswith("TB123"):
            return False
        if c.text[:1] in ("M", "D") and c.text[1:2].isdigit():
            return True
    return any(c.text[:1] in ("M", "D") and c.text[1:2].isdigit() for c in cmds)


def job_text(cmds: list[Cmd]) -> str:
    """Readable listing (for dry runs)."""
    names = {"\x1b\x04": "<ESC EOT>  initialize", "\x1b\x05": "<ESC ENQ>  status",
             "\x1b\x15": "<ESC NAK>  tool query"}
    return "\n".join(names.get(c.text, c.text) + ("    -> reply" if c.reply else "") for c in cmds) + "\n"


# ------------------------------------------------------------------ Bluetooth transport
SERVICE_UUID = "e2088282-4fde-42f9-bb22-6ec3c7ed8f91"
WRITE_UUID = "6d92661d-f429-4d67-929b-28e7a9780912"
READ_UUID = "8dcf199a-30e7-4bd4-beb6-beb57dca866c"
CONTROL_UUID = "61490654-b5b4-458c-a867-9e15bc1471e0"   # unsolicited moving/ready events
CHUNK = 20                                               # default BLE payload


# ESC NAK tool codes (Cameo 4/5). Tools without an ID chip, such as the
# embossing tool, may read as empty.
TOOL_TYPES = {0: "empty", 1: "ratchet blade", 2: "AutoBlade", 3: "deep-cut blade", 4: "kraft blade",
              5: "rotary blade", 7: "pen", 255: "error"}


class CutterError(Exception):
    pass


class Motion:
    """When the moves sent so far should be done, from their length and speed. Slow on
    purpose: speed n is taken as n/2 cm/s (measured on a Cameo 5: speed 3 drew 76 mm in
    about 3.3 s, 2.3 cm/s), plus a second for each tool change and 10 s for homing."""

    def __init__(self):
        self.until = time.monotonic()
        self.speed = 5.0
        self.pos = (0.0, 0.0)

    def synced(self):
        self.until = time.monotonic()

    def add(self, text: str):
        now = max(self.until, time.monotonic())
        if text[:1] == "!" and text[1:2].isdigit():
            self.speed = max(1.0, float(text[1:].split(",")[0]))
        elif text[:1] == "J" or text == "H":
            now += 1.0 if text != "H" else 10.0
            if text == "H":
                self.pos = (0.0, 0.0)
        elif text[:1] in ("M", "D") and text[1:2].isdigit():
            y, x = (int(v) / SU for v in text[1:].split(",")[:2])
            d = ((x - self.pos[0]) ** 2 + (y - self.pos[1]) ** 2) ** 0.5
            self.pos = (x, y)
            now += d / (self.speed * 5.0) if text[0] == "D" else d / 100.0
        else:
            return
        self.until = now

    def wait(self, cancel=None):
        while time.monotonic() < self.until:
            if cancel and cancel.is_set():
                raise CutterError("Cancelled")
            time.sleep(min(0.25, self.until - time.monotonic()))


class _Loop:
    """A private asyncio loop on a thread, so the GUI and CLI can call in synchronously."""

    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()

    def run(self, coro, timeout=None):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def stop(self):
        self.loop.call_soon_threadsafe(self.loop.stop)


def _bleak():
    try:
        import bleak
    except ImportError as e:
        raise CutterError("Bluetooth support needs the 'bleak' Python package") from e
    return bleak


def scan(timeout: float = 8.0) -> list[tuple[str, str]]:
    """(name, address) of Silhouette cutters that are advertising."""
    bleak = _bleak()
    lp = _Loop()
    try:
        found = lp.run(bleak.BleakScanner.discover(timeout=timeout, return_adv=True), timeout + 10)
    except Exception as e:
        raise CutterError(f"Bluetooth scan failed: {e}") from e
    finally:
        lp.stop()
    out = []
    for addr, (dev, adv) in found.items():
        name = adv.local_name or dev.name or ""
        if any(k in name.upper() for k in ("CAMEO", "SILHOUETTE", "PORTRAIT", "CURIO")) or \
                SERVICE_UUID in [u.lower() for u in adv.service_uuids]:
            out.append((name or addr, addr))
    return sorted(out)


class Cameo:
    """A Bluetooth LE connection to a Silhouette cutter."""

    def __init__(self, device: str = "", log=print):
        self.device = device      # name, part of a name, or address; "" = the first found
        self.log = log
        self._lp = None
        self._client = None
        self._buf = bytearray()
        self._got = None

    # -- connection
    def connect(self, timeout: float = 20.0):
        bleak = _bleak()
        self._lp = _Loop()
        self._lp.run(self._connect(bleak, timeout), timeout * 2 + 10)

    async def _connect(self, bleak, timeout):
        want = self.device.strip().lower()

        def match(dev, adv):
            name = (adv.local_name or dev.name or "")
            if want:
                return want == dev.address.lower() or want in name.lower()
            return "CAMEO" in name.upper() or SERVICE_UUID in [u.lower() for u in adv.service_uuids]

        dev = await bleak.BleakScanner.find_device_by_filter(match, timeout=timeout)
        if dev is None:
            raise CutterError(f"Couldn't find {'“' + self.device + '”' if self.device else 'a Cameo'} over "
                              "Bluetooth. Is it switched on, in range and not connected to another app?")
        self.log(f"Connecting to {dev.name or dev.address}")
        self._got = asyncio.Event()
        self._client = bleak.BleakClient(dev, timeout=timeout)
        await self._client.connect()
        if self._client.services.get_service(SERVICE_UUID) is None:
            raise CutterError(f"{dev.name} doesn't look like a Silhouette cutter")
        await self._client.start_notify(CONTROL_UUID, lambda *_: None)
        await self._client.start_notify(READ_UUID, self._on_data)
        for uuid in (CONTROL_UUID, READ_UUID, WRITE_UUID):   # wake-up, as Silhouette's app does
            await self._client.write_gatt_char(uuid, b"\x1b\x04", response=True)
        await asyncio.sleep(1.0)
        self._buf.clear()
        self.name = dev.name or dev.address

    def _on_data(self, _char, data: bytearray):
        self._buf += data
        if self._got:
            self._got.set()

    def close(self):
        if self._lp:
            try:
                if self._client:
                    self._lp.run(self._client.disconnect(), 10)
            except Exception:
                pass
            self._lp.stop()
            self._lp = self._client = None

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, *exc):
        self.close()

    # -- I/O
    def write(self, data: bytes):
        self._lp.run(self._write(data), 60)

    async def _write(self, data: bytes):
        for i in range(0, len(data), CHUNK):
            chunk = data[i:i + CHUNK]
            for attempt in range(4):
                try:
                    await self._client.write_gatt_char(WRITE_UUID, chunk, response=True)
                    break
                except Exception:
                    if attempt == 3 or not self._client.is_connected:
                        raise
                    await asyncio.sleep(0.1 * 2 ** attempt)

    def read(self, timeout: float = 5.0) -> bytes:
        return self._lp.run(self._read(timeout), timeout + 5)

    async def _read(self, timeout):
        end = time.monotonic() + timeout
        while ETX not in self._buf:
            left = end - time.monotonic()
            if left <= 0:
                break
            self._got.clear()
            try:
                await asyncio.wait_for(self._got.wait(), left)
            except asyncio.TimeoutError:
                break
        if ETX in self._buf:
            n = self._buf.index(ETX) + 1
        else:
            n = len(self._buf)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def query(self, text: str, esc=False, timeout=5.0) -> str:
        self._buf.clear()
        self.write(text.encode("latin-1") + (b"" if esc else ETX))
        return self.read(timeout).rstrip(b"\x03").decode("latin-1", "replace").strip()

    def status(self) -> str:
        r = self.query("\x1b\x05", esc=True)
        return {"0": "ready", "1": "moving", "2": "unloaded", "3": "paused"}.get(r, r or "no answer")

    def version(self) -> str:
        return self.query("FG", timeout=10)

    def tools(self) -> str:
        return self.query("\x1b\x15", esc=True, timeout=2)

    def tool_names(self) -> str:
        """e.g. 'Tool 1: AutoBlade, Tool 2: empty'."""
        raw = self.tools()
        try:
            codes = [int(x) for x in raw.split(",")]
        except ValueError:
            return raw or "unknown"
        return ", ".join(f"Tool {i}: {TOOL_TYPES.get(c, f'type {c}')}" for i, c in enumerate(codes, 1))

    def wait_ready(self, timeout=300.0, cancel=None, unloading=False, steady=0.0):
        """Until the cutter says ready (for *steady* seconds running, if given)."""
        end = time.monotonic() + timeout
        since = None
        while time.monotonic() < end:
            if cancel and cancel.is_set():
                raise CutterError("Cancelled")
            s = self.status()
            if s == "ready":
                since = since or time.monotonic()
                if time.monotonic() - since >= steady:
                    return
                time.sleep(0.25)
                continue
            since = None
            if s == "unloaded":
                if unloading:
                    return
                raise CutterError("The mat isn't loaded: load it with the arrow button and try again")
            time.sleep(0.25)
        raise CutterError("The cutter didn't finish in time")

    # -- jobs
    def run(self, cmds: list[Cmd], progress=None, cancel=None):
        """Send a job. progress(fraction, message); cancel: threading.Event."""
        if unregistered(cmds):
            raise CutterError("Not sent: every job must find the registration marks on the paper before it "
                              "cuts, and this one doesn't")
        total = sum(len(c.encode()) for c in cmds) or 1
        sent = 0
        batch = bytearray()
        unloading = False
        # The Cameo can say "ready" with moves still queued, and it unloads the moment AH
        # arrives: sent early, it pushed the mat out mid-job and cut the air (2026-12-21). So
        # before unloading wait out an estimate of the queued moves, then a steady "ready".
        clock = Motion()

        def flush():
            nonlocal sent
            if batch:
                self.write(bytes(batch))
                sent += len(batch)
                batch.clear()
                self.wait_ready(cancel=cancel, unloading=unloading)

        for c in cmds:
            if cancel and cancel.is_set():
                self.write(b"\x1b\x04")  # stop: re-initialize
                raise CutterError("Cancelled")
            if c.note and progress:
                flush()
                progress(sent / total, c.note)
            if c.unload:
                # the moves before it carry the mat forward, and can take it out by themselves:
                # from here on unloaded is fine
                unloading = True
                flush()
                clock.wait(cancel)
                self.wait_ready(cancel=cancel, steady=2.0, unloading=True)
            data = c.encode()
            if c.reply:
                flush()
                if c.text.startswith("TB123"):
                    # search from home: the Cameo says ready before homing is over, and a search
                    # started early looked in the wrong place (2026-12-21)
                    clock.wait(cancel)
                    self.wait_ready(cancel=cancel, steady=1.0)
                self._buf.clear()
                self.write(data)
                sent += len(data)
                r = self.read(c.timeout)
                if c.text.startswith("TB123"):
                    clock.synced()      # the search's answer comes once it is over (queries answer at once)
                self.log(f"{c.text.encode('unicode_escape').decode()} -> {r!r}")
                if c.text.startswith("TB123") and not r:
                    raise CutterError("The cutter didn't finish searching for the registration "
                                      "marks in time. Check the sheet is flat on the mat and "
                                      "unload it before trying again.")
                if c.text.startswith("TB123") and r.strip(b" \x03") != b"0":
                    raise CutterError("The cutter couldn't find the registration marks. Check the "
                                      "sheet is on the mat with the black square at the top-left, "
                                      "and that the marks printed dark and sharp.")
                if c.text == "FG" and not r:
                    raise CutterError("The cutter didn't answer")
                continue
            if c.esc:
                flush()
                self.write(data)
                sent += len(data)
                time.sleep(0.2)
                continue
            clock.add(c.text)
            if len(batch) + len(data) > 1024:
                flush()
                if progress:
                    progress(sent / total, None)
            batch += data
        flush()
        if unloading:
            # give the mat time to feed out, then report whether it did
            end = time.monotonic() + 20
            while time.monotonic() < end and self.status() == "moving":
                time.sleep(0.5)
            self.log(f"status after unload: {self.status()}")
        if progress:
            progress(1.0, "Done")
