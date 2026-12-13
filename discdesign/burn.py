"""Burn an imported album to an audio CD.

The album's own audio files are decoded with GStreamer (FLAC, MP3, Ogg, Opus,
ALAC, AAC, WAV: whatever the installed plugins handle) to 44.1 kHz, 16-bit
stereo, joined into one continuous image, and written disc-at-once by cdrdao,
with CD-TEXT so players show the album and track titles.

Tracks run straight into each other as in the files (gapless), or with a
2-second pause between them. Track boundaries fall on CD frames (1/75 s): with
the audio in one image, moving a boundary by a few milliseconds changes only
where a player's track display ticks over, never the sound.
"""
from __future__ import annotations

import os
import re
import shutil
import struct
import subprocess
import tempfile
import threading
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .model import Disc, Project, Track

RATE = 44100
FRAME = 588                 # samples per CD frame (1/75 s); 2352 bytes
BYTES = 4                   # 16-bit stereo
CD_74 = 74 * 60
CD_80 = 79 * 60 + 57        # what an 80-minute CD-R actually holds
MAX_TRACKS = 99


class BurnError(RuntimeError):
    pass


# ------------------------------------------------------------------ the plan
@dataclass
class PlanTrack:
    number: int
    title: str
    performer: str
    path: Path
    start: float              # seconds into the file (cue sheets), else 0
    length: float | None      # seconds to take (cue sheets), None = the whole file


@dataclass
class Plan:
    title: str
    performer: str
    tracks: list[PlanTrack] = field(default_factory=list)
    seconds: float = 0.0
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _resolve(proj: Project, t: Track) -> Path | None:
    if not t.source:
        return None
    p = Path(t.source).expanduser()
    if not p.is_absolute() and proj.source_folder:
        p = Path(proj.source_folder).expanduser() / p
    return p


def plan_disc(proj: Project, disc_index: int = 0) -> Plan:
    """What would go on the CD for one disc of the album, and anything that
    stops it from being burned."""
    if not 0 <= disc_index < len(proj.discs):
        raise BurnError(f"the album has {len(proj.discs)} disc(s)")
    disc: Disc = proj.discs[disc_index]
    title = proj.title + (f" (Disc {disc.number})" if proj.multi_disc else "")
    plan = Plan(title=title, performer=proj.artist)
    if not disc.tracks:
        plan.problems.append("This disc has no tracks.")
    for t in disc.tracks:
        p = _resolve(proj, t)
        if p is None:
            plan.problems.append(f"Track {t.number} ({t.title}) has no audio file: "
                                 "only albums imported from a folder can be burned.")
            continue
        if not p.exists():
            plan.problems.append(f"Track {t.number}: {p} is missing.")
        cue = t.start > 0 or (t.duration > 0 and _shared(disc, t))
        plan.tracks.append(PlanTrack(t.number, t.title, t.artist or proj.artist, p,
                                     t.start if cue else 0.0, t.duration if cue else None))
        plan.seconds += t.duration
    if len(plan.tracks) > MAX_TRACKS:
        plan.problems.append(f"An audio CD holds at most {MAX_TRACKS} tracks.")
    if plan.seconds > CD_80:
        plan.problems.append(f"{_mmss(plan.seconds)} is longer than an 80-minute CD-R holds (79:57).")
    elif plan.seconds > CD_74:
        plan.warnings.append(f"{_mmss(plan.seconds)} needs an 80-minute CD-R.")
    return plan


def _shared(disc: Disc, t: Track) -> bool:
    """Whether the track's file holds other tracks too (an image + cue sheet)."""
    return sum(1 for x in disc.tracks if x.source == t.source) > 1


def _mmss(s: float) -> str:
    s = int(round(s))
    return f"{s // 60}:{s % 60:02d}"


