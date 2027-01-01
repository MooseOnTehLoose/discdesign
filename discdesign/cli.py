"""Command-line interface.

  discdesign gui [FOLDER|PROJECT.json]        open the editor
  discdesign analyze FOLDER [-o project.json]  scan a folder and save a project
  discdesign samples PROJECT.json [COPIED_PAGE.txt]   samples from a copied WhoSampled album page
  discdesign lookup PROJECT.json|FOLDER [-o project.json]   credits, samples, bio from MusicBrainz/Wikipedia
  discdesign render PROJECT.json|FOLDER [SECOND_ALBUM] -o out.pdf [--pieces ...]
  discdesign calibrate [-o avery8692-test.pdf] [--x MM --y MM]
  discdesign cut SOURCE... --list | --page N [--dry-run FILE]   Silhouette Cameo print & cut
  discdesign cutter                              find the Cameo over Bluetooth
  discdesign duplex-test [--cards] [-o duplex-test.pdf | --print [PRINTER]]   manual two-sided printing check
  discdesign disc SOURCE... [-o disc.pdf] [--print [PRINTER]] [--test]   print straight onto discs
  discdesign disc-align [PROJECT.json] --scan [DEVICE] | --image FILE [--save]   offsets from a scan
"""
from __future__ import annotations

import argparse
import re
import sys
import time
from pathlib import Path

from .model import BOOKLET_SIZES, Project, fmt_time
from .render import (DISC_INNER_RANGE, DISC_OUTER_RANGE, DISC_TYPES, PIECES, apply_disc_type,
                     calibration_page, disc_test_page, duplex_test, render_disc_pdf, render_pdf)

# CUPS options for a printable disc in the disc tray (Canon driverless/IPP
# Everywhere queues: PageSize 120x120mm, InputSlot Disc, MediaType Disc).
# High quality: on a TS702a, Normal printed discs far too light and flat
# (scanned: shadows 114/255 vs 82 at High, saturation 0.19 vs 0.25).
DISC_LP_OPTIONS = ["PageSize=120x120mm", "InputSlot=Disc", "MediaType=Disc", "cupsPrintQuality=High"]


def _lp(pdf: str, title: str, printer: str, options: list[str]) -> int:
    """Send *pdf* to CUPS at actual size. printer '' = the default printer."""
    import shutil
    import subprocess
    if not shutil.which("lp"):
        print("lp (CUPS) not found; print the PDF from another program", file=sys.stderr)
        return 1
    cmd = ["lp", "-t", title, "-o", "print-scaling=none", "-o", "fit-to-page=false"]
    if printer:
        cmd += ["-d", printer]
    for opt in options:
        cmd += ["-o", opt]
    res = subprocess.run(cmd + [pdf], capture_output=True, text=True)
    if res.returncode:
        print(res.stderr.strip() or "printing failed", file=sys.stderr)
        return 1
    print(res.stdout.strip() or "Sent to the printer.")
    return 0


