"""Measure the disc-tray offsets from a scan of a printed alignment test.

Print the alignment test (render.disc_test_page) on a printable disc, lay it
face down on a flatbed scanner, and scan it. This finds, in the scan:

- the printed outer ring (a thin black circle all the way round),
- the disc's physical edge: the sharp step from the disc's bevel to the
  scanner lid. The disc's 1.2 mm thickness throws a shadow on one side, so
  only the shadow-free part of the edge is used (a quarter of the circle is
  plenty: the fit's scatter is ~10 um),
- which way is up: the dot on the up arm, or on tests printed before it
  existed, the TOP label beside the up arm,

and reports how far the print sat from the disc's centre, in the disc's own
right/down directions (the same as the offsets). Pure Python + Pillow.
"""
from __future__ import annotations

import math
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from PIL import Image


class AlignError(Exception):
    pass


@dataclass
class AlignResult:
    shift_right: float          # mm the print sat right of the disc's centre (- = left)
    shift_down: float           # mm the print sat below it (away from TOP; - = up)
    ring_diameter: float        # printed outer ring, mm (checks the scan's scale)
    disc_diameter: float        # the disc's edge, mm
    edge_points: int
    edge_arc: float             # degrees of the edge that could be used
    orientation: str            # "dot" or "label"

    def offsets(self, x: float, y: float) -> tuple[float, float]:
        """New offsets, given the ones the test was printed with."""
        return round(x - self.shift_right, 2), round(y - self.shift_down, 2)

    def summary(self) -> str:
        lr = "right" if self.shift_right >= 0 else "left"
        ud = "low" if self.shift_down >= 0 else "high"
        return (f"The print sat {abs(self.shift_right):.2f} mm {lr} and {abs(self.shift_down):.2f} mm {ud} "
                f"of the disc's centre (ring {self.ring_diameter:.2f} mm, disc {self.disc_diameter:.2f} mm, "
                f"{self.edge_points} edge points over {self.edge_arc:.0f}°).")


# ------------------------------------------------------------------ geometry helpers

def _fit_circle(pts):
    """Least-squares circle (Kasa) through [(x, y), ...] -> (cx, cy, r)."""
    n = len(pts)
    mx = sum(p[0] for p in pts) / n
    my = sum(p[1] for p in pts) / n
    suu = suv = svv = suuu = svvv = suvv = svuu = 0.0
    for x, y in pts:
        u, v = x - mx, y - my
        uu, vv = u * u, v * v
        suu += uu; svv += vv; suv += u * v
        suuu += uu * u; svvv += vv * v; suvv += u * vv; svuu += v * uu
    det = suu * svv - suv * suv
    if abs(det) < 1e-9:
        raise AlignError("not enough of a circle to fit")
    b1, b2 = (suuu + suvv) / 2, (svvv + svuu) / 2
    uc = (b1 * svv - b2 * suv) / det
    vc = (b2 * suu - b1 * suv) / det
    r = math.sqrt(uc * uc + vc * vc + (suu + svv) / n)
    return mx + uc, my + vc, r


