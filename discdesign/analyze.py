"""Scan a folder of CD audio + artwork and build a pre-populated Project.

What it looks at:
  * audio files (mp3, flac, m4a, ogg, opus, wav, aiff, wma, ape, wv) - tags via mutagen
  * a .cue sheet (used when the rip is one big file, or to fill gaps)
  * image files, classified by name (cover/front/folder, back, disc/cd, inside/booklet)
  * artwork embedded in the audio files when no image file is found
  * credits*.txt / notes*.txt / liner*.txt / info.txt for extra text
  * sub-folders named like "CD1", "Disc 2" for multi-disc albums
"""
from __future__ import annotations

import base64
import hashlib
import os
import re
from collections import OrderedDict, defaultdict
from pathlib import Path

from .model import Disc, Images, Project, Track, fmt_time

try:
    import mutagen
except ImportError:  # pragma: no cover - mutagen is a hard dependency in practice
    mutagen = None

AUDIO_EXT = {".mp3", ".flac", ".m4a", ".mp4", ".aac", ".ogg", ".oga", ".opus",
             ".wav", ".aif", ".aiff", ".wma", ".ape", ".wv", ".mpc"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tif", ".tiff"}

CD_MINUTES = 80  # 700 MB CD-R; 74-minute blanks also exist

CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "discdesign"

# Human-readable credit labels, keyed by tag role
ROLE_LABELS = OrderedDict([
    ("composer", "Written by"),
    ("lyricist", "Lyrics by"),
    ("arranger", "Arranged by"),
    ("conductor", "Conducted by"),
    ("producer", "Produced by"),
    ("engineer", "Engineered by"),
    ("mixer", "Mixed by"),
    ("mastering", "Mastered by"),
    ("remixer", "Remixed by"),
    ("programming", "Programmed by"),
    ("performer", "Performers"),
])

# Raw tag names that map to a role, per tag format (lower-cased for matching)
VORBIS_ROLES = {
    "composer": "composer", "lyricist": "lyricist", "writer": "composer",
    "songwriter": "composer", "arranger": "arranger", "conductor": "conductor",
    "producer": "producer", "engineer": "engineer", "mixer": "mixer",
    "mastering": "mastering", "remixer": "remixer", "performer": "performer",
}
ID3_ROLES = {"TCOM": "composer", "TEXT": "lyricist", "TPE3": "conductor",
             "TPE4": "remixer"}
TIPL_ROLES = {"producer": "producer", "engineer": "engineer", "mix": "mixer",
              "mixer": "mixer", "arranger": "arranger", "mastering": "mastering",
              "dj-mix": "mixer"}
MP4_ROLES = {"\xa9wrt": "composer"}

# MusicBrainz ids written by Picard and other taggers; tag names compared with
# everything but letters removed ("MusicBrainz Album Id", "musicbrainz_albumid" ...)
MBID_KEYS = {"musicbrainztrackid": "recording_id", "musicbrainzalbumid": "release_id",
             "musicbrainzalbumartistid": "albumartist_id"}


def _mbid_attr(name: str) -> str | None:
    return MBID_KEYS.get(re.sub(r"[^a-z]", "", name.lower()))


# ---------------------------------------------------------------- helpers

def _first(v) -> str:
    if v is None:
        return ""
    if isinstance(v, (list, tuple)):
        v = v[0] if v else ""
    if isinstance(v, tuple):  # MP4 trkn is (n, total)
        v = v[0]
    return str(v).strip()


def _int_prefix(s: str) -> int:
    m = re.match(r"\s*(\d+)", s or "")
    return int(m.group(1)) if m else 0


def _natural_key(p: Path):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", p.name)]


def _parse_filename(stem: str) -> tuple[int, str, str]:
    """'03 - Artist - Title' -> (3, 'Artist', 'Title')."""
    num = 0
    m = re.match(r"^\s*(?:(?:cd|disc)\s*\d+[\s._-]*)?(\d{1,3})(?:[\s._)-]+)(.*)$", stem, re.I)
    rest = stem
    if m and m.group(2):
        num, rest = int(m.group(1)), m.group(2)
    rest = rest.replace("_", " ").strip()
    parts = [p.strip() for p in re.split(r"\s+-\s+", rest) if p.strip()]
    if len(parts) >= 2:
        return num, parts[0], " - ".join(parts[1:])
    return num, "", rest


def _parse_folder_name(name: str) -> tuple[str, str, str]:
    """'Artist - Album (1999)' -> (artist, album, year)."""
    year = ""
    m = re.search(r"[\[(]((?:19|20)\d{2})[\])]", name)
    if m:
        year = m.group(1)
        name = (name[:m.start()] + name[m.end():]).strip()
    m = re.match(r"^((?:19|20)\d{2})\s*-\s*(.+)$", name)
    if m:
        year, name = year or m.group(1), m.group(2)
    parts = [p.strip() for p in name.split(" - ", 1)]
    if len(parts) == 2:
        return parts[0], parts[1], year
    return "", name.strip(), year


def _disc_number_from_dir(name: str) -> int:
    m = re.search(r"\b(?:cd|disc|disk)\s*[-_ ]?(\d+)", name, re.I)
    return int(m.group(1)) if m else 0


def _split_names(value: str) -> list[str]:
    parts = re.split(r"\s*(?:;|/|\x00|\s&\s|,\s(?=[A-Z]))\s*", value)
    return [p.strip() for p in parts if p.strip()]


# ---------------------------------------------------------------- tags

class TagInfo:
    def __init__(self):
        self.title = self.artist = self.album = self.albumartist = ""
        self.date = self.genre = self.label = self.copyright = self.catalog = ""
        self.track = 0
        self.disc = 0
        self.length = 0.0
        self.roles: dict[str, list[str]] = defaultdict(list)
        self.picture: bytes | None = None
        self.recording_id = self.release_id = self.albumartist_id = ""


def read_tags(path: Path) -> TagInfo:
    info = TagInfo()
    if mutagen is None:
        return info
    try:
        f = mutagen.File(path)
    except Exception:
        return info
    if f is None:
        return info
    info.length = float(getattr(getattr(f, "info", None), "length", 0) or 0)
    tags = f.tags
    if tags is None:
        return info

    cls = type(tags).__name__
    if cls == "ID3" or hasattr(tags, "getall"):
        _read_id3(tags, info)
    elif cls == "MP4Tags":
        _read_mp4(tags, info)
    else:  # Vorbis comments (FLAC, Ogg, Opus), APEv2, ASF ...
        _read_generic(tags, info)

    # FLAC stores pictures outside the comment block
    if info.picture is None and getattr(f, "pictures", None):
        pics = f.pictures
        front = [p for p in pics if getattr(p, "type", 0) == 3]
        info.picture = (front or pics)[0].data
    return info


def _read_id3(tags, info: TagInfo):
    def t(fid):
        fr = tags.get(fid)
        return _first(fr.text) if fr is not None and hasattr(fr, "text") else ""
    info.title, info.artist, info.album = t("TIT2"), t("TPE1"), t("TALB")
    info.albumartist = t("TPE2")
    info.date = t("TDRC") or t("TYER")
    info.genre, info.label, info.copyright = t("TCON"), t("TPUB"), t("TCOP")
    info.track, info.disc = _int_prefix(t("TRCK")), _int_prefix(t("TPOS"))
    for txxx in tags.getall("TXXX"):
        desc = (txxx.desc or "").lower()
        if desc in ("catalognumber", "catalog number", "catalog"):
            info.catalog = _first(txxx.text)
        elif desc in VORBIS_ROLES:
            info.roles[VORBIS_ROLES[desc]] += _split_names(_first(txxx.text))
        elif _mbid_attr(desc):
            setattr(info, _mbid_attr(desc), _first(txxx.text))
    for ufid in tags.getall("UFID"):
        if ufid.owner == "http://musicbrainz.org" and ufid.data:
            info.recording_id = ufid.data.decode("ascii", "ignore").strip()
    for fid, role in ID3_ROLES.items():
        if t(fid):
            info.roles[role] += _split_names(t(fid))
    for fid in ("TIPL", "IPLS", "TMCL"):
        for fr in tags.getall(fid):
            for pair in getattr(fr, "people", []) or []:
                if len(pair) != 2:
                    continue
                role, name = pair[0].strip().lower(), pair[1].strip()
                if fid == "TMCL":  # musician credits: role is the instrument
                    info.roles["performer"].append(f"{name} ({role})" if role else name)
                elif role in TIPL_ROLES:
                    info.roles[TIPL_ROLES[role]].append(name)
    pics = tags.getall("APIC")
    if pics:
        front = [p for p in pics if p.type == 3]
        info.picture = (front or pics)[0].data


def _read_mp4(tags, info: TagInfo):
    g = lambda k: _first(tags.get(k))
    info.title, info.artist, info.album = g("\xa9nam"), g("\xa9ART"), g("\xa9alb")
    info.albumartist, info.date, info.genre = g("aART"), g("\xa9day"), g("\xa9gen")
    info.copyright = g("cprt")
    trkn, disk = tags.get("trkn"), tags.get("disk")
    info.track = int(trkn[0][0]) if trkn else 0
    info.disc = int(disk[0][0]) if disk else 0
    for k, role in MP4_ROLES.items():
        if g(k):
            info.roles[role] += _split_names(g(k))
    for k, v in tags.items():  # freeform ----:com.apple.iTunes:PRODUCER etc.
        if k.startswith("----:"):
            name = k.rsplit(":", 1)[-1].lower()
            val = v[0].decode("utf-8", "ignore") if v and isinstance(v[0], (bytes, bytearray)) else _first(v)
            if name in VORBIS_ROLES:
                info.roles[VORBIS_ROLES[name]] += _split_names(val)
            elif name in ("label", "organization", "publisher"):
                info.label = val
            elif name in ("catalognumber",):
                info.catalog = val
            elif _mbid_attr(name):
                setattr(info, _mbid_attr(name), val.strip())
    covr = tags.get("covr")
    if covr:
        info.picture = bytes(covr[0])


def _read_generic(tags, info: TagInfo):
    try:
        items = {k.lower(): v for k, v in tags.items()}
    except Exception:
        return
    g = lambda *ks: next((_first(items[k]) for k in ks if k in items and _first(items[k])), "")
    info.title, info.artist, info.album = g("title"), g("artist", "author"), g("album", "wm/albumtitle")
    info.albumartist = g("albumartist", "album artist", "wm/albumartist")
    info.date = g("date", "year", "originaldate", "wm/year")
    info.genre = g("genre", "wm/genre")
    info.label = g("organization", "label", "publisher", "wm/publisher")
    info.copyright = g("copyright")
    info.catalog = g("catalognumber", "catalog")
    info.track = _int_prefix(g("tracknumber", "track", "wm/tracknumber"))
    info.disc = _int_prefix(g("discnumber", "disc", "wm/partofset"))
    for key, role in VORBIS_ROLES.items():
        if key in items:
            vals = items[key] if isinstance(items[key], list) else [items[key]]
            for v in vals:
                info.roles[role] += _split_names(str(v))
    for k in items:
        if _mbid_attr(k) and _first(items[k]):
            setattr(info, _mbid_attr(k), _first(items[k]))
    if "metadata_block_picture" in items:
        try:
            from mutagen.flac import Picture
            info.picture = Picture(base64.b64decode(_first(items["metadata_block_picture"]))).data
        except Exception:
            pass


# ---------------------------------------------------------------- cue sheets

def parse_cue(path: Path) -> dict:
    text = None
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = path.read_text(encoding=enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        return {}
    cue = {"title": "", "performer": "", "date": "", "genre": "", "files": [], "tracks": []}
    cur = None
    cur_file = ""
    for line in text.splitlines():
        line = line.strip()
        m = re.match(r'^(\w+)\s+(.*)$', line)
        if not m:
            continue
        cmd, arg = m.group(1).upper(), m.group(2).strip()
        unq = arg[1:arg.rfind('"')] if arg.startswith('"') and arg.rfind('"') > 0 else arg
        if cmd == "FILE":
            cur_file = unq
            cue["files"].append(unq)
        elif cmd == "TRACK":
            cur = {"number": _int_prefix(arg), "title": "", "performer": "",
                   "songwriter": "", "start": None, "file": cur_file}
            cue["tracks"].append(cur)
        elif cmd in ("TITLE", "PERFORMER", "SONGWRITER"):
            target = cur if cur is not None else cue
            target[cmd.lower()] = unq
        elif cmd == "INDEX" and cur is not None:
            mm = re.match(r"0?1\s+(\d+):(\d+):(\d+)", arg)
            if mm:
                cur["start"] = int(mm.group(1)) * 60 + int(mm.group(2)) + int(mm.group(3)) / 75
        elif cmd == "REM":
            mm = re.match(r'(DATE|GENRE)\s+"?([^"]*)"?', arg, re.I)
            if mm:
                cue[mm.group(1).lower()] = mm.group(2)
    return cue


# ---------------------------------------------------------------- images

FRONT_WORDS = ("front", "cover", "folder", "albumart", "album art", "artwork", "jacket")
BACK_WORDS = ("back", "rear", "tray", "inlay")
DISC_WORDS = ("disc", "disk", "cd", "label", "media")
INSIDE_WORDS = ("inside", "booklet", "inner", "insert")


def _classify_image(p: Path) -> str:
    n = p.stem.lower()
    words = re.split(r"[^a-z]+", n)
    if any(w in n for w in INSIDE_WORDS):
        return "inside"
    if any(w in n for w in BACK_WORDS):
        return "back"
    if any(w in words for w in DISC_WORDS) or re.search(r"\b(cd|disc)\d", n):
        return "disc"
    if any(w in n for w in FRONT_WORDS):
        return "front"
    return "other"


def _image_area(p: Path) -> int:
    try:
        from PIL import Image
        with Image.open(p) as im:
            return im.width * im.height
    except Exception:
        return 0


def _save_embedded(data: bytes) -> str:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    ext = ".png" if data[:8] == b"\x89PNG\r\n\x1a\n" else ".jpg"
    out = CACHE_DIR / (hashlib.sha1(data).hexdigest()[:16] + ext)
    if not out.exists():
        out.write_bytes(data)
    return str(out)


def find_images(folder: Path, files: list[Path]) -> Images:
    buckets: dict[str, list[Path]] = defaultdict(list)
    for p in files:
        if p.suffix.lower() in IMAGE_EXT:
            buckets[_classify_image(p)].append(p)
    best = lambda ps: str(max(ps, key=_image_area)) if ps else ""
    imgs = Images(front=best(buckets["front"]), back=best(buckets["back"]),
                  inside=best(buckets["inside"]), disc=best(buckets["disc"]))
    if not imgs.front and buckets["other"]:
        # a lone unlabelled image in the album folder is almost always the cover
        top = [p for p in buckets["other"] if p.parent == folder] or buckets["other"]
        imgs.front = best(top)
    return imgs


# ---------------------------------------------------------------- main entry

def _list_files(folder: Path, max_depth: int = 2) -> list[Path]:
    out = []
    base_depth = len(folder.parts)
    for root, dirs, names in os.walk(folder):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        if len(Path(root).parts) - base_depth >= max_depth:
            dirs[:] = []
        for n in names:
            if not n.startswith("."):
                out.append(Path(root) / n)
    return sorted(out, key=lambda p: [_natural_key(x) for x in [p.parent, p]])


def analyze_folder(folder: str | Path) -> tuple[Project, list[str]]:
    """Return a Project pre-populated from *folder*, plus human-readable warnings."""
    folder = Path(folder).expanduser().resolve()
    if not folder.is_dir():
        raise NotADirectoryError(folder)
    warnings: list[str] = []
    files = _list_files(folder)
    audio = [p for p in files if p.suffix.lower() in AUDIO_EXT]
    cues = [p for p in files if p.suffix.lower() == ".cue"]

    proj = Project(source_folder=str(folder))
    f_artist, f_album, f_year = _parse_folder_name(folder.name)

    # ---- read every audio file
    infos: list[tuple[Path, TagInfo]] = [(p, read_tags(p)) for p in audio]
    if mutagen is None:
        warnings.append("mutagen is not installed: tags could not be read, using file names.")

    # ---- cue sheet path: a single image file + .cue, or no usable audio tags
    cue = parse_cue(cues[0]) if cues else {}
    use_cue = bool(cue.get("tracks")) and (len(audio) <= len(cue.get("files", [])) or not audio)

    discs: dict[int, Disc] = {}
    roles_per_track: list[tuple[Track, dict[str, list[str]]]] = []
    album_votes, artist_votes, albumartist_votes = defaultdict(int), defaultdict(int), defaultdict(int)
    meta = defaultdict(lambda: defaultdict(int))
    picture: bytes | None = None

    if use_cue:
        file_len = {p.name: i.length for p, i in infos}
        tr = cue["tracks"]
        for i, ct in enumerate(tr):
            nxt = tr[i + 1] if i + 1 < len(tr) else None
            start = ct["start"] or 0
            if nxt is not None and nxt["file"] == ct["file"] and nxt["start"] is not None:
                dur = nxt["start"] - start
            else:
                dur = max(0.0, file_len.get(Path(ct["file"]).name, 0.0) - start)
            t = Track(number=ct["number"] or i + 1, title=ct["title"] or f"Track {i + 1}",
                      artist=ct["performer"], duration=dur, source=ct["file"], start=start)
            roles = {"composer": _split_names(ct["songwriter"])} if ct["songwriter"] else {}
            roles_per_track.append((t, roles))
            discs.setdefault(1, Disc(number=1)).tracks.append(t)
        proj.title, proj.artist = cue["title"], cue["performer"]
        proj.year, proj.genre = cue.get("date", ""), cue.get("genre", "")
        for _, inf in infos:
            picture = picture or inf.picture
    else:
        for path, inf in infos:
            fnum, fartist, ftitle = _parse_filename(path.stem)
            dnum = inf.disc or _disc_number_from_dir(path.parent.name) if path.parent != folder else inf.disc
            dnum = dnum or 1
            t = Track(number=inf.track or fnum, title=inf.title or ftitle,
                      artist=inf.artist or fartist, duration=inf.length,
                      source=str(path.relative_to(folder)), mbid=inf.recording_id)
            roles_per_track.append((t, dict(inf.roles)))
            discs.setdefault(dnum, Disc(number=dnum)).tracks.append(t)
            if inf.album:
                album_votes[inf.album] += 1
            if inf.artist:
                artist_votes[inf.artist] += 1
            if inf.albumartist:
                albumartist_votes[inf.albumartist] += 1
            for k in ("date", "genre", "label", "copyright", "catalog", "release_id", "albumartist_id"):
                v = getattr(inf, k)
                if v:
                    meta[k][v] += 1
            picture = picture or inf.picture

        top = lambda d: max(d, key=d.get) if d else ""
        proj.title = top(album_votes)
        proj.artist = top(albumartist_votes) or top(artist_votes)
        proj.year = (top(meta["date"]) or "")[:4]
        proj.genre = top(meta["genre"])
        proj.label = top(meta["label"])
        proj.catalog = top(meta["catalog"])
        proj.mbid = top(meta["release_id"])
        proj.artist_mbid = top(meta["albumartist_id"])
        if meta["copyright"]:
            proj.credits.append(top(meta["copyright"]))

        # fill from cue sheet if tags were thin
        if cue:
            proj.title = proj.title or cue.get("title", "")
            proj.artist = proj.artist or cue.get("performer", "")

    proj.title = proj.title or f_album
    proj.artist = proj.artist or f_artist
    proj.year = proj.year or f_year

    # ---- order tracks, renumber blanks, strip redundant per-track artists
    proj.discs = [discs[k] for k in sorted(discs)] or [Disc()]
    for d in proj.discs:
        d.tracks.sort(key=lambda t: (t.number or 9999, t.source))
        for i, t in enumerate(d.tracks, 1):
            if not t.number:
                t.number = i
            if t.artist and proj.artist and t.artist.casefold() == proj.artist.casefold():
                t.artist = ""
    if len(proj.discs) > 1:
        sub_titles = {}
        for p in folder.iterdir():
            if p.is_dir() and _disc_number_from_dir(p.name):
                rest = re.sub(r"^\W*(?:cd|disc|disk)\s*[-_ ]?\d+\W*", "", p.name, flags=re.I)
                sub_titles[_disc_number_from_dir(p.name)] = rest.strip()
        for d in proj.discs:
            d.title = sub_titles.get(d.number, "")

    # ---- credits: album-wide if every track agrees, else per track
    _build_credits(proj, roles_per_track)

    # ---- text files with credits / notes
    for p in files:
        if p.suffix.lower() != ".txt":
            continue
        n = p.stem.lower()
        try:
            text = p.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if not text or len(text) > 8000:
            continue
        if "credit" in n:
            proj.credits += [ln.strip() for ln in text.splitlines() if ln.strip()]
        elif any(w in n for w in ("notes", "liner", "info", "readme", "about")):
            proj.notes = (proj.notes + "\n\n" + text).strip()

    # ---- artwork
    proj.images = find_images(folder, files)
    if not proj.images.front and picture:
        proj.images.front = _save_embedded(picture)
        warnings.append("Using cover art embedded in the audio files.")
    if not proj.images.front:
        warnings.append("No cover art found: the front cover will be text only.")

    # ---- sanity checks
    if not audio:
        warnings.append("No audio files found.")
    for d in proj.discs:
        total = d.total_seconds
        if total > CD_MINUTES * 60:
            warnings.append(f"Disc {d.number} runs {fmt_time(total)}, longer than an "
                            f"{CD_MINUTES}-minute CD-R. It will not fit on one disc.")
        elif total > 74 * 60:
            warnings.append(f"Disc {d.number} runs {fmt_time(total)}: needs an 80-minute blank.")
        if len(d.tracks) > 99:
            warnings.append(f"Disc {d.number} has {len(d.tracks)} tracks; Red Book CDs allow 99.")
    lossy = [p for p in audio if p.suffix.lower() in (".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wma", ".mpc")]
    if lossy and len(lossy) == len(audio):
        warnings.append("All audio is lossy (MP3/AAC/Ogg...); the burned CD will sound no better than the files.")
    return proj, warnings


def _build_credits(proj: Project, roles_per_track):
    if not roles_per_track:
        return
    n = len(roles_per_track)
    album_lines = []
    for role, label in ROLE_LABELS.items():
        sets = [tuple(dict.fromkeys(r.get(role, []))) for _, r in roles_per_track]
        non_empty = [s for s in sets if s]
        if not non_empty:
            continue
        if len(non_empty) == n and len(set(sets)) == 1:
            album_lines.append(f"{label} {_join(sets[0])}")
            continue
        if role == "performer":
            names = list(dict.fromkeys(x for s in sets for x in s))
            album_lines.append(f"{label}: {_join(names)}")
            continue
        # most tracks share one credit: state it once, note only the exceptions
        common = max(set(non_empty), key=non_empty.count)
        if n >= 3 and non_empty.count(common) >= 0.6 * n:
            album_lines.append(f"{label} {_join(common)}, except where noted")
        else:
            common = None
        for (t, _), s in zip(roles_per_track, sets):
            if s and s != common:
                line = f"{label} {_join(s)}"
                t.credits = f"{t.credits}; {line}" if t.credits else line
    proj.credits = album_lines + proj.credits


def _join(names) -> str:
    names = list(names)
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " & " + names[-1]