def _print_sheets(pdf: bytes, pages: list[dict], title: str, printer: str, options: list[str]) -> int:
    """Send a job straight to CUPS. On a printer that can't print both sides, stop before
    the back of each sheet and wait for it to be turned over (the back waits in the queue)."""
    from . import ipp, printing
    try:
        printer = printer or ipp.default_printer()
        if not printer:
            print("no default printer: give one after --print", file=sys.stderr)
            return 1
        pr = next((x for x in ipp.printers() if x.name == printer), None)
        if pr is None:
            print(f"no printer called {printer!r} (see lpstat -p)", file=sys.stderr)
            return 1
        opts = dict(o.split("=", 1) for o in options if "=" in o)
        sent = printing.send(printer, pdf, pages, title, pr.duplex, opts)
    except ipp.IPPError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(f"Sent to {pr.label}: job{'s' if len(sent.ids) > 1 else ''} {', '.join(map(str, sent.ids))}")
    for i, h in enumerate(sent.held):
        print(f"\n{printing.turn_instructions(h.flip)}\nNext: {h.label or 'the back'}.")
        try:
            answer = input("Press Enter to print it, or type c to cancel the rest: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            answer = "c"
        if answer.startswith("c"):
            printing.cancel(sent, i)
            print("Cancelled the rest.")
            return 1
        try:
            printing.release(h)
        except ipp.IPPError as e:
            printing.cancel(sent, i + 1)
            print(f"error: {e}", file=sys.stderr)
            return 1
    if sent.held:
        print("Printing the last side.")
    return 0


def _load(src: str) -> tuple[Project, list[str]]:
    p = Path(src).expanduser()
    if p.is_dir():
        from .analyze import analyze_folder
        return analyze_folder(p)
    return Project.load(p), []


def _summary(proj: Project, warnings: list[str]):
    print(f"{proj.artist or '?'} - {proj.title or '?'}"
          + (f" ({proj.year})" if proj.year else ""))
    for d in proj.discs:
        label = f"Disc {d.number}" + (f" - {d.title}" if d.title else "")
        print(f"  {label}: {len(d.tracks)} tracks, {fmt_time(d.total_seconds)}")
        for t in d.tracks:
            extra = f"  [{t.artist}]" if t.artist else ""
            print(f"    {t.number:>2}. {t.title}{extra}  {fmt_time(t.duration)}")
            if t.credits:
                print(f"        {t.credits}")
            if t.samples:
                print(f"        Samples {'; '.join(t.samples)}")
    for k in ("front", "back", "inside", "disc", "tray_inside"):
        v = getattr(proj.images, k)
        if v:
            print(f"  {k} image: {v}")
    if proj.credits:
        print("  Credits:")
        for c in proj.credits:
            print(f"    {c}")
    for w in warnings:
        print(f"  ! {w}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="discdesign",
                                 description="Design CD jewel-case inserts and Avery 8692 disc labels.")
    sub = ap.add_subparsers(dest="cmd")

    g = sub.add_parser("gui", help="open the graphical editor")
    g.add_argument("source", nargs="?", help="album folder or project .json")

    a = sub.add_parser("analyze", help="scan an album folder and write a project file")
    a.add_argument("folder")
    a.add_argument("-o", "--output", help="project .json to write (default: print summary only)")

    lk = sub.add_parser("lookup", help="add credits, samples and an artist biography from "
                                         "MusicBrainz and Wikipedia")
    lk.add_argument("source", help="project .json (updated in place unless -o) or album folder")
    lk.add_argument("-o", "--output", help="project .json to write")
    lk.add_argument("--no-bio", action="store_true", help="don't look for a biography")
    lk.add_argument("--replace-bio", action="store_true",
                    help="replace a biography the project already has")
    lk.add_argument("--bio-sources", metavar="SRC,SRC",
                    help="biography sources to try, in order, from wikipedia, lastfm, discogs, librefm "
                         "(default: those switched on in the GUI's Preferences; lastfm and discogs "
                         "need the key/token set there)")

    sp = sub.add_parser("samples", help="add samples from text copied off a WhoSampled album page")
    sp.add_argument("project", help="project .json (updated in place)")
    sp.add_argument("file", nargs="?", default="-",
                    help="the copied page, as text or HTML (e.g. wl-paste -t text/html > page.html, which "
                         "keeps the links); default: read it from standard input")

    r = sub.add_parser("render", help="render a project (or folder) to PDF")
    r.add_argument("source", nargs="+",
                   help="project .json or album folder; give two to print two albums together "
                        "(single cards and disc labels share sheets; the first album's print settings are used)")
    r.add_argument("-o", "--output", help="PDF file to write")
    r.add_argument("--print", dest="print_to", nargs="?", const="", metavar="PRINTER",
                   help="send the pages straight to a printer (default printer if none given), "
                        "at actual size; printer options go in --lp-option")
    r.add_argument("--lp-option", action="append", default=[], metavar="NAME=VALUE",
                   help="extra CUPS option for --print, e.g. MediaType=Com.canon.mtglossy (repeatable)")
    r.add_argument("--pieces", nargs="+", choices=list(PIECES),
                   help="which pieces to print (default: those saved in the project)")
    r.add_argument("--paper", choices=["letter", "a4"], help="paper size of every sheet")
    r.add_argument("--tray-paper", choices=["letter", "a4"],
                   help="the tray card's own paper size (it then never shares a sheet with the front card)")
    r.add_argument("--booklet-pages", type=int, choices=BOOKLET_SIZES, help="pages of the folded booklet")
    r.add_argument("--single-front", action="store_true",
                   help="120 mm front card instead of a folded booklet")
    r.add_argument("--single-back", action="store_true",
                   help="with --single-front: print the track list on the card's back (2-sided)")
    r.add_argument("--tray-back", action="store_true",
                   help="print art on the inside of the tray card, seen through a clear tray (2-sided)")
    r.add_argument("--rotate-card-backs", action="store_true",
                   help="turn the card-back page 180° (for manual duplex reloading)")
    r.add_argument("--no-crop-marks", action="store_true")
    r.add_argument("--label-offset", nargs=2, type=float, metavar=("X_MM", "Y_MM"),
                   help="Avery 8692 printer calibration offset")
    r.add_argument("--label-position", choices=["1", "2", "both"],
                   help="which label on the Avery sheet to print first: 1 (top), 2 (bottom, to use up a sheet), "
                        "or both (a single disc is printed twice)")
    r.add_argument("--rotate-inside", action="store_true",
                   help="turn the booklet's inside page 180° (for manual duplex reloading)")
    r.add_argument("--outlines", action="store_true",
                   help="draw dashed label outlines (for test prints on plain paper)")

    r.add_argument("--cut-marks", action="store_true",
                   help="Silhouette print & cut: add registration marks (no crop marks)")

    ct = sub.add_parser("cut", help="cut printed sheets out on a Silhouette Cameo (Bluetooth)")
    ct.add_argument("source", nargs="+", help="the same project(s)/folder(s) the PDF was exported from")
    ct.add_argument("--page", type=int, help="PDF page to cut (see --list)")
    ct.add_argument("--list", action="store_true", help="list the pages that can be cut")
    ct.add_argument("--dry-run", metavar="FILE", help="write the cutter commands to FILE instead of cutting")
    ct.add_argument("--device", help="Cameo Bluetooth name or address (default: saved, or the first found)")
    ct.add_argument("--single-front", action="store_true")
    ct.add_argument("--paper", choices=["letter", "a4"])
    ct.add_argument("--tray-paper", choices=["letter", "a4"])
    ct.add_argument("--pieces", nargs="+", choices=list(PIECES))
    ct.add_argument("--force", type=int, help="blade force 1-33 (default 20, card stock)")
    ct.add_argument("--speed", type=int, help="blade speed 1-30 (default 4)")
    ct.add_argument("--depth", type=int, help="AutoBlade depth 1-10 (default 3)")
    ct.add_argument("--passes", type=int)
    ct.add_argument("--offset", nargs=2, type=float, metavar=("X_MM", "Y_MM"),
                    help="nudge the cuts right/down (negative: left/up) after registration")
    ct.add_argument("--search-shift", nargs=2, type=float, metavar=("X_MM", "Y_MM"),
                    help="move where the registration search starts (negative: toward the corner)")
    ct.add_argument("--material", help="blade preset: plain-paper-es, photo-light-es, glossy-photo-es "
                    "(tested), satin-photo-es, matte-photo-es, cardstock-es")
    ct.add_argument("--mat", choices=["sticky", "es"], help="cutting mat: sticky (adhesive) or es (electrostatic)")
    ct.add_argument("--crease", choices=["emboss", "score", "perforate", "off"],
                    help="fold lines: embossing tool (holder 2), light blade score, perforate, or off")
    ct.add_argument("--crease-holder", type=int, choices=[1, 2])
    ct.add_argument("--crease-force", type=int)
    ct.add_argument("--test-sheet", nargs="*", type=int, metavar="FORCE",
                    help="cut the printed test sheet instead (see --test-sheet-pdf): a test cut and a fold "
                         "line at each force (default 10 15 20 25 30), found by its registration marks")
    ct.add_argument("--test-sheet-pdf", metavar="FILE",
                    help="write the test sheet to print (with --test-sheet's forces) and stop")

    b = sub.add_parser("burn", help="burn an imported album to an audio CD (cdrdao, with CD-TEXT)")
    b.add_argument("source", help="album folder, or a project saved from one")
    b.add_argument("--disc", type=int, default=1, help="which disc of a multi-disc album (default 1)")
    b.add_argument("--device", help="CD writer (default: the first cdrdao finds)")
    b.add_argument("--speed", type=int, default=0, help="write speed, e.g. 16 (default: the drive's choice)")
    b.add_argument("--gap", type=float, default=0.0, metavar="SECONDS",
                   help="silence between tracks (default 0: gapless, as the files are)")
    b.add_argument("--no-cd-text", action="store_true", help="leave out the album and track titles")
    b.add_argument("--simulate", action="store_true", help="run the whole burn with the laser off")
    b.add_argument("--no-eject", action="store_true")
    b.add_argument("--list", action="store_true", help="show the tracks, the drive and the disc, and stop")
    b.add_argument("--toc", metavar="FILE", help="also save the cdrdao TOC to FILE")

    dp = sub.add_parser("disc", help="print straight onto printable discs (Canon disc tray, e.g. TS702a)")
    dp.add_argument("source", nargs="*", help="project .json or album folder (several: every disc in turn); "
                                              "not needed with --test")
    dp.add_argument("-o", "--output", help="PDF file to write (one 120 mm page per disc)")
    dp.add_argument("--print", dest="print_to", nargs="?", const="", metavar="PRINTER",
                    help="send to a printer's disc tray (default printer if none given)")
    dp.add_argument("--lp-option", action="append", default=[], metavar="NAME=VALUE",
                    help="extra CUPS option, e.g. cupsPrintQuality=Normal to print faster (repeatable)")
    dp.add_argument("--disc-type", choices=[t[0] for t in DISC_TYPES],
                    help="set the printable and hub diameters and the surface for a known disc: "
                         + "; ".join(f"{t[0]}: {t[1]}, {t[2]:g}/{t[3]:g} mm, {t[4]}" for t in DISC_TYPES)
                         + " (--outer, --inner and --media then adjust it)")
    dp.add_argument("--outer", type=float, metavar="MM",
                    help=f"printable diameter ({DISC_OUTER_RANGE[0]:g}-{DISC_OUTER_RANGE[1]:g}, default 117.5)")
    dp.add_argument("--inner", type=float, metavar="MM",
                    help=f"unprinted hub diameter ({DISC_INNER_RANGE[0]:g}-{DISC_INNER_RANGE[1]:g}, default 24 "
                         "for hub-printable discs; ~41 for others)")
    dp.add_argument("--offset", nargs=2, type=float, metavar=("X_MM", "Y_MM"),
                    help="tray alignment: move the print right/down (negative: left/up)")
    dp.add_argument("--copies", type=int, help="print each disc this many times")
    dp.add_argument("--tone", type=float, metavar="PCT",
                    help="tone correction for how the disc's surface prints, 0-100 (default 100; 0 = send the "
                         "design unchanged, as vectors)")
    dp.add_argument("--media", choices=["matte", "glossy"],
                    help="the disc's surface: picks the tone correction. glossy (default) lightens, as "
                         "measured on CMC WaterShield; matte darkens, as measured on Verbatim matte")
    dp.add_argument("--test", action="store_true", help="an alignment test page instead of the album art")

    da = sub.add_parser("disc-align", help="measure the disc-tray offsets from a scan of the printed "
                                           "alignment test (discdesign disc --test)")
    da.add_argument("project", nargs="?", help="project .json the test was printed with: its diameters and "
                                               "offsets are used, and --save stores the new offsets in it")
    da.add_argument("--scan", nargs="?", const="", metavar="DEVICE",
                    help="scan the disc now with SANE (default: the first flatbed found)")
    da.add_argument("--image", help="measure this scan instead (300 dpi or more; 600 is best)")
    da.add_argument("--dpi", type=float, help="the image's resolution, if the file doesn't record it")
    da.add_argument("--offset", nargs=2, type=float, metavar=("X_MM", "Y_MM"),
                    help="offsets the test was printed with (default: the project's, or 0 0)")
    da.add_argument("--outer", type=float, metavar="MM", help="printable diameter the test was printed with")
    da.add_argument("--inner", type=float, metavar="MM", help="hub diameter the test was printed with")
    da.add_argument("--save", action="store_true", help="write the corrected offsets into the project")
    da.add_argument("--keep-scan", metavar="FILE", help="also save the scan (PNG)")

    cc = sub.add_parser("cutter", help="find the Cameo over Bluetooth and show its version and status")
    cc.add_argument("--device")
    cc.add_argument("--send", action="append", metavar="CMD",
                    help="send a raw GPGL command (repeatable; ESC as \\x1b), then show the status")

    k = sub.add_parser("calibrate", help="print an Avery 8692 alignment test page")
    k.add_argument("-o", "--output", default="avery8692-calibration.pdf")
    k.add_argument("--x", type=float, default=0.0, help="x offset in mm")
    k.add_argument("--y", type=float, default=0.0, help="y offset in mm")

    dt = sub.add_parser("duplex-test", help="2-page test for manual two-sided printing")
    dt.add_argument("-o", "--output", default="duplex-test.pdf")
    dt.add_argument("--cards", action="store_true",
                    help="test the portrait single-card sheet instead of the landscape booklet")
    dt.add_argument("--paper", choices=["letter", "a4"], default="letter")
    dt.add_argument("--print", dest="print_to", nargs="?", const="", metavar="PRINTER",
                    help="print it (default printer if none given); a one-sided printer stops "
                         "for the sheet to be turned over")

    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and not argv[0].startswith("-") and argv[0] not in sub.choices:
        argv.insert(0, "gui")  # `discdesign FOLDER` opens the GUI on that folder
    args = ap.parse_args(argv)

    if args.cmd in (None, "gui"):
        from .gui import run
        run(getattr(args, "source", None))
        return 0

    if args.cmd == "analyze":
        proj, warns = _load(args.folder)
        _summary(proj, warns)
        if args.output:
            proj.save(args.output)
            print(f"Saved project to {args.output}")
        return 0

    if args.cmd == "lookup":
        from . import lookup
        proj, warns = _load(args.source)
        out = args.output or (args.source if args.source.endswith(".json") else None)
        if not out:
            print("give -o PROJECT.json to save what is found", file=sys.stderr)
            return 2

        def progress(_f, msg):
            if msg:
                print(f"  {msg}", file=sys.stderr)
        try:
            from .settings import AppSettings
            prefs = AppSettings.load()
            sources = ([x.strip() for x in args.bio_sources.split(",") if x.strip()]
                       if args.bio_sources else prefs.bio_sources())
            found = lookup.lookup(proj, bio=not args.no_bio, progress=progress, bio_sources=sources,
                                  keys={"lastfm": prefs.lastfm_api_key, "discogs": prefs.discogs_token})
        except lookup.OnlineError as e:
            print(f"lookup failed: {e}", file=sys.stderr)
            return 1
        added = lookup.apply(proj, found, replace_bio=args.replace_bio)
        for n in found.notes:
            print(n)
        print("Added " + ", ".join(added) + "." if added else "Nothing new found.")
        _summary(proj, warns)
        if proj.bio:
            print("  About the artist:\n    " + proj.bio.replace("\n", "\n    "))
        for src in proj.sources:
            print(f"  Source: {src}")
        proj.save(out)
        print(f"Saved project to {out}")
        return 0

    if args.cmd == "samples":
        from . import lookup
        if not args.project.endswith(".json"):
            print("give a saved project .json (the samples are stored in it)", file=sys.stderr)
            return 2
        proj = Project.load(args.project)
        text = sys.stdin.read() if args.file == "-" else Path(args.file).read_text(encoding="utf-8")
        is_html = bool(re.search(r"<(?:a|div|li|section|html|meta)\b", text[:5000], re.I))
        page = lookup.parse_whosampled(html=text) if is_html else lookup.parse_whosampled(text)
        m = lookup.match_samples(proj, page)
        tracks = proj.all_tracks
        if m.other_artist:
            print(f"  ! this page is for {m.other_artist}, not {proj.artist}")
        for i in sorted(m.found):
            print(f"  {tracks[i].number:>2}. {tracks[i].title}: {'; '.join(x for x, _ in m.found[i])}")
        for t in m.unmatched:
            print(f"  ! not on this album: {t}")
        n = lookup.add_samples(proj, m, page)
        if page.album_url:
            print(f"  samples page (QR code): {proj.samples_url}")
        if n:
            lookup._add_source(proj, "Samples: WhoSampled")
        proj.save(args.project)   # links may be new even when the samples aren't
        print(f"Added {n} sample{'s' if n != 1 else ''} to {args.project}.")
        return 0

    if args.cmd == "render":
        projs = []
        for src in args.source:
            proj, warns = _load(src)
            for w in warns:
                print(f"! {Path(src).name}: {w}", file=sys.stderr)
            projs.append(proj)
        o = projs[0].output  # shared by every album in the batch
        if args.paper:
            o.paper, o.tray_paper = args.paper, ""
        if args.tray_paper:
            o.tray_paper = args.tray_paper
        if args.booklet_pages:
            for p in projs:
                p.booklet_pages = args.booklet_pages
        if args.single_front or args.single_back:
            o.standard_front = "single"
        if args.single_back:
            o.single_back = True
        if args.tray_back:
            o.tray_back = True
        if args.no_crop_marks:
            o.crop_marks = False
        if args.rotate_inside:
            o.inside_rotate_180 = True
        if args.rotate_card_backs:
            o.card_back_rotate_180 = True
        if args.label_offset:
            o.label_offset_x_mm, o.label_offset_y_mm = args.label_offset
        if args.label_position:
            o.label_position = 0 if args.label_position == "both" else int(args.label_position)
        if args.cut_marks:
            o.cut_marks = True
        if not args.output and args.print_to is None:
            print("give -o FILE.pdf, --print, or both", file=sys.stderr)
            return 2
        import io
        keys = args.pieces or o.pieces
        sizes = {o.tray_paper or o.paper if k == "standard_tray" else o.paper
                 for k in keys if k in ("standard_front", "standard_tray", "slim")} or {o.paper}
        if "disc_labels" in keys:
            sizes.add("letter")         # Avery sheets
        if args.print_to is not None and len(sizes) > 1:
            print("these pieces are on different paper sizes: print them one at a time with --pieces",
                  file=sys.stderr)
            return 2
        buf, pages = io.BytesIO(), []
        render_pdf(projs, buf, pieces=args.pieces, outlines=args.outlines, pages=pages)
        if args.output:
            Path(args.output).write_bytes(buf.getvalue())
            print(f"Wrote {args.output}")
        if args.print_to is not None:
            media = "iso_a4_210x297mm" if "a4" in sizes else "na_letter_8.5x11in"
            return _print_sheets(buf.getvalue(), pages, " + ".join(p.title or "CD insert" for p in projs),
                                 args.print_to, [f"media={media}"] + args.lp_option)
        return 0

    if args.cmd == "disc":
        from .model import Output
        if not args.source and not args.test:
            print("give an album folder or project, or --test", file=sys.stderr)
            return 2
        projs = []
        for src in args.source:
            proj, warns = _load(src)
            for w in warns:
                print(f"! {Path(src).name}: {w}", file=sys.stderr)
            projs.append(proj)
        o = projs[0].output if projs else Output()    # shared by every album in the batch
        if args.disc_type:
            apply_disc_type(o, args.disc_type)
        if args.outer is not None:
            o.disc_outer_mm = args.outer
        if args.inner is not None:
            o.disc_inner_mm = args.inner
        if args.offset:
            o.disc_offset_x_mm, o.disc_offset_y_mm = args.offset
        if args.copies:
            o.disc_copies = args.copies
        if args.media:
            o.disc_media = args.media
        if args.tone is not None:
            o.disc_tone = min(max(args.tone, 0.0), 100.0) / 100
        if not args.output and args.print_to is None:
            print("give -o FILE.pdf, --print, or both", file=sys.stderr)
            return 2
        import tempfile
        out = args.output or tempfile.mkstemp(prefix="discdesign-disc-", suffix=".pdf")[1]
        if args.test:
            disc_test_page(out, o)
        else:
            render_disc_pdf(projs, out)
        if args.output:
            print(f"Wrote {args.output}")
        if args.print_to is not None:
            title = "Disc alignment test" if args.test else " + ".join(p.title or "Disc" for p in projs)
            rc = _lp(out, title, args.print_to, DISC_LP_OPTIONS + args.lp_option)
            if not args.output:
                Path(out).unlink(missing_ok=True)
            if rc == 0:
                n = 1 if args.test else sum(len(p.discs) or 1 for p in projs) * max(1, o.disc_copies)
                print(f"Wait for the printer to ask for the disc ({n} in all), then load each "
                      "printable disc in the tray.")
            return rc
        return 0

    if args.cmd == "disc-align":
        from . import discalign
        from .model import Output
        from .render import disc_geometry
        if (args.scan is None) == (args.image is None):
            print("give --scan [DEVICE] or --image FILE", file=sys.stderr)
            return 2
        proj = None
        if args.project:
            if not args.project.endswith(".json"):
                print("the project must be a saved .json (it holds the offsets)", file=sys.stderr)
                return 2
            proj = Project.load(args.project)
        o = proj.output if proj else Output()
        if args.outer is not None:
            o.disc_outer_mm = args.outer
        if args.inner is not None:
            o.disc_inner_mm = args.inner
        if args.offset:
            o.disc_offset_x_mm, o.disc_offset_y_mm = args.offset
        outer, inner, x0, y0 = disc_geometry(o)
        try:
            if args.image:
                from PIL import Image
                img = Image.open(args.image)
                img.load()
                dpi = args.dpi
            else:
                dev = args.scan
                if not dev:
                    devs = discalign.scanners()
                    if not devs:
                        print("No scanner found (needs SANE's scanimage, and sane-airscan for network "
                              "scanners). Scan the disc yourself and use --image.", file=sys.stderr)
                        return 1
                    dev, desc = devs[0]
                    print(f"Scanner: {desc}")
                img, dpi = discalign.scan_disc(dev, progress=print)
                if args.keep_scan:
                    img.save(args.keep_scan, dpi=(dpi, dpi))
                    print(f"Saved the scan to {args.keep_scan}")
            res = discalign.measure(img, dpi, outer=outer, inner=inner)
        except discalign.AlignError as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
        nx, ny = res.offsets(x0, y0)
        print(res.summary())
        print(f"Printed with offsets X {x0:+.2f} Y {y0:+.2f}; corrected: X {nx:+.2f} Y {ny:+.2f}")
        print(f"  (discdesign disc ... --offset {nx:.2f} {ny:.2f})")
        if args.save and proj:
            o.disc_offset_x_mm, o.disc_offset_y_mm = nx, ny
            proj.save(args.project)
            print(f"Saved them in {args.project}")
        elif args.save:
            print("--save needs a project .json", file=sys.stderr)
        return 0

    if args.cmd == "cutter":
        from .cutter import Cameo, CutterError, scan
        try:
            found = scan()
            for name, addr in found:
                print(f"found  {name}  ({addr})")
            if not found:
                print("No Silhouette cutter is advertising over Bluetooth.")
                return 1
            with Cameo(args.device or "") as cam:
                print(f"version  {cam.version()}")
                print(f"tools    {cam.tool_names()}")
                print(f"status   {cam.status()}")
                for raw in args.send or []:
                    text = raw.encode().decode("unicode_escape")
                    esc = text.startswith("\x1b")
                    cam.write(text.encode("latin-1") + (b"" if esc else b"\x03"))
                    time.sleep(1.5)
                    print(f"sent {raw!r} -> buffer {bytes(cam._buf)!r}, status {cam.status()}")
        except CutterError as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
        return 0

    if args.cmd == "burn":
        from .burn import BurnError, BurnSettings, burn, disc_status, find_drives, plan_disc
        proj, warns = _load(args.source)
        for w in warns:
            print(f"! {w}", file=sys.stderr)
        try:
            plan = plan_disc(proj, args.disc - 1)
        except BurnError as e:
            print(e, file=sys.stderr)
            return 1
        m, s = divmod(int(round(plan.seconds)), 60)
        print(f"{plan.performer} - {plan.title}: {len(plan.tracks)} tracks, {m}:{s:02d}")
        for w in plan.warnings:
            print(f"! {w}")
        for p in plan.problems:
            print(f"! {p}", file=sys.stderr)
        try:
            device = args.device
            if not device:
                drives = find_drives()
                if not drives:
                    print("No CD writer found.", file=sys.stderr)
                    return 1
                device = drives[0].device
                print(f"Drive: {drives[0].name} ({device})")
            ds = disc_status(device)
        except BurnError as e:
            print(e, file=sys.stderr)
            return 1
        print(f"Disc: {ds.text}")
        if args.list:
            for t in plan.tracks:
                print(f"  {t.number:2d}. {t.title}")
            return 0 if not plan.problems else 1
        if plan.problems:
            return 1
        if not ds.present or not ds.blank:
            print("Put a blank CD-R in the drive.", file=sys.stderr)
            return 1
        if ds.capacity and plan.seconds > ds.capacity:
            print("The album is longer than this disc holds.", file=sys.stderr)
            return 1
        st = BurnSettings(device=device, speed=args.speed, gap=args.gap, cd_text=not args.no_cd_text,
                          simulate=args.simulate, eject=not args.no_eject)
        last = [""]

        def progress(f, msg):
            key = msg.split(":")[0] + str(int(f * 50))     # a line per phase, and every 2%
            if key != last[0]:
                print(f"{int(f * 100):3d}%  {msg}", flush=True)
                last[0] = key

        def log(text):
            if args.toc and text.startswith("CD_DA"):
                Path(args.toc).write_text(text)
        try:
            burn(plan, st, progress, log=log)
        except KeyboardInterrupt:
            print("Stopped.", file=sys.stderr)
            return 1
        except BurnError as e:
            print(e, file=sys.stderr)
            return 1
        print("Simulation finished: the disc would burn fine." if args.simulate else "The CD is ready.")
        return 0

    if args.cmd == "cut":
        from .cutter import (TEST_CREASE_FORCES, Cameo, CutSettings, CutterError, build_job, build_test_sheet,
                             cut_sheets, render_test_sheet,
                             job_text)
        projs = [_load(src)[0] for src in args.source]
        o = projs[0].output
        if args.paper:
            o.paper, o.tray_paper = args.paper, ""
        if args.tray_paper:
            o.tray_paper = args.tray_paper
        if args.single_front:
            o.standard_front = "single"
        st = CutSettings.from_output(o)
        if args.material:
            from .cutter import MATERIALS
            if args.material not in MATERIALS:
                print(f"error: unknown material {args.material!r}; choose from {', '.join(MATERIALS)}",
                      file=sys.stderr)
                return 2
            _, st.mat, st.force, st.speed, st.depth, st.passes, fold, fold_force = MATERIALS[args.material]
            if fold:
                st.crease_mode, st.crease_force = fold, fold_force
        for opt, attr in (("force", "force"), ("speed", "speed"), ("depth", "depth"), ("passes", "passes"), ("mat", "mat"),
                          ("crease", "crease_mode"), ("crease_holder", "crease_holder"),
                          ("crease_force", "crease_force")):
            if getattr(args, opt) is not None:
                setattr(st, attr, getattr(args, opt))
        if args.search_shift:
            st.search_x, st.search_y = args.search_shift
        if args.offset:
            st.offset_x, st.offset_y = args.offset
        forces = [f for f in (args.test_sheet or []) if 1 <= f <= 33][:9] or list(TEST_CREASE_FORCES)
        if args.test_sheet_pdf:
            render_test_sheet(args.test_sheet_pdf, o.paper, forces)
            print(f"Wrote {args.test_sheet_pdf}. Print it at actual size, then cut it with --test-sheet "
                  f"(the same forces).")
            return 0
        if args.test_sheet is not None:
            try:
                cmds = build_test_sheet(st, o.paper, forces)
            except CutterError as e:
                print(f"error: {e}", file=sys.stderr)
                return 2
            what = "test sheet"
        else:
            sheets = cut_sheets(projs, args.pieces)
            if args.list or args.page is None:
                for sh in sheets:
                    warn = f"   ! {'; '.join(sh.problems)}" if sh.problems else ""
                    print(f"page {sh.page:2d}  {sh.title}  ({sh.summary}){warn}")
                if not args.list:
                    print("Choose one with --page N", file=sys.stderr)
                return 0
            sheet = next((sh for sh in sheets if sh.page == args.page), None)
            if sheet is None:
                print(f"Page {args.page} has nothing to cut (see --list).", file=sys.stderr)
                return 1
            if sheet.problems:
                print(f"! {'; '.join(sheet.problems)}", file=sys.stderr)
            try:
                cmds = build_job(sheet, st)
            except CutterError as e:
                print(f"error: {e}", file=sys.stderr)
                return 2
            what = f"page {sheet.page} ({sheet.title})"
        if args.dry_run:
            Path(args.dry_run).write_text(job_text(cmds))
            print(f"Wrote the commands for {what} to {args.dry_run}")
            return 0
        try:
            with Cameo(args.device or o.cutter or "") as cam:
                def progress(f, msg):
                    if msg:
                        print(f"{int(f * 100):3d}%  {msg}")
                cam.run(cmds, progress)
        except CutterError as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
        print(f"Finished {what}. The mat has been unloaded.")
        return 0

    if args.cmd == "duplex-test":
        if args.print_to is not None:
            import io
            buf, pages = io.BytesIO(), []
            duplex_test(buf, args.paper, cards=args.cards, pages=pages)
            media = "iso_a4_210x297mm" if args.paper == "a4" else "na_letter_8.5x11in"
            return _print_sheets(buf.getvalue(), pages, "Duplex test" + (" - cards" if args.cards else ""),
                                 args.print_to, [f"media={media}"])
        duplex_test(args.output, args.paper, cards=args.cards)
        print(f"Wrote {args.output}")
        return 0

    if args.cmd == "calibrate":
        calibration_page(args.output, args.x, args.y)
        print(f"Wrote {args.output}")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
