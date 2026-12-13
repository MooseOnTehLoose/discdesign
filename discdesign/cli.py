"""Command-line interface.

  discdesign gui [FOLDER|PROJECT.json]        open the editor
  discdesign analyze FOLDER [-o project.json]  scan a folder and save a project
  discdesign render PROJECT.json|FOLDER [SECOND_ALBUM] -o out.pdf [--pieces ...]
  discdesign calibrate [-o avery8692-test.pdf] [--x MM --y MM]
  discdesign cut SOURCE... --list | --page N [--dry-run FILE]   Silhouette Cameo print & cut
  discdesign cutter                              find the Cameo over Bluetooth
  discdesign duplex-test [--cards] [-o duplex-test.pdf]   manual two-sided printing check
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from .model import Project, fmt_time
from .render import PIECES, calibration_page, duplex_test, render_pdf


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
    for k in ("front", "back", "inside", "disc"):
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
    r.add_argument("--paper", choices=["letter", "a4"])
    r.add_argument("--single-front", action="store_true",
                   help="120 mm front card instead of a folded booklet")
    r.add_argument("--single-back", action="store_true",
                   help="with --single-front: print the track list on the card's back (2-sided)")
    r.add_argument("--rotate-card-backs", action="store_true",
                   help="turn the card-back page 180° (for manual duplex reloading)")
    r.add_argument("--no-crop-marks", action="store_true")
    r.add_argument("--label-offset", nargs=2, type=float, metavar=("X_MM", "Y_MM"),
                   help="Avery 8692 printer calibration offset")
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
    ct.add_argument("--pieces", nargs="+", choices=list(PIECES))
    ct.add_argument("--force", type=int, help="blade force 1-33 (default 20, card stock)")
    ct.add_argument("--speed", type=int, help="blade speed 1-30 (default 4)")
    ct.add_argument("--depth", type=int, help="AutoBlade depth 1-10 (default 3)")
    ct.add_argument("--passes", type=int)
    ct.add_argument("--offset", nargs=2, type=float, metavar=("X_MM", "Y_MM"),
                    help="nudge the cuts right/down (negative: left/up) after registration")
    ct.add_argument("--search-shift", nargs=2, type=float, metavar=("X_MM", "Y_MM"),
                    help="move where the registration search starts (negative: toward the corner)")
    ct.add_argument("--material", help="blade preset: glossy-photo-es (the only one so far)")
    ct.add_argument("--mat", choices=["sticky", "es"], help="cutting mat: sticky (adhesive) or es (electrostatic)")
    ct.add_argument("--crease", choices=["emboss", "score", "perforate", "off"],
                    help="fold lines: embossing tool (holder 2), light blade score, perforate, or off")
    ct.add_argument("--crease-holder", type=int, choices=[1, 2])
    ct.add_argument("--crease-force", type=int)
    ct.add_argument("--test-cut", action="store_true",
                    help="cut a 10 mm test square at the mat's top-left instead (no marks needed)")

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

    if args.cmd == "render":
        projs = []
        for src in args.source:
            proj, warns = _load(src)
            for w in warns:
                print(f"! {Path(src).name}: {w}", file=sys.stderr)
            projs.append(proj)
        o = projs[0].output  # shared by every album in the batch
        if args.paper:
            o.paper = args.paper
        if args.single_front or args.single_back:
            o.standard_front = "single"
        if args.single_back:
            o.single_back = True
        if args.no_crop_marks:
            o.crop_marks = False
        if args.rotate_inside:
            o.inside_rotate_180 = True
        if args.rotate_card_backs:
            o.card_back_rotate_180 = True
        if args.label_offset:
            o.label_offset_x_mm, o.label_offset_y_mm = args.label_offset
        if args.cut_marks:
            o.cut_marks = True
        if not args.output and args.print_to is None:
            print("give -o FILE.pdf, --print, or both", file=sys.stderr)
            return 2
        import tempfile
        out = args.output or tempfile.mkstemp(prefix="discdesign-", suffix=".pdf")[1]
        render_pdf(projs, out, pieces=args.pieces, outlines=args.outlines)
        if args.output:
            print(f"Wrote {args.output}")
        if args.print_to is not None:
            import shutil
            import subprocess
            if not shutil.which("lp"):
                print("lp (CUPS) not found; print the PDF from another program", file=sys.stderr)
                return 1
            cmd = ["lp", "-t", " + ".join(p.title or "CD insert" for p in projs),
                   "-o", f"media={'A4' if o.paper == 'a4' else 'Letter'}",
                   "-o", "print-scaling=none", "-o", "fit-to-page=false"]
            if args.print_to:
                cmd += ["-d", args.print_to]
            for opt in args.lp_option:
                cmd += ["-o", opt]
            res = subprocess.run(cmd + [out], capture_output=True, text=True)
            if not args.output:
                Path(out).unlink(missing_ok=True)
            if res.returncode:
                print(res.stderr.strip() or "printing failed", file=sys.stderr)
                return 1
            print(res.stdout.strip() or "Sent to the printer.")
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
        from .cutter import (Cameo, CutSettings, CutterError, build_job, build_test_cut, cut_sheets,
                             job_text)
        projs = [_load(src)[0] for src in args.source]
        o = projs[0].output
        if args.paper:
            o.paper = args.paper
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
        if args.test_cut:
            cmds = build_test_cut(st)
            what = "test cut"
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
            cmds = build_job(sheet, st)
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
