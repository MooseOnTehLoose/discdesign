"""A small IPP client for the local CUPS server: list the printers and send PDF jobs to a
chosen one, without a print dialog (the Flatpak has no CUPS tools; it talks to the
host's CUPS socket, --socket=cups).

Only what Disc Design needs: CUPS-Get-Printers, Validate-Job and Print-Job, with job
options given as IPP attributes (e.g. sides) or PPD options (e.g. InputSlot=Disc); and
holding a job in the queue (job-hold-until=indefinite) until Release-Job, for turning a
sheet over by hand on a printer that can't print both sides.
"""
from __future__ import annotations

import http.client
import os
import re
import socket
import struct
import urllib.parse
from dataclasses import dataclass, field

# operations
PRINT_JOB, VALIDATE_JOB, CANCEL_JOB, GET_JOB_ATTRIBUTES = 0x0002, 0x0004, 0x0008, 0x0009
GET_PRINTER_ATTRIBUTES, RELEASE_JOB, CUPS_GET_DEFAULT, CUPS_GET_PRINTERS = 0x000B, 0x000D, 0x4001, 0x4002
# job-state
JOB_PENDING, JOB_HELD, JOB_PROCESSING, JOB_STOPPED, JOB_CANCELED, JOB_ABORTED, JOB_COMPLETED = range(3, 10)
# delimiter tags
OP_GROUP, JOB_GROUP, END, PRINTER_GROUP = 0x01, 0x02, 0x03, 0x04
# value tags
INTEGER, BOOLEAN, ENUM = 0x21, 0x22, 0x23
TEXT, NAME, KEYWORD, URI, CHARSET, LANGUAGE, MIME = 0x41, 0x42, 0x44, 0x45, 0x47, 0x48, 0x49

# IPP attributes (job-template) that are sent as keywords; other options are PPD options
_KEYWORD_OPTS = {"sides", "media", "print-scaling", "print-color-mode", "print-quality",
                 "orientation-requested", "output-bin", "media-source", "media-type", "job-hold-until"}


class IPPError(Exception):
    pass


@dataclass
class Printer:
    name: str
    info: str = ""                 # the description shown in the desktop's printer settings
    model: str = ""
    state: int = 3                 # 3 idle, 4 printing, 5 stopped
    accepting: bool = True
    sides: list[str] = field(default_factory=list)

    @property
    def duplex(self) -> bool:
        """The printer prints both sides by itself."""
        return any(s.startswith("two-sided") for s in self.sides)

    @property
    def label(self) -> str:
        return self.info or self.name.replace("_", " ")


# ---------------------------------------------------------------- connection

