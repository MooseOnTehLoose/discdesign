"""Sending the print jobs (render.JOBS) to their printers.

A job can be split before it is sent: with a printer that prints both sides by itself,
each two-sided sheet (a booklet's outside and inside, a card sheet and its track-list
backs) goes as a two-sided job turned over on the right edge, and one-sided sheets go as
a one-sided job, so nothing ends up on the back of something else.
"""
from __future__ import annotations

import io
from dataclasses import dataclass

from . import ipp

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


def split(pages: list[dict], auto_duplex: bool) -> list[Part]:
    """The job's pages in order, grouped into parts that print the same way."""
    parts: list[Part] = []
    for i, pg in enumerate(pages):
        two = auto_duplex and pg.get("side") in ("front", "back")
        sides = SIDES[pg.get("flip", "")] if two else SIDES[""]
        if parts and parts[-1].sides == sides:     # front/back pairs stay in order
            parts[-1].pages.append(i)
            parts[-1].labels.append(pg.get("label", ""))
        else:
            parts.append(Part([i], sides, [pg.get("label", "")]))
    return parts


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
         options: dict | None = None) -> list[int]:
    """Send a rendered job to *printer*, split as above. Returns the CUPS job ids."""
    parts = split(pages, auto_duplex) if pages else [Part([], SIDES[""], [])]
    ids = []
    for n, part in enumerate(parts):
        data = pdf if len(parts) == 1 else extract(pdf, part.pages)
        opts = dict(options or {})
        opts.setdefault("sides", part.sides)
        name = title if len(parts) == 1 else f"{title} ({n + 1}/{len(parts)})"
        ids.append(ipp.print_pdf(printer, data, name, opts))
    return ids