# ------------------------------------------------------------------ decoding
def _decode(path: Path, out, cancel: threading.Event) -> int:
    """Decode a file to raw S16LE 44.1 kHz stereo, written to `out`.
    Returns the number of bytes written."""
    import gi
    gi.require_version("Gst", "1.0")
    from gi.repository import Gst
    if not Gst.is_initialized():
        Gst.init(None)
    pipe = Gst.parse_launch(
        "filesrc name=src ! decodebin ! audioconvert dithering=tpdf ! audioresample quality=10 ! "
        "audio/x-raw,format=S16LE,rate=44100,channels=2,layout=interleaved ! "
        "appsink name=sink sync=false emit-signals=false max-buffers=64")
    pipe.get_by_name("src").set_property("location", str(path))
    sink = pipe.get_by_name("sink")
    pipe.set_state(Gst.State.PLAYING)
    bus = pipe.get_bus()
    written = 0
    try:
        while True:
            if cancel.is_set():
                raise BurnError("cancelled")
            sample = sink.emit("try-pull-sample", Gst.SECOND // 2)
            if sample is not None:
                buf = sample.get_buffer()
                data = buf.extract_dup(0, buf.get_size())
                out.write(data)
                written += len(data)
                continue
            msg = bus.pop_filtered(Gst.MessageType.ERROR | Gst.MessageType.EOS)
            if msg is not None:
                if msg.type == Gst.MessageType.ERROR:
                    err, _dbg = msg.parse_error()
                    raise BurnError(f"couldn't decode {path.name}: {err.message}")
                break
            if sink.get_property("eos"):
                break
    finally:
        pipe.set_state(Gst.State.NULL)
    return written


def build_image(plan: Plan, workdir: Path, progress: Callable[[float, str], None] | None = None,
                cancel: threading.Event | None = None) -> tuple[Path, list[int]]:
    """Decode every track into one WAV file. Returns it and each track's start,
    in CD frames, with the image padded to a whole frame."""
    cancel = cancel or threading.Event()
    progress = progress or (lambda f, s: None)
    wav = workdir / "disc.wav"
    starts: list[int] = []
    decoded: dict[Path, Path] = {}          # cue sheets: decode each image file once
    pos = 0                                 # samples written so far
    with open(wav, "wb") as out:
        out.write(b"\0" * 44)
        for i, t in enumerate(plan.tracks):
            progress(i / len(plan.tracks), f"Preparing track {i + 1} of {len(plan.tracks)}: {t.title}")
            starts.append(int(round(pos / FRAME)))
            if t.length is None:
                n = _decode(t.path, out, cancel)
            else:
                raw = decoded.get(t.path)
                if raw is None:
                    raw = decoded[t.path] = workdir / f"src{len(decoded)}.raw"
                    with open(raw, "wb") as r:
                        _decode(t.path, r, cancel)
                a = int(round(t.start * 75)) * FRAME * BYTES
                size = raw.stat().st_size
                b = size if _last_in_file(plan, i) else min(size, a + int(round(t.length * 75)) * FRAME * BYTES)
                n = _copy(raw, out, a, b)
            if n % BYTES:
                raise BurnError(f"{t.path.name} decoded to a partial sample")
            pos += n // BYTES
        pad = (-pos) % FRAME
        out.write(b"\0" * pad * BYTES)
        pos += pad
        data = pos * BYTES
        out.seek(0)
        out.write(b"RIFF" + struct.pack("<I", 36 + data) + b"WAVEfmt " +
                  struct.pack("<IHHIIHH", 16, 1, 2, RATE, RATE * BYTES, BYTES, 16) +
                  b"data" + struct.pack("<I", data))
    for raw in decoded.values():
        raw.unlink(missing_ok=True)
    starts.append(pos // FRAME)             # end of the last track
    progress(1.0, "Prepared the audio")
    return wav, starts


def _last_in_file(plan: Plan, i: int) -> bool:
    return i + 1 >= len(plan.tracks) or plan.tracks[i + 1].path != plan.tracks[i].path


def _copy(src: Path, out, a: int, b: int) -> int:
    n = 0
    with open(src, "rb") as f:
        f.seek(a)
        while a + n < b:
            chunk = f.read(min(1 << 20, b - a - n))
            if not chunk:
                break
            out.write(chunk)
            n += len(chunk)
    return n


# ------------------------------------------------------------------ TOC
def _text(s: str) -> str:
    """CD-TEXT is 8-bit: transliterate to plain ASCII, and quote for the TOC."""
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(ch for ch in s if ord(ch) < 128 and (ch.isprintable() or ch == " "))
    return s.replace("\\", "\\\\").replace('"', '\\"')[:160]


def _msf(frames: int) -> str:
    return f"{frames // 4500}:{frames // 75 % 60:02d}:{frames % 75:02d}"


def write_toc(plan: Plan, wav: Path, starts: list[int], gap: float = 0.0, cd_text: bool = True) -> str:
    lines = ["CD_DA", ""]
    if cd_text:
        lines += ["CD_TEXT {", "  LANGUAGE_MAP { 0 : EN }",
                  f'  LANGUAGE 0 {{ TITLE "{_text(plan.title)}" PERFORMER "{_text(plan.performer)}" }}',
                  "}", ""]
    for i, t in enumerate(plan.tracks):
        lines.append("TRACK AUDIO")
        if cd_text:
            lines.append(f'CD_TEXT {{ LANGUAGE 0 {{ TITLE "{_text(t.title)}" PERFORMER "{_text(t.performer)}" }} }}')
        if i and gap > 0:
            lines.append(f"PREGAP {_msf(int(round(gap * 75)))}")
        lines.append(f'FILE "{wav}" {_msf(starts[i])} {_msf(starts[i + 1] - starts[i])}')
        lines.append("")
    return "\n".join(lines)


# ------------------------------------------------------------------ the drive
@dataclass
class Drive:
    device: str
    name: str


def cdrdao() -> str:
    exe = shutil.which("cdrdao")
    if not exe:
        raise BurnError("cdrdao isn't installed (e.g. sudo apt install cdrdao)")
    return exe


def find_drives() -> list[Drive]:
    """CD writers cdrdao can see."""
    res = subprocess.run([cdrdao(), "scanbus"], capture_output=True, text=True, timeout=60)
    out = []
    for line in (res.stdout + res.stderr).splitlines():
        m = re.match(r"\s*(/dev/\S+)\s*:\s*(.+)", line)
        if m:
            name = re.sub(r"\s*,\s*", " ", m.group(2)).strip()
            name = re.sub(r"\s+\S+$", "", name) if re.search(r"\d+\.\d+$", name) else name
            out.append(Drive(m.group(1), re.sub(r"\s+", " ", name)))
    return out


@dataclass
class DiscStatus:
    present: bool
    blank: bool = False
    rewritable: bool = False
    capacity: float = 0.0     # seconds
    text: str = ""


def disc_status(device: str) -> DiscStatus:
    res = subprocess.run([cdrdao(), "disk-info", "--device", device], capture_output=True, text=True, timeout=60)
    text = res.stdout + res.stderr
    info = dict((k.strip(), v.strip()) for k, v in re.findall(r"^([A-Za-z][\w -]+?)\s*:\s*(.*)$", text, re.M))
    if "CD-R empty" not in info:
        return DiscStatus(False, text="No disc, or not a writable CD")
    cap = 0.0
    m = re.match(r"(\d+):(\d+):(\d+)", info.get("Total Capacity", ""))
    if m:
        cap = int(m.group(1)) * 60 + int(m.group(2)) + int(m.group(3)) / 75
    blank = info.get("CD-R empty", "").lower() == "yes"
    rw = info.get("CD-RW", "").lower() == "yes"
    kind = "CD-RW" if rw else "CD-R"
    desc = (f"Blank {kind}, {_mmss(cap)}" if blank else
            f"{kind} isn't blank (just ran a simulation? Take the disc out and put it back)")
    return DiscStatus(True, blank, rw, cap, desc)


# ------------------------------------------------------------------ burning
@dataclass
class BurnSettings:
    device: str = "/dev/sr0"
    speed: int = 0            # 0 = the drive's choice
    gap: float = 0.0          # seconds of silence between tracks (0 = as the files are)
    cd_text: bool = True
    simulate: bool = False    # laser off: checks the whole run without writing
    eject: bool = True


def burn(plan: Plan, st: BurnSettings, progress: Callable[[float, str], None] | None = None,
         cancel: threading.Event | None = None, workdir: Path | None = None, log=None) -> None:
    """Decode the album and write it. progress(fraction, message) is called
    from this thread. Raises BurnError."""
    if plan.problems:
        raise BurnError(plan.problems[0])
    progress = progress or (lambda f, s: None)
    cancel = cancel or threading.Event()
    exe = cdrdao()
    base = workdir or Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    base.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="discdesign-burn-", dir=base))
    try:
        wav, starts = build_image(plan, tmp, lambda f, s: progress(0.25 * f, s), cancel)
        toc = tmp / "disc.toc"
        toc.write_text(write_toc(plan, wav, starts, st.gap, st.cd_text), encoding="ascii")
        if log:
            log(toc.read_text())
        cmd = [exe, "write", "--device", st.device, "-n"]
        if st.speed:
            cmd += ["--speed", str(st.speed)]
        if st.simulate:
            cmd.append("--simulate")
        if st.eject:
            cmd.append("--eject")
        cmd.append(str(toc))
        what = "Simulating" if st.simulate else "Writing"
        progress(0.25, "Starting the drive")
        # stdin closed: when cdrdao asks for Return (e.g. "Disk seems to be written - hit
        # return to reload disk" after a simulation) it reloads and carries on
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        tail: list[str] = []
        buf = b""
        while True:
            if cancel.is_set() and proc.poll() is None:
                proc.terminate()
            chunk = proc.stdout.read1(4096) if hasattr(proc.stdout, "read1") else proc.stdout.read(256)
            if not chunk:
                break
            buf += chunk
            parts = re.split(rb"[\r\n]", buf)
            buf = parts.pop()
            for raw in parts:
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                if log:
                    log(line)
                tail = (tail + [line])[-8:]
                m = re.search(r"Wrote (\d+) of (\d+) MB", line)
                if m and int(m.group(2)):
                    progress(0.25 + 0.73 * int(m.group(1)) / int(m.group(2)),
                             f"{what}: {m.group(1)} of {m.group(2)} MB")
                elif "lead-in" in line.lower():
                    progress(0.25, f"{what} the lead-in")
                elif "lead-out" in line.lower():
                    progress(0.98, f"{what} the lead-out")
                elif "Flushing cache" in line:
                    progress(0.98, "Finishing the disc")
        rc = proc.wait()
        if cancel.is_set():
            raise BurnError("cancelled" + ("" if st.simulate else ": the disc is probably unusable now"))
        if rc != 0:
            why = next((l for l in reversed(tail) if "ERROR" in l or "error" in l), tail[-1] if tail else "")
            raise BurnError(f"cdrdao failed: {why}")
        progress(1.0, "Simulation finished" if st.simulate else "Disc finished")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