class _UnixHTTP(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float):
        super().__init__("localhost", timeout=timeout)
        self._path = path

    def connect(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        s.connect(self._path)
        self.sock = s


def _connection(timeout: float):
    """The CUPS server: $CUPS_SERVER (a socket path or host[:port]), else the standard
    socket, else localhost:631."""
    server = os.environ.get("CUPS_SERVER", "")
    if server.startswith("/"):
        return _UnixHTTP(server, timeout)
    if server:
        host, _, port = server.partition(":")
        return http.client.HTTPConnection(host, int(port or 631), timeout=timeout)
    for path in ("/run/cups/cups.sock", "/var/run/cups/cups.sock"):
        if os.path.exists(path):
            return _UnixHTTP(path, timeout)
    return http.client.HTTPConnection("localhost", 631, timeout=timeout)


# ---------------------------------------------------------------- encoding

def _attr(tag: int, name: str, values) -> bytes:
    values = values if isinstance(values, (list, tuple)) else [values]
    out = b""
    for i, v in enumerate(values):
        if tag in (INTEGER, ENUM):
            data = struct.pack(">i", int(v))
        elif tag == BOOLEAN:
            data = b"\x01" if v else b"\x00"
        else:
            data = str(v).encode("utf-8")
        nm = name.encode() if i == 0 else b""
        out += struct.pack(">BH", tag, len(nm)) + nm + struct.pack(">H", len(data)) + data
    return out


def _request(op: int, op_attrs: list, job_attrs: list | None = None, req_id: int = 1) -> bytes:
    body = struct.pack(">BBHi", 2, 0, op, req_id) + bytes([OP_GROUP])
    body += _attr(CHARSET, "attributes-charset", "utf-8")
    body += _attr(LANGUAGE, "attributes-natural-language", "en")
    for a in op_attrs:
        body += _attr(*a)
    if job_attrs:
        body += bytes([JOB_GROUP])
        for a in job_attrs:
            body += _attr(*a)
    return body + bytes([END])


def _parse(data: bytes) -> tuple[int, list[tuple[int, dict]]]:
    """(status, [(group tag, {name: [values]})])."""
    if len(data) < 8:
        raise IPPError("CUPS sent an empty reply")
    status = struct.unpack(">H", data[2:4])[0]
    groups: list[tuple[int, dict]] = []
    i, cur, last = 8, None, None
    while i < len(data):
        tag = data[i]
        i += 1
        if tag == END:
            break
        if tag < 0x10:                        # a new group
            cur = {}
            groups.append((tag, cur))
            continue
        nlen = struct.unpack(">H", data[i:i + 2])[0]
        name = data[i + 2:i + 2 + nlen].decode("utf-8", "replace")
        i += 2 + nlen
        vlen = struct.unpack(">H", data[i:i + 2])[0]
        raw = data[i + 2:i + 2 + vlen]
        i += 2 + vlen
        if tag in (INTEGER, ENUM) and vlen == 4:
            val = struct.unpack(">i", raw)[0]
        elif tag == BOOLEAN:
            val = raw == b"\x01"
        else:
            val = raw.decode("utf-8", "replace")
        if name:
            last = name
        if cur is not None and last:
            cur.setdefault(last, []).append(val)
    return status, groups


def _send(path: str, body: bytes, timeout: float = 10.0) -> tuple[int, list]:
    try:
        conn = _connection(timeout)
        conn.request("POST", path, body, {"Content-Type": "application/ipp"})
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
    except OSError as e:
        raise IPPError(f"Can't reach the printing service (CUPS): {e}") from e
    if resp.status != 200:
        raise IPPError(f"CUPS answered {resp.status} {resp.reason}")
    return _parse(data)


def paper_choices(printer: str, timeout: float = 5.0) -> dict[str, list[tuple[str, str]]]:
    """What the printer can be told about its paper, from its CUPS description (PPD):
    {"MediaType": [(choice, name)], "InputSlot": [...]}, without the disc tray."""
    try:
        conn = _connection(timeout)
        conn.request("GET", f"/printers/{urllib.parse.quote(printer)}.ppd")
        resp = conn.getresponse()
        text = resp.read().decode("utf-8", "replace") if resp.status == 200 else ""
        conn.close()
    except (OSError, http.client.HTTPException):
        text = ""
    return _paper_choices(text)


def _paper_choices(ppd: str) -> dict[str, list[tuple[str, str]]]:
    out: dict[str, dict[str, str]] = {"MediaType": {}, "InputSlot": {}}
    for lang, option, choice, name in re.findall(
            r"^\*(en(?:_US)?\.)?(MediaType|InputSlot) ([^\s/:]+)(?:/([^:\n]*))?:", ppd, re.M):
        if choice != "Disc" and (lang or choice not in out[option]):
            out[option][choice] = name.strip() or choice
    return {k: list(v.items()) for k, v in out.items()}


def _user() -> str:
    try:
        import getpass
        return getpass.getuser()
    except Exception:
        return "discdesign"


# ---------------------------------------------------------------- API

def printers(timeout: float = 5.0) -> list[Printer]:
    """The printers CUPS knows, sorted by name. Raises IPPError if CUPS can't be reached."""
    want = ["printer-name", "printer-info", "printer-make-and-model", "printer-state",
            "printer-is-accepting-jobs", "sides-supported"]
    status, groups = _send("/", _request(CUPS_GET_PRINTERS, [(KEYWORD, "requested-attributes", want)]),
                           timeout)
    if status >= 0x0400 and status != 0x0406:   # 0x0406: no printers
        raise IPPError(f"CUPS refused to list the printers (status {status:#06x})")
    out = []
    for tag, g in groups:
        if tag != PRINTER_GROUP or "printer-name" not in g:
            continue
        out.append(Printer(name=g["printer-name"][0], info=(g.get("printer-info") or [""])[0],
                           model=(g.get("printer-make-and-model") or [""])[0],
                           state=(g.get("printer-state") or [3])[0],
                           accepting=(g.get("printer-is-accepting-jobs") or [True])[0],
                           sides=g.get("sides-supported") or []))
    return sorted(out, key=lambda p: p.name.casefold())


def _job_attrs(options: dict) -> list:
    attrs = []
    for k, v in options.items():
        if k == "copies":
            attrs.append((INTEGER, k, int(v)))
        elif k in _KEYWORD_OPTS:
            attrs.append((KEYWORD, k, v))
        elif isinstance(v, bool):
            attrs.append((BOOLEAN, k, v))
        else:                                  # a PPD option, e.g. InputSlot=Disc
            attrs.append((NAME, k, str(v)))
    return attrs


def _job(op: int, printer: str, title: str, options: dict, document: bytes = b"") -> tuple[int, list]:
    path = f"/printers/{printer}"
    op_attrs = [(URI, "printer-uri", f"ipp://localhost{path}"),
                (NAME, "requesting-user-name", _user()),
                (NAME, "job-name", title[:200] or "Disc Design"),
                (MIME, "document-format", "application/pdf")]
    return _send(path, _request(op, op_attrs, _job_attrs(options)) + document, timeout=60.0)


def _check(status: int, groups: list, what: str):
    if status < 0x0100:
        return
    msg = next((g.get("status-message", [""])[0] for _, g in groups if g.get("status-message")), "")
    raise IPPError(f"{what}: {msg or f'status {status:#06x}'}")


def validate(printer: str, options: dict, title: str = "Disc Design") -> None:
    """Ask CUPS whether it would take this job (nothing prints). Raises IPPError if not."""
    _check(*_job(VALIDATE_JOB, printer, title, options), f"{printer} won't take the job")


def print_pdf(printer: str, pdf: bytes, title: str, options: dict) -> int:
    """Send a PDF to *printer*, at actual size unless the options say otherwise.
    Returns the job id."""
    opts = {"print-scaling": "none", "fit-to-page": False}
    opts.update(options)
    status, groups = _job(PRINT_JOB, printer, title, opts, pdf)
    _check(status, groups, f"{printer} didn't take the job")
    return next((g["job-id"][0] for _, g in groups if "job-id" in g), 0)


def default_printer(timeout: float = 5.0) -> str:
    """The name of CUPS's default printer, or "" if there is none."""
    status, groups = _send("/", _request(CUPS_GET_DEFAULT, [(KEYWORD, "requested-attributes", ["printer-name"])]),
                           timeout)
    return next((g["printer-name"][0] for tag, g in groups if tag == PRINTER_GROUP and "printer-name" in g), "")


def _job_op(op: int, job_id: int, what: str, attrs: list | None = None) -> list:
    op_attrs = [(URI, "job-uri", f"ipp://localhost/jobs/{job_id}"),
                (NAME, "requesting-user-name", _user())] + (attrs or [])
    status, groups = _send("/jobs", _request(op, op_attrs))
    _check(status, groups, what)
    return groups


def release_job(job_id: int) -> None:
    """Let a job sent held (job-hold-until=indefinite) print."""
    _job_op(RELEASE_JOB, job_id, f"Couldn't release job {job_id}")


def cancel_job(job_id: int) -> None:
    _job_op(CANCEL_JOB, job_id, f"Couldn't cancel job {job_id}")


def job_state(job_id: int) -> int:
    """The job's IPP job-state (JOB_PENDING … JOB_COMPLETED)."""
    groups = _job_op(GET_JOB_ATTRIBUTES, job_id, f"Couldn't read job {job_id}",
                     [(KEYWORD, "requested-attributes", ["job-state"])])
    return next((g["job-state"][0] for _, g in groups if "job-state" in g), JOB_PENDING)
