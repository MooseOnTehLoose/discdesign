"""Font registration. Uses DejaVu/Liberation/Noto TrueType fonts when present so
track titles in any script print correctly; falls back to the PDF core fonts."""
from __future__ import annotations

from pathlib import Path

from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

SEARCH_DIRS = [
    Path("/usr/share/fonts"), Path("/usr/local/share/fonts"), Path.home() / ".fonts",
    Path.home() / ".local/share/fonts",
    # inside a Flatpak sandbox the host's fonts are mounted here
    Path("/run/host/fonts"), Path("/run/host/user-fonts"), Path("/run/host/local-fonts"),
    Path("/Library/Fonts"), Path("/System/Library/Fonts"),
    Path.home() / "Library/Fonts", Path("C:/Windows/Fonts"),
]

# family -> list of candidate (regular, bold, italic, bolditalic) file names
CANDIDATES = {
    "Sans": [("DejaVuSans.ttf", "DejaVuSans-Bold.ttf", "DejaVuSans-Oblique.ttf", "DejaVuSans-BoldOblique.ttf"),
             ("LiberationSans-Regular.ttf", "LiberationSans-Bold.ttf", "LiberationSans-Italic.ttf", "LiberationSans-BoldItalic.ttf"),
             ("NotoSans-Regular.ttf", "NotoSans-Bold.ttf", "NotoSans-Italic.ttf", "NotoSans-BoldItalic.ttf"),
             ("arial.ttf", "arialbd.ttf", "ariali.ttf", "arialbi.ttf")],
    "Serif": [("DejaVuSerif.ttf", "DejaVuSerif-Bold.ttf", "DejaVuSerif-Italic.ttf", "DejaVuSerif-BoldItalic.ttf"),
              ("LiberationSerif-Regular.ttf", "LiberationSerif-Bold.ttf", "LiberationSerif-Italic.ttf", "LiberationSerif-BoldItalic.ttf"),
              ("NotoSerif-Regular.ttf", "NotoSerif-Bold.ttf", "NotoSerif-Italic.ttf", "NotoSerif-BoldItalic.ttf"),
              ("times.ttf", "timesbd.ttf", "timesi.ttf", "timesbi.ttf")],
    "Mono": [("DejaVuSansMono.ttf", "DejaVuSansMono-Bold.ttf", "DejaVuSansMono-Oblique.ttf", "DejaVuSansMono-BoldOblique.ttf"),
             ("LiberationMono-Regular.ttf", "LiberationMono-Bold.ttf", "LiberationMono-Italic.ttf", "LiberationMono-BoldItalic.ttf"),
             ("cour.ttf", "courbd.ttf", "couri.ttf", "courbi.ttf")],
}
CORE = {
    "Sans": ("Helvetica", "Helvetica-Bold", "Helvetica-Oblique", "Helvetica-BoldOblique"),
    "Serif": ("Times-Roman", "Times-Bold", "Times-Italic", "Times-BoldItalic"),
    "Mono": ("Courier", "Courier-Bold", "Courier-Oblique", "Courier-BoldOblique"),
}
FAMILIES = list(CORE)

_index: dict[str, Path] | None = None
_resolved: dict[str, tuple[str, str, str, str]] = {}


def _font_index() -> dict[str, Path]:
    global _index
    if _index is None:
        _index = {}
        for d in SEARCH_DIRS:
            if d.is_dir():
                for p in d.rglob("*.tt[fc]"):
                    _index.setdefault(p.name.lower(), p)
    return _index


def family(name: str) -> tuple[str, str, str, str]:
    """Return (regular, bold, italic, bolditalic) font names registered with reportlab."""
    name = name if name in CORE else "Sans"
    if name in _resolved:
        return _resolved[name]
    idx = _font_index()
    for files in CANDIDATES[name]:
        paths = [idx.get(f.lower()) for f in files]
        if all(paths):
            names = []
            for variant, p in zip(("", "-Bold", "-Italic", "-BoldItalic"), paths):
                fname = f"DD{name}{variant}"
                if fname not in pdfmetrics.getRegisteredFontNames():
                    pdfmetrics.registerFont(TTFont(fname, str(p)))
                names.append(fname)
            _resolved[name] = tuple(names)
            return _resolved[name]
    _resolved[name] = CORE[name]
    return _resolved[name]


def is_core(fontname: str) -> bool:
    return not fontname.startswith("DD")


# ---------------------------------------------------------------- glyph fallback
# Used for characters the chosen family lacks (e.g. CJK). Must be TrueType
# outlines: reportlab cannot embed CFF-based .otf/.ttc fonts such as Noto CJK.
FALLBACK_FILES = ["DroidSansFallbackFull.ttf", "DroidSansFallback.ttf", "Arial Unicode.ttf",
                  "ArialUnicodeMS.ttf", "msgothic.ttc", "msyh.ttf", "simsun.ttc", "malgun.ttf",
                  "unifont.ttf"]
_fallback: str | None | bool = False
_cmaps: dict[str, set] = {}


def fallback_font() -> str | None:
    global _fallback
    if _fallback is False:
        _fallback = None
        idx = _font_index()
        for f in FALLBACK_FILES:
            p = idx.get(f.lower())
            if p:
                try:
                    pdfmetrics.registerFont(TTFont("DDFallback", str(p), subfontIndex=0))
                    _fallback = "DDFallback"
                    break
                except Exception:
                    continue
    return _fallback


def _cmap(fontname: str) -> set | None:
    if fontname not in _cmaps:
        f = pdfmetrics.getFont(fontname)
        face = getattr(f, "face", None)
        cm = getattr(face, "charToGlyph", None)
        _cmaps[fontname] = set(cm) if cm else None
    return _cmaps[fontname]


def runs(text: str, fontname: str) -> list[tuple[str, str]]:
    """Split text into (segment, font) runs so every character uses a font that has it."""
    if not text or all(ord(ch) < 256 for ch in text):
        return [(text, fontname)]
    cm = _cmap(fontname)
    fb = fallback_font()
    cmf = _cmap(fb) if fb else None
    out: list[list] = []
    for ch in text:
        f = fontname
        if not ch.isspace() and cm is not None and ord(ch) not in cm and cmf and ord(ch) in cmf:
            f = fb
        elif cm is None and ord(ch) > 255 and fb:  # core font: no glyph table, assume Latin-1
            f = fb
        if out and (out[-1][1] == f or ch.isspace()):
            out[-1][0] += ch
        else:
            out.append([ch, f])
    return [(a, b) for a, b in out]
