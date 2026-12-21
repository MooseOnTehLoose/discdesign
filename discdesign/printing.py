"""Sending the print jobs (render.JOBS) to their printers.

A job can be split before it is sent: with a printer that prints both sides by itself,
each two-sided sheet (a booklet's outside and inside, a card sheet and its track-list
backs) goes as a two-sided job turned over on the right edge, and one-sided sheets go as
a one-sided job, so nothing ends up on the back of something else.

With a printer that can't (the Canon G620), the back of each sheet starts a job of its own
that waits in the CUPS queue (job-hold-until=indefinite) until it is released, once the
printed sheet has been turned over and put back in the tray: otherwise the back would
come out straight away on a fresh sheet.
"""
from __future__ import annotations

import io
from dataclasses import dataclass, field

from . import ipp
from .render import one_at_a_time

# Disc tray job: the PPD page size and options of a Canon driverless queue (the TS702a's
# IPP media-col-database: 120 x 120 mm, source and type "disc"). High quality: Normal
# prints discs much too light and flat.
DISC_OPTIONS = {"PageSize": "120x120mm", "InputSlot": "Disc", "MediaType": "Disc",
                "cupsPrintQuality": "High"}
SIDES = {"long": "two-sided-long-edge", "short": "two-sided-short-edge", "": "one-sided"}


@dataclass
class Part:
    pages: list[int]          # 0-based pages of the job's PDF
    sides: str                # IPP sides
    labels: list[str]
    hold: bool = False        # starts with the back of a sheet turned over by hand: wait for it
    flip: str = ""            # long | short: the edge that sheet turns over on


@dataclass
class Held:
    job_id: int
    label: str                # what prints when it is released (the back's page label)
    flip: str                 # long | short
    follow: list[int] = field(default_factory=list)   # held one-sided jobs after it, released with it


@dataclass
class Sent:
    ids: list[int]            # every CUPS job, in order
    held: list[Held]          # those waiting for a sheet to be turned over, in order


def split(pages: list[dict], auto_duplex: bool) -> list[Part]:
    """The job's pages in order, grouped into parts that print the same way."""
    parts: list[Part] = []
    for i, pg in enumerate(pages):
        two = auto_duplex and pg.get("side") in ("front", "back")
        sides = SIDES[pg.get("flip", "")] if two else SIDES[""]
        if not auto_duplex and pg.get("side") == "back" and parts:   # by hand: wait for the turned sheet
            parts.append(Part([i], sides, [pg.get("label", "")], hold=True, flip=pg.get("flip") or "long"))
        elif parts and parts[-1].sides == sides and not (parts[-1].hold and pg.get("side") == "front"):
            # front/back pairs stay in order; by hand, a new front waits for the last back
            parts[-1].pages.append(i)
            parts[-1].labels.append(pg.get("label", ""))
        else:
            parts.append(Part([i], sides, [pg.get("label", "")]))
    return parts


@one_at_a_time
def extract(pdf: bytes, pages: list[int]) -> bytes:
    """Those pages of *pdf*, as a PDF of their own."""
    import pypdfium2 as pdfium
    src = pdfium.PdfDocument(pdf)
    dst = pdfium.PdfDocument.new()
    try:
        dst.import_pages(src, pages)
        buf = io.BytesIO()
        dst.save(buf)
        return buf.getvalue()
    finally:
        dst.close()
        src.close()


def send(printer: str, pdf: bytes, pages: list[dict], title: str, auto_duplex: bool,
         options: dict | None = None) -> Sent:
    """Send a rendered job to *printer*, split as above. The parts that wait for a sheet to
    be turned over are sent held: release() them in order once it is back in the tray."""
    parts = split(pages, auto_duplex) if pages else [Part([], SIDES[""], [])]
    sent = Sent([], [])
    try:
        for n, part in enumerate(parts):
            data = pdf if len(parts) == 1 else extract(pdf, part.pages)
            opts = dict(options or {})
            opts.setdefault("sides", part.sides)
            if sent.held or part.hold:   # all after the first turn waits: nothing prints while it's out
                opts["job-hold-until"] = "indefinite"
            name = title if len(parts) == 1 else f"{title} ({n + 1}/{len(parts)})"
            job_id = ipp.print_pdf(printer, data, name, opts)
            sent.ids.append(job_id)
            if part.hold:
                sent.held.append(Held(job_id, part.labels[0], part.flip))
            elif sent.held:
                sent.held[-1].follow.append(job_id)
    except Exception:
        cancel(sent)
        raise
    return sent


def release(held: Held) -> None:
    """Print the back of the turned-over sheet, and the pages after it up to the next turn."""
    for job_id in [held.job_id] + held.follow:
        ipp.release_job(job_id)


def cancel(sent: Sent, start: int = 0) -> None:
    """Cancel the held parts from *start* on."""
    for h in sent.held[start:]:
        for job_id in [h.job_id] + h.follow:
            try:
                ipp.cancel_job(job_id)
            except ipp.IPPError:
                pass


def turn_instructions(flip: str) -> str:
    """How to put a printed sheet back for its other side. Every two-sided sheet here turns
    over left-right as its printing reads (*flip* is the paper edge that makes: the long edge
    of the portrait card sheet, the short edge of the landscape booklet), so it reads the same."""
    return ("When it has come out, hold the sheet so its printing reads the right way up, turn it "
            "over like a book page (left to right), and put it back in the tray blank side up, "
            "the same way round as for your duplex test.")