def _robust_circle(pts, floor_px=0.5):
    """Circle fit that drops outliers (rays that hit a tick, text, dust)."""
    for _ in range(6):
        if len(pts) < 12:
            raise AlignError("too few points to fit a circle")
        cx, cy, r = _fit_circle(pts)
        res = [math.hypot(x - cx, y - cy) - r for x, y in pts]
        med = sorted(abs(e) for e in res)[len(res) // 2]
        lim = max(3 * 1.4826 * med, floor_px)
        keep = [p for p, e in zip(pts, res) if abs(e) < lim]
        if len(keep) == len(pts):
            break
        pts = keep
    cx, cy, r = _fit_circle(pts)
    res = [math.hypot(x - cx, y - cy) - r for x, y in pts]
    sd = math.sqrt(sum(e * e for e in res) / len(res))
    return cx, cy, r, pts, sd


class _Gray:
    """Bilinear sampling of a greyscale image."""

    def __init__(self, img: Image.Image):
        self.img = img.convert("L")
        self.w, self.h = self.img.size
        self.px = self.img.load()

    def at(self, x, y):
        if x < 0 or y < 0 or x >= self.w - 1 or y >= self.h - 1:
            return None
        x0, y0 = int(x), int(y)
        fx, fy = x - x0, y - y0
        p = self.px
        return ((p[x0, y0] * (1 - fx) + p[x0 + 1, y0] * fx) * (1 - fy)
                + (p[x0, y0 + 1] * (1 - fx) + p[x0 + 1, y0 + 1] * fx) * fy)

    def ray(self, cx, cy, ang, r0, r1, step):
        c, s = math.cos(ang), math.sin(ang)
        out = []
        r = r0
        while r <= r1:
            v = self.at(cx + r * c, cy + r * s)
            if v is None:
                return None
            out.append(v)
            r += step
        return out


# ------------------------------------------------------------------ measuring

def _rough_centre(img: Image.Image, dpi: float):
    """Middle of the dark parts of a ~4 px/mm copy: the printed ring is the
    outermost printed thing, so this lands within a few mm of its centre
    (the disc's shadow, on one side only, pulls a centroid much further).
    Also returns the lid's brightness."""
    f = max(1, int(round(dpi / 100)))
    small = img.convert("L").reduce(f) if f > 1 else img.convert("L")
    pxmm = dpi / f / 25.4
    w, h = small.size
    m = int(2 * pxmm)                       # skip the bed's frame at the very border
    p = small.load()
    xs, ys = [], []
    for y in range(m, h - m):
        for x in range(m, w - m):
            if p[x, y] < 150:               # shrunk 0.1 mm lines are ~150, not black
                xs.append(x); ys.append(y)
    if len(xs) < 200:
        raise AlignError("no printed alignment test found in the scan")
    xs.sort(); ys.sort()
    k = len(xs) // 200                      # ignore stray specks
    cx = (xs[k] + xs[-1 - k]) / 2 * f
    cy = (ys[k] + ys[-1 - k]) / 2 * f
    hist = small.histogram()
    total = sum(hist)
    acc, lid = 0, 255
    for v in range(255, -1, -1):          # the lid: the brightest 10% of the scan
        acc += hist[v]
        if acc >= total * 0.10:
            lid = v
            break
    return cx, cy, lid


def _find_ring(g: _Gray, cx, cy, pxmm, R, half_window):
    pts = []
    step = 0.02 * pxmm
    r0, r1 = (R - half_window) * pxmm, (R + half_window) * pxmm
    for i in range(720):
        a = math.radians(i * 0.5)
        v = g.ray(cx, cy, a, r0, r1, step)
        if v is None:
            continue
        k = min(range(len(v)), key=v.__getitem__)
        q = 20                              # 0.4 mm: a thin line is light again both sides
        if v[k] > 150 or k < q or k > len(v) - q - 1:
            continue
        if min(v[k - q], v[k + q]) < v[k] + 40:
            continue                        # an edge of something dark, not the printed ring
        lo, hi = k - 6, k + 7
        wsum = rsum = 0.0
        for j in range(lo, hi):
            w = max(0.0, 200 - v[j])
            wsum += w; rsum += w * (r0 + j * step)
        if wsum:
            r = rsum / wsum
            pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return pts


def _find_edge(g: _Gray, cx, cy, pxmm, R_ring, lid):
    """The disc's edge: on each ray, the sharp step from the bevel to the lid."""
    pts, angs = [], []
    step = 0.01 * pxmm
    r0, r1 = (R_ring + 0.2) * pxmm, (R_ring + 3.0) * pxmm
    k = 5                                   # gradient over 0.05 mm
    for i in range(1440):
        a = math.radians(i * 0.25)
        v = g.ray(cx, cy, a, r0, r1, step)
        if v is None or len(v) < 60:
            continue
        best, bi = -1.0, -1
        for j in range(len(v) - k):
            d = v[j + k] - v[j]
            if d > best:
                best, bi = d, j
        if best < 50:
            continue
        jc = bi + k // 2
        if jc - 20 < 0 or jc + 40 > len(v):
            continue
        pre = sum(v[jc - 20:jc - 8]) / 12           # 0.08-0.2 mm inside
        post = sum(v[jc + 8:jc + 40]) / 32          # 0.08-0.4 mm outside
        if post < lid - 25 or post - pre < 50:
            continue                                # shadowed side, or not an edge
        mid = (pre + post) / 2
        r = None
        for j in range(jc + 10, jc - 11, -1):
            if v[j] < mid <= v[j + 1]:
                f = (mid - v[j]) / (v[j + 1] - v[j])
                r = r0 + (j + f) * step
                break
        if r is None:
            continue
        pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
        angs.append(i * 0.25)
    return pts, angs


def _arc_span(angs):
    """Degrees covered by the angles (largest gap removed)."""
    if not angs:
        return 0.0
    s = sorted(angs)
    gaps = [(s[(i + 1) % len(s)] - s[i]) % 360 for i in range(len(s))]
    return 360 - max(gaps)


def _up_angle(g: _Gray, cx, cy, pxmm, R, r_hub):
    """Image angle of the test's up arm, and how it was found."""
    # 1) the dot on the up arm, midway between the hub ring and the outer ring
    rm = (R + r_hub) / 2 * pxmm
    dark = []
    for i in range(3600):
        a = math.radians(i * 0.1)
        v = g.at(cx + rm * math.cos(a), cy + rm * math.sin(a))
        dark.append(v is not None and v < 128)
    if not all(dark):
        start = dark.index(False)
        best_len, best_mid, run = 0, 0.0, 0
        for n in range(1, 3601):
            i = (start + n) % 3600
            if dark[i]:
                run += 1
                if run > best_len:
                    best_len, best_mid = run, (i - (run - 1) / 2) * 0.1
            else:
                run = 0
        if math.radians(best_len * 0.1) * rm / pxmm >= 2.5:   # a dot, not a 0.1 mm line
            up = best_mid % 360
            plus, minus = _label_sides(g, cx, cy, pxmm, R, up)
            return math.radians(up), minus > max(plus * 1.5, 500), "dot"
    # 2) older tests: the arms, and the TOP label beside the up arm
    ra = [(r_hub + d) * pxmm for d in (3.0, 3.5, 4.0)]
    prof = []
    for i in range(3600):
        a = math.radians(i * 0.1)
        vals = [g.at(cx + r * math.cos(a), cy + r * math.sin(a)) for r in ra]
        prof.append(sum(255 if v is None else v for v in vals) / 3)
    arms = []
    for _ in range(4):
        i = min(range(3600), key=prof.__getitem__)
        arms.append(i * 0.1)
        for j in range(-100, 101):
            prof[(i + j) % 3600] = 999
    best = None
    for arm in arms:
        plus, minus = _label_sides(g, cx, cy, pxmm, R, arm)
        for tot, sign in ((plus, +1), (minus, -1)):
            if best is None or tot > best[0]:
                best = (tot, arm, sign)
    if best is None or best[0] < 500:
        raise AlignError("couldn't tell which way is up (no dot or TOP label found)")
    # TOP sits clockwise of the up arm as printed; anticlockwise means a mirrored scan
    return math.radians(best[1]), best[2] < 0, "label"


def _label_sides(g: _Gray, cx, cy, pxmm, R, arm_deg):
    """Ink 2-9 mm either side of an arm where the TOP label is printed
    (R-16 mm from the centre): (clockwise side, anticlockwise side)."""
    out = []
    for sign in (+1, -1):
        tot = 0.0
        r = R - 17.0
        while r < R - 11.0:
            lat = 2.0
            while lat < 9.0:
                a = math.radians(arm_deg) + sign * lat / r
                v = g.at(cx + r * pxmm * math.cos(a), cy + r * pxmm * math.sin(a))
                if v is not None:
                    tot += max(0.0, 180 - v)
                lat += 0.25
            r += 0.25
        out.append(tot)
    return out[0], out[1]


def measure(img: Image.Image, dpi: float | None = None, outer: float = 118.0,
            inner: float = 41.0) -> AlignResult:
    """Measure a scan of the alignment test. outer/inner: the diameters the
    test was printed with (the ring is at outer)."""
    dpi = dpi or (img.info.get("dpi") or (0,))[0]
    if not dpi or dpi < 150:
        raise AlignError("scan at 300 dpi or more (600 is best), and keep the resolution in the file")
    pxmm = dpi / 25.4
    g = _Gray(img)
    cx, cy, lid = _rough_centre(img, dpi)
    R = outer / 2
    # the ring: a wide search from the rough centre, then a narrow one
    try:
        for half in (6.0, 2.0, 1.0):
            pts = _find_ring(g, cx, cy, pxmm, R, half)
            cx, cy, rr, pts, sd = _robust_circle(pts)
    except AlignError:
        pts = []
    if len(pts) < 200:
        raise AlignError("no alignment test ring found: scan a disc printed with the alignment test, "
                         "with the whole disc on the glass")
    ring_d = 2 * rr / pxmm
    if abs(ring_d - outer) > 0.75:
        raise AlignError(f"found a {ring_d:.1f} mm ring, not the {outer:g} mm one: is this the alignment "
                         "test, scanned at the resolution the file says?")
    if len(pts) < 200:
        raise AlignError("no alignment test ring found: scan a disc printed with the alignment test, "
                         "with the whole disc on the glass")
    edge, angs = _find_edge(g, cx, cy, pxmm, rr / pxmm, lid)
    if len(edge) < 40:
        raise AlignError("couldn't find the disc's edge: close the scanner lid, and keep the disc away "
                         "from the edges of the glass")
    ex, ey, er, epts, esd = _robust_circle(edge, floor_px=0.3)
    disc_d = 2 * er / pxmm
    kept = set(epts)
    arc = _arc_span([a for p, a in zip(edge, angs) if p in kept])
    if not 118.5 <= disc_d <= 121.5 or arc < 45:
        raise AlignError(f"the disc's edge is unclear (fit {disc_d:.2f} mm over {arc:.0f}°): move the disc "
                         "away from the edges of the glass and scan again")
    up, mirrored, how = _up_angle(g, cx, cy, pxmm, R, inner / 2)
    ux, uy = math.cos(up), math.sin(up)
    rot = up + (math.pi / 2 if not mirrored else -math.pi / 2)   # page right, in the image
    rx, ry = math.cos(rot), math.sin(rot)
    dx, dy = (cx - ex) / pxmm, (cy - ey) / pxmm                   # print centre - disc centre
    return AlignResult(shift_right=dx * rx + dy * ry, shift_down=-(dx * ux + dy * uy),
                       ring_diameter=ring_d, disc_diameter=disc_d, edge_points=len(epts),
                       edge_arc=arc, orientation=how)


# ------------------------------------------------------------------ scanning (SANE scanimage)

def scanners() -> list[tuple[str, str]]:
    """(device, description) of flatbed scanners SANE can see, network
    (eSCL/airscan) ones first; webcams left out."""
    if not shutil.which("scanimage"):
        return []
    try:
        out = subprocess.run(["scanimage", "-L"], capture_output=True, text=True, timeout=60).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    found = re.findall(r"device `([^']+)' is a (.+)", out)
    found = [(d, desc.strip()) for d, desc in found if not d.startswith("v4l")]
    # the same scanner often shows as both escl: and airscan:; keep airscan
    names = {desc.split(" ip=")[0].replace("eSCL ", "") for d, desc in found if d.startswith("airscan:")}
    found = [(d, desc) for d, desc in found
             if not (d.startswith("escl:") and any(n.split(" platen")[0] in desc for n in names))]
    return sorted(found, key=lambda t: not t[0].startswith(("airscan:", "escl:")))


def _scanimage(device, dpi, path, region=None, timeout=600):
    cmd = ["scanimage", "-d", device, "--resolution", str(dpi), "--mode", "Gray", "--format=png",
           "-o", str(path)]
    if region:
        l, t, w, h = region
        cmd += ["-l", f"{l:.1f}", "-t", f"{t:.1f}", "-x", f"{w:.1f}", "-y", f"{h:.1f}"]
    for attempt in range(6):
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if res.returncode == 0 or "open of device" not in (res.stderr or ""):
            break
        time.sleep(3)          # network scanners stay busy for a moment after the last scan
    if res.returncode or not Path(path).exists():
        raise AlignError(f"scanning failed: {(res.stderr or '').strip() or 'no image'}")
    img = Image.open(path)
    img.load()
    return img


def scan_disc(device: str, progress=None, dpi: int = 600) -> tuple[Image.Image, float]:
    """Preview the whole bed to find the disc, then scan just the disc."""
    say = progress or (lambda msg: None)
    with tempfile.TemporaryDirectory(prefix="discdesign-scan-") as tmp:
        say("Finding the disc on the scanner…")
        pv = _scanimage(device, 75, Path(tmp) / "preview.png", timeout=180).convert("L")
        w, h = pv.size
        p = pv.load()
        m = 15                                        # 5 mm: skip the bed's frame
        xs, ys = [], []
        for y in range(m, h - m):
            for x in range(m, w - m):
                if p[x, y] < 150:
                    xs.append(x); ys.append(y)
        if len(xs) < 100:
            raise AlignError("no printed disc found on the scanner")
        xs.sort(); ys.sort()
        cx = xs[len(xs) // 2] * 25.4 / 75
        cy = ys[len(ys) // 2] * 25.4 / 75
        bw, bh = w * 25.4 / 75, h * 25.4 / 75
        half = 66.0
        l, t = max(0.0, cx - half), max(0.0, cy - half)
        region = (l, t, min(bw, cx + half) - l, min(bh, cy + half) - t)
        say(f"Scanning the disc at {dpi} dpi ({region[2]:.0f} x {region[3]:.0f} mm)…")
        img = _scanimage(device, dpi, Path(tmp) / "disc.png", region)
    return img, float(dpi)
