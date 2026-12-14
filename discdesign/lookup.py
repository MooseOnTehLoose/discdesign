"""Look up credits, samples and an artist biography online.

  * MusicBrainz (musicbrainz.org, data CC0): the release or each recording, with
    its credits (producer, engineer, players, and the writers of the song) and
    "samples material" relationships.
  * Wikipedia, reached through the artist's MusicBrainz -> Wikidata link (so a
    namesake's article is never used): the opening section as a biography.
    Wikipedia text is CC BY-SA 4.0, so a source line is stored with it.

lookup() only reads; apply() merges what it found into the project, keeping
anything already there: a credit role that the tags or the user already give
(e.g. "Written by") is left alone, and an existing biography is kept unless asked.
Responses are cached for 30 days, and MusicBrainz is asked at most once a second,
as its rules require.
"""
from __future__ import annotations

import hashlib
import html
from html.parser import HTMLParser
import json
import os
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from dataclasses import dataclass, field

from . import __version__
from .analyze import CACHE_DIR, ROLE_LABELS, _build_credits
from .model import Project, Track

USER_AGENT = f"discdesign/{__version__} ( https://github.com/MooseOnTehLoose/discdesign )"
# DISCDESIGN_MUSICBRAINZ: another server, e.g. https://beta.musicbrainz.org/ws/2/
MB = os.environ.get("DISCDESIGN_MUSICBRAINZ", "https://musicbrainz.org/ws/2/")
CACHE = CACHE_DIR / "lookup"
CACHE_SECONDS = 30 * 86400
VARIOUS_ARTISTS = "89ad4ac3-39f7-470e-963a-56509c546377"
BIO_CHARS = 1200            # whole paragraphs of the article's intro, up to about this long
BIO_SHORT = 250             # a biography shorter than this gets the next sources' text added

# relationship includes: credits on the recording, on its work (the song) and samples
REC_INC = "artist-credits+artist-rels+recording-rels+release-rels+work-rels+work-level-rels"
REL_INC = ("recordings+artist-credits+artist-rels+recording-rels+release-rels+work-rels"
           "+recording-level-rels+work-level-rels+url-rels")

# MusicBrainz artist relationship type -> our credit role (analyze.ROLE_LABELS)
ARTIST_ROLES = {
    "producer": "producer", "engineer": "engineer", "audio": "engineer",
    "sound": "engineer", "recording": "engineer", "balance": "engineer",
    "mix": "mixer", "mix-DJ": "mixer", "mastering": "mastering", "remixer": "remixer",
    "arranger": "arranger", "instrument arranger": "arranger", "vocal arranger": "arranger",
    "orchestrator": "arranger", "conductor": "conductor", "programming": "programming",
    "instrument": "performer", "vocal": "performer", "performer": "performer",
    "performing orchestra": "performer",
    # on the song (work)
    "composer": "composer", "writer": "composer", "lyricist": "lyricist",
    "librettist": "lyricist",
}
# relationship attributes that say nothing about what was played
_SKIP_ATTRS = {"additional", "guest", "solo", "assistant", "associate", "co", "executive",
               "minor", "live", "partial", "instrumental", "bonus", "original", "translated",
               "task", "medley", "cover", "karaoke", "spoken vocals"}


class OnlineError(Exception):
    pass


# ---------------------------------------------------------------- HTTP

class Client:
    def __init__(self, progress=None):
        self._last_mb = 0.0
        self.progress = progress or (lambda frac, msg: None)

    def get(self, url: str, json_errors: bool = False, headers: dict | None = None,
            cache: bool = True):
        """GET JSON (cached). None for 404. With *json_errors*, an error status whose body
        is a JSON object is returned instead of raised (Last.fm's {"error": 10, ...})."""
        key = hashlib.sha1(url.encode()).hexdigest()
        path = CACHE / f"{key}.json"
        try:
            if cache and time.time() - path.stat().st_mtime < CACHE_SECONDS:
                return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        host = urllib.parse.urlsplit(url).hostname or url
        is_mb = host.endswith("musicbrainz.org")
        for attempt in range(5):
            if is_mb:
                wait = self._last_mb + 1.1 - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                                       "Accept": "application/json",
                                                       **(headers or {})})
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    data = json.load(r)
                break
            except urllib.error.HTTPError as e:
                if json_errors:
                    try:
                        body = json.loads(e.read().decode("utf-8", "replace"))
                    except ValueError:
                        body = None
                    if isinstance(body, dict):  # Discogs: {"message": ...} with the status
                        body.setdefault("error", e.code)
                        return body
                if e.code == 404:
                    return None
                if e.code in (429, 500, 502, 503, 504) and attempt < 4:
                    try:
                        delay = float(e.headers.get("Retry-After") or 0)
                    except ValueError:
                        delay = 0
                    time.sleep(min(max(delay, 2 ** attempt * 2), 30))
                    continue
                if e.code in (429, 503):
                    raise OnlineError(f"{host} is busy; try again in a few minutes") from None
                raise OnlineError(f"{host} answered {e.code} {e.reason}") from None
            except (urllib.error.URLError, OSError, ValueError) as e:
                reason = getattr(e, "reason", e)
                raise OnlineError(f"couldn't reach {host}: {reason}") from None
            finally:
                if is_mb:
                    self._last_mb = time.monotonic()
        if not cache or (isinstance(data, dict) and "error" in data and json_errors):
            return data  # a key check, or an error such as a bad key: ask again next time
        try:
            CACHE.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data), encoding="utf-8")
        except OSError:
            pass
        return data

    def mb(self, path: str, **params):
        params["fmt"] = "json"
        qs = "&".join(f"{k}={urllib.parse.quote(str(v), safe='+' if k == 'inc' else '')}"
                      for k, v in params.items())
        return self.get(MB + path + "?" + qs)


# ---------------------------------------------------------------- matching helpers

def _norm(s: str) -> str:
    """Compare titles loosely: no accents, case, punctuation, (Remastered), feat. ..."""
    raw = unicodedata.normalize("NFKC", s or "").casefold()
    t = unicodedata.normalize("NFKD", raw).encode("ascii", "ignore").decode()
    t = re.sub(r"\s[\(\[][^)\]]*[\)\]]", "", t)
    t = re.sub(r"\s(?:feat|ft|featuring)\b.*$", "", t)
    t = t.replace("&", "and")
    t = re.sub(r"[^a-z0-9]+", "", t)
    return t or re.sub(r"\W+", "", raw)


def _q(s: str) -> str:
    """A quoted Lucene phrase."""
    return '"' + re.sub(r'(["\\])', r"\\\1", s.strip()) + '"'


def _credit_name(ac) -> str:
    return "".join(c.get("name", "") + c.get("joinphrase", "") for c in ac or []).strip()


def _year(d: str) -> str:
    return (d or "")[:4]


# ---------------------------------------------------------------- results

@dataclass
class TrackFound:
    mbid: str = ""
    roles: dict[str, list[str]] = field(default_factory=dict)
    samples: list[str] = field(default_factory=list)
    artist_ids: list[tuple[str, str]] = field(default_factory=list)   # (id, name)


@dataclass
class Found:
    release_id: str = ""
    release_title: str = ""
    artist_id: str = ""
    artist_name: str = ""
    tracks: dict[int, TrackFound] = field(default_factory=dict)   # index in Project.all_tracks
    album_roles: dict[str, list[str]] = field(default_factory=dict)
    bio: str = ""
    bio_source: str = ""
    bandcamp_url: str = ""          # the album's Bandcamp page (else the artist's)
    notes: list[str] = field(default_factory=list)                # what happened, for the user


def _bandcamp(rels) -> str:
    """A Bandcamp page among MusicBrainz url relationships: an album page first."""
    urls = [(r.get("url") or {}).get("resource", "") for r in rels or [] if r.get("target-type") == "url"]
    urls = [u for u in urls if re.match(r"https?://[^/]*bandcamp\.com(/|$)", u)]
    return next((u for u in urls if "/album/" in u), urls[0] if urls else "")


# ---------------------------------------------------------------- relationships

def _add(roles: dict, role: str, name: str):
    lst = roles.setdefault(role, [])
    if name and name not in lst:
        lst.append(name)


def _artist_rels(rels, roles: dict, samples: list[str]):
    for rel in rels or []:
        if rel.get("target-type") != "artist":
            continue
        a = rel.get("artist") or {}
        name = rel.get("target-credit") or a.get("name") or ""
        typ = rel.get("type", "")
        attrs = [x for x in rel.get("attributes") or [] if x not in _SKIP_ATTRS]
        if typ == "samples from artist" and rel.get("direction") != "backward":
            samples.append(f"material by {name}")
            continue
        if typ == "producer" and "executive" in (rel.get("attributes") or []):
            continue
        role = ARTIST_ROLES.get(typ)
        if not role or not name:
            continue
        if typ in ("instrument", "vocal"):
            what = ", ".join(attrs) or ("vocals" if typ == "vocal" else "")
            name = f"{name} ({what})" if what else name
        _add(roles, role, name)


def _sample_text(cl: Client, rel) -> str:
    kind = rel.get("target-type")
    ent = rel.get(kind) or {}
    title = ent.get("title", "")
    artist = _credit_name(ent.get("artist-credit"))
    year = _year(ent.get("first-release-date") or ent.get("date") or "")
    if (not artist or not year) and ent.get("id"):
        full = cl.mb(f"{kind}/{ent['id']}", inc="artist-credits") or {}
        artist = artist or _credit_name(full.get("artist-credit"))
        year = year or _year(full.get("first-release-date") or full.get("date") or "")
        title = title or full.get("title", "")
    if not title:
        return ""
    text = f"“{title}”"
    if artist:
        text += f" by {artist}"
    if year:
        text += f" ({year})"
    return text


def _recording_found(cl: Client, rec: dict) -> TrackFound:
    tf = TrackFound(mbid=rec.get("id", ""))
    _artist_rels(rec.get("relations"), tf.roles, tf.samples)
    for rel in rec.get("relations") or []:
        kind = rel.get("target-type")
        if kind == "work" and rel.get("type") == "performance":
            _artist_rels((rel.get("work") or {}).get("relations"), tf.roles, tf.samples)
        elif (kind in ("recording", "release") and rel.get("type") == "samples material"
              and rel.get("direction") != "backward"):
            text = _sample_text(cl, rel)
            if text and text not in tf.samples:
                tf.samples.append(text)
    for c in rec.get("artist-credit") or []:
        a = c.get("artist") or {}
        if a.get("id"):
            tf.artist_ids.append((a["id"], a.get("name", "")))
    return tf


# ---------------------------------------------------------------- release / recordings

def _release_tracks(rel: dict) -> list[tuple[int, int, dict]]:
    out = []
    for m in rel.get("media") or []:
        for t in m.get("tracks") or []:
            out.append((m.get("position", 1), t.get("position", 0), t))
    return out


def _match_release(proj: Project, rel: dict) -> dict[int, dict]:
    """Project track index -> release track, by recording id, title, or position."""
    rtracks = _release_tracks(rel)
    used, out = set(), {}
    ours = proj.all_tracks
    by_rec = {(t.get("recording") or {}).get("id"): k for k, (_, _, t) in enumerate(rtracks)}
    for i, t in enumerate(ours):
        k = by_rec.get(t.mbid) if t.mbid else None
        if k is not None:
            out[i] = k
            used.add(k)
    for i, t in enumerate(ours):
        if i in out:
            continue
        want = _norm(t.title)
        hits = [k for k, (_, _, rt) in enumerate(rtracks)
                if k not in used and want and _norm(rt.get("title", "")) == want]
        if hits:
            # same title twice (a reprise, a remix): take the one nearest our position
            k = min(hits, key=lambda k: abs(k - i))
            out[i] = k
            used.add(k)
    if len(ours) == len(rtracks):  # untitled / differently titled: same position, similar length
        for i, t in enumerate(ours):
            if i in out or i in used:
                continue
            length = (rtracks[i][2].get("length") or 0) / 1000
            if not t.duration or not length or abs(length - t.duration) <= 4:
                out[i] = i
                used.add(i)
    return {i: rtracks[k][2] for i, k in out.items()}


def _find_release(cl: Client, proj: Project, found: Found):
    if proj.mbid:
        rel = cl.mb(f"release/{proj.mbid}", inc=REL_INC)
        if rel:
            return rel, _match_release(proj, rel)
        found.notes.append("The release id in the tags isn't on MusicBrainz any more; searching instead.")
    if not proj.title:
        return None, {}
    q = f"release:{_q(proj.title)}"
    if proj.artist:
        q += f" AND artistname:{_q(proj.artist)}"
    res = cl.mb("release", query=q, limit=15) or {}
    n = len(proj.all_tracks)
    cands = [r for r in res.get("releases") or [] if r.get("score", 0) >= 80]
    # the same track count first (it's usually the edition the files came from)
    cands.sort(key=lambda r: (r.get("track-count") != n, -r.get("score", 0)))
    best = (None, {})
    for r in cands[:3]:
        cl.progress(0.1, f"Checking release “{r.get('title', '')}”…")
        rel = cl.mb(f"release/{r['id']}", inc=REL_INC)
        if not rel:
            continue
        m = _match_release(proj, rel)
        if len(m) > len(best[1]):
            best = (rel, m)
        if n and len(m) == n:
            break
    if best[0] is not None and len(best[1]) >= max(1, 0.6 * n):
        return best
    return None, {}


def _find_recording(cl: Client, proj: Project, t: Track) -> dict | None:
    if t.mbid:
        rec = cl.mb(f"recording/{t.mbid}", inc=REC_INC)
        if rec:
            return rec
    artist = t.artist or proj.artist
    if not t.title or not artist:
        return None
    q = f"recording:{_q(t.title)} AND artistname:{_q(artist)}"
    if t.duration:
        ms = int(t.duration * 1000)
        q += f" AND dur:[{ms - 5000} TO {ms + 5000}]"
    res = cl.mb("recording", query=q, limit=10) or {}
    want = _norm(t.title)
    hits = [r for r in res.get("recordings") or []
            if r.get("score", 0) >= 85 and _norm(r.get("title", "")) == want]
    # the same song is usually entered many times (album, single, compilations) and
    # credits and samples are often linked to only one entry, usually the one on the
    # most releases: check the three on the most releases and keep the richest
    hits.sort(key=lambda r: -len(r.get("releases") or []))
    best, best_n = None, -1
    for h in hits[:3]:
        rec = cl.mb(f"recording/{h['id']}", inc=REC_INC)
        n = _richness(rec) if rec else -1
        if n > best_n:
            best, best_n = rec, n
    return best


def _richness(rec: dict) -> int:
    n = 0
    for rel in rec.get("relations") or []:
        if rel.get("type") == "samples material":
            n += 3
        elif rel.get("target-type") == "work":
            n += 1 + len((rel.get("work") or {}).get("relations") or [])
        else:
            n += 1
    return n


# ---------------------------------------------------------------- biography

def _clean_extract(text: str) -> str:
    text = re.sub(r"\(\s*[;,]?\s*\)", "", text)       # "( )" left by removed pronunciations
    text = re.sub(r"\(\s*[;,]\s*", "(", text)
    text = re.sub(r"[ \t]+([,.;])", r"\1", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    # a line break mid-sentence is left by removed markup, not a new paragraph
    paras: list[str] = []
    for ln in (x.strip() for x in text.split("\n")):
        if not ln:
            continue
        if paras and (not re.search(r"[.!?:;\"”’)\]]$", paras[-1]) or ln[0].islower()):
            paras[-1] += " " + ln
        else:
            paras.append(ln)
    out = []
    for p in paras:
        if out and len("\n".join(out + [p])) > BIO_CHARS:
            break
        out.append(p)
    return "\n".join(out)


def _enwiki_title(cl: Client, qid: str) -> str:
    """The English Wikipedia article of a Wikidata item, or ''."""
    if not re.fullmatch(r"Q\d+", qid or ""):
        return ""
    wd = cl.get("https://www.wikidata.org/w/api.php?" + urllib.parse.urlencode(
        {"action": "wbgetentities", "ids": qid, "props": "sitelinks",
         "sitefilter": "enwiki", "format": "json"})) or {}
    ent = (wd.get("entities") or {}).get(qid) or {}
    return ((ent.get("sitelinks") or {}).get("enwiki") or {}).get("title", "")


def _wikipedia_bio(cl: Client, art: dict, artist_id: str) -> tuple[str, str]:
    title, lang = "", "en"
    for rel in art.get("relations") or []:
        url = (rel.get("url") or {}).get("resource", "")
        if rel.get("type") == "wikidata" and not title:
            title = _enwiki_title(cl, url.rstrip("/").rsplit("/", 1)[-1])
        elif rel.get("type") == "wikipedia" and not title:
            m = re.match(r"https?://en\.wikipedia\.org/wiki/(.+)$", url)
            if m:
                title = urllib.parse.unquote(m.group(1)).replace("_", " ")
    if not title:
        # MusicBrainz has no link, but Wikidata may name this exact artist by its
        # MusicBrainz id (property P434): never a namesake, unlike a search by name
        res = cl.get("https://www.wikidata.org/w/api.php?" + urllib.parse.urlencode(
            {"action": "query", "list": "search", "srsearch": f"haswbstatement:P434={artist_id}",
             "srlimit": 2, "format": "json"})) or {}
        hits = (res.get("query") or {}).get("search") or []
        if len(hits) == 1:
            title = _enwiki_title(cl, hits[0].get("title", ""))
    if not title:
        return "", ""
    res = cl.get(f"https://{lang}.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
        {"action": "query", "prop": "extracts", "exintro": 1, "explaintext": 1,
         "redirects": 1, "titles": title, "format": "json", "formatversion": 2})) or {}
    pages = (res.get("query") or {}).get("pages") or []
    extract = pages[0].get("extract", "") if pages else ""
    title = pages[0].get("title", title) if pages else title
    if not extract:
        return "", ""
    return _clean_extract(extract), f"Biography: Wikipedia, “{title}” (CC BY-SA 4.0)"


LASTFM = "https://ws.audioscrobbler.com/2.0/"


def lastfm_call(cl: Client, key: str, cache: bool = True, **params) -> dict:
    """One Last.fm API call. Raises OnlineError for a rejected key or a Last.fm fault;
    returns {} when the artist isn't there."""
    params.update(api_key=key, format="json")
    data = cl.get(LASTFM + "?" + urllib.parse.urlencode(params), json_errors=True, cache=cache) or {}
    err = data.get("error")
    if err in (10, 26):
        raise OnlineError("Last.fm rejected the API key: check it in Preferences")
    if err == 29:
        raise OnlineError("Last.fm is limiting requests; try again in a minute")
    if err == 6:   # not found
        return {}
    if err:
        raise OnlineError(f"Last.fm: {data.get('message') or 'error ' + str(err)}")
    return data


def _strip_lastfm(text: str) -> str:
    text = re.sub(r"<a [^>]*>Read more on Last\.fm</a>\.?", "", text)
    text = re.sub(r"User-contributed text is available under the Creative Commons By-SA "
                  r"License; additional terms may apply\.?", "", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _lastfm_bio(cl: Client, art: dict, artist_id: str, key: str, notes: list[str]) -> tuple[str, str]:
    """This exact artist on Last.fm: through MusicBrainz's link to their Last.fm page, or
    their MusicBrainz id. Never by name alone (Last.fm pages are shared by namesakes)."""
    name = ""
    for rel in art.get("relations") or []:
        m = re.match(r"https?://(?:www\.)?last\.fm/(?:[a-z]{2}/)?music/([^/?#]+)/?$",
                     (rel.get("url") or {}).get("resource", ""), re.I)
        if rel.get("type") == "last.fm" and m:
            name = urllib.parse.unquote_plus(m.group(1))
            break
    data = lastfm_call(cl, key, method="artist.getinfo", artist=name, autocorrect=0) if name \
        else lastfm_call(cl, key, method="artist.getinfo", mbid=artist_id)
    a = data.get("artist") or {}
    bio = a.get("bio") or {}
    text = _strip_lastfm(bio.get("content") or "") or _strip_lastfm(bio.get("summary") or "")
    if not text:
        return "", ""
    if re.match(r"(There (are|is|were) (at least )?(multiple|several|more than one|\w+) artists?"
                r"|Multiple artists)", text, re.I):
        notes.append("Last.fm's biography describes several artists with this name: "
                     "trim it to the right one before printing.")
    return _clean_extract(text.replace("\n\n", "\n")), \
        f"Biography: Last.fm, “{a.get('name') or name}” (CC BY-SA)"


DISCOGS = "https://api.discogs.com/"
LIBREFM = "https://libre.fm/2.0/"


def discogs_call(cl: Client, token: str, path: str, cache: bool = True) -> dict:
    """One Discogs API call with a personal access token (sent in a header, never in
    the URL). Raises OnlineError for a rejected token; {} when not found."""
    data = cl.get(DISCOGS + path, json_errors=True,
                  headers={"Authorization": f"Discogs token={token}"}, cache=cache) or {}
    if "error" in data:
        msg = str(data.get("message", "")).lower()
        if data["error"] in (401, 403) or "authenticat" in msg or "invalid" in msg:
            raise OnlineError("Discogs rejected the token: check it in Preferences")
        if data["error"] == 429:
            raise OnlineError("Discogs is limiting requests; try again in a minute")
        return {}   # not found
    return data


def _strip_discogs(text: str) -> str:
    """Discogs profile markup: [a=Name] / [l=Label] / [url=..]text[/url] / [b] ..."""
    text = re.sub(r"\[url=[^\]]*\](.*?)\[/url\]", r"\1", text, flags=re.S)
    text = re.sub(r"\[[almr]=([^\]]+)\]", r"\1", text)
    text = re.sub(r"\[[almr]\d+\]", "", text)            # bare ids, which would need a lookup each
    text = re.sub(r"\[/?[biu]\]", "", text)
    text = re.sub(r"\r\n?", "\n", text)
    return re.sub(r"[ \t]{2,}", " ", text).strip()


def _discogs_bio(cl: Client, art: dict, token: str) -> tuple[str, str]:
    """This exact artist on Discogs, through MusicBrainz's link to their Discogs page."""
    for rel in art.get("relations") or []:
        m = re.search(r"discogs\.com/(?:[a-z]{2}/)?artist/(\d+)",
                      (rel.get("url") or {}).get("resource", ""))
        if rel.get("type") == "discogs" and m:
            data = discogs_call(cl, token, f"artists/{m.group(1)}")
            text = _strip_discogs(data.get("profile") or "")
            if text:
                return _clean_extract(text), f"Biography: Discogs, “{data.get('name', '')}”"
    return "", ""


def _librefm_bio(cl: Client, art: dict, artist_id: str) -> tuple[str, str]:
    """Libre.fm (a Last.fm-compatible service, no key). It names each artist's MusicBrainz
    id, which must be this artist's: a namesake's text is never used."""
    name = art.get("name") or ""
    if not name:
        return "", ""
    data = cl.get(LIBREFM + "?" + urllib.parse.urlencode(
        {"method": "artist.getinfo", "artist": name, "format": "json"}), json_errors=True) or {}
    a = data.get("artist") or {}
    if (a.get("mbid") or "").lower() != artist_id.lower():
        return "", ""
    bio = a.get("bio") or {}
    text = _strip_lastfm(bio.get("content") or "") or _strip_lastfm(bio.get("summary") or "")
    if not text:
        return "", ""
    return _clean_extract(text.replace("\n\n", "\n")), f"Biography: Libre.fm, “{a.get('name') or name}”"


def _bio(cl: Client, artist_id: str, sources: list[str], keys: dict[str, str],
         notes: list[str]) -> tuple[str, str]:
    """The biography, trying *sources* (settings.BIO_SOURCES keys) in order. The first one
    found is used; if it is only a line or two (Discogs often says just "From Morristown,
    New Jersey."), what the next sources say is added, longest first.
    *keys*: {"lastfm": api key, "discogs": token}; a source without its key is skipped."""
    art = cl.mb(f"artist/{artist_id}", inc="url-rels") or {}
    tried, need_key = [], []
    parts: list[tuple[str, str]] = []
    for src in sources:
        key = keys.get(src, "").strip()
        if src in ("lastfm", "discogs") and not key:
            need_key.append({"lastfm": "a Last.fm API key", "discogs": "a Discogs token"}[src])
            continue
        label = {"wikipedia": "Wikipedia", "lastfm": "Last.fm", "discogs": "Discogs",
                 "librefm": "Libre.fm"}.get(src)
        if not label:
            continue
        tried.append(label)
        try:
            if src == "wikipedia":
                bio, line = _wikipedia_bio(cl, art, artist_id)
            elif src == "lastfm":
                bio, line = _lastfm_bio(cl, art, artist_id, key, notes)
            elif src == "discogs":
                bio, line = _discogs_bio(cl, art, key)
            else:
                bio, line = _librefm_bio(cl, art, artist_id)
        except OnlineError as e:   # one source failing keeps the credits and the other sources
            notes.append(str(e) + ".")
            continue
        if bio and not any(_norm(bio) in _norm(b) or _norm(b) in _norm(bio) for b, _ in parts):
            parts.append((bio, line))
            if sum(len(b) for b, _ in parts) >= BIO_SHORT:
                break
    if parts:
        parts.sort(key=lambda p: -len(p[0]))
        return "\n".join(b for b, _ in parts), "; ".join(ln for _, ln in parts)
    msg = f"No biography for this artist on {' or '.join(tried)}." if tried else "No biography sources are on."
    if need_key:
        msg += f" Add {' or '.join(need_key)} in Preferences to try more sources."
    notes.append(msg)
    return "", ""


def _album_artist(cl: Client, proj: Project, found: Found, rel: dict | None) -> tuple[str, str]:
    if proj.artist_mbid:
        return proj.artist_mbid, proj.artist
    if rel:
        ac = rel.get("artist-credit") or []
        if len(ac) == 1 and (ac[0].get("artist") or {}).get("id") not in (None, VARIOUS_ARTISTS):
            return ac[0]["artist"]["id"], ac[0]["artist"].get("name", "")
    if not proj.artist or _norm(proj.artist) in ("variousartists", "various", "va"):
        return "", ""
    # the id the matched recordings credit under the album artist's name
    want = _norm(proj.artist)
    votes = Counter(aid for tf in found.tracks.values() for aid, name in tf.artist_ids
                    if _norm(name) == want)
    if votes:
        aid = votes.most_common(1)[0][0]
        return aid, proj.artist
    res = cl.mb("artist", query=f"artist:{_q(proj.artist)}", limit=5) or {}
    exact = [a for a in res.get("artists") or [] if _norm(a.get("name", "")) == want
             and a.get("score", 0) >= 90]
    if len(exact) == 1:
        return exact[0]["id"], exact[0].get("name", "")
    if len(exact) > 1:
        found.notes.append(f"Several artists on MusicBrainz are called “{proj.artist}”, "
                           "so no biography was fetched.")
    return "", ""


# ---------------------------------------------------------------- entry points

def lookup(proj: Project, bio: bool = True, progress=None,
           bio_sources: tuple[str, ...] = ("wikipedia", "librefm"),
           keys: dict[str, str] | None = None) -> Found:
    """Look *proj* up online. Raises OnlineError if a service can't be reached.
    *bio_sources*: settings.BIO_SOURCES keys in the order to try; *keys*: {"lastfm": ...,
    "discogs": ...}."""
    cl = Client(progress)
    found = Found()
    tracks = proj.all_tracks
    cl.progress(0.02, "Looking for the album on MusicBrainz…")
    rel, matched = _find_release(cl, proj, found)
    if rel:
        found.release_id = rel.get("id", "")
        found.release_title = rel.get("title", "")
        for i, rt in matched.items():
            found.tracks[i] = _recording_found(cl, rt.get("recording") or {})
        _artist_rels(rel.get("relations"), found.album_roles, [])
        found.bandcamp_url = _bandcamp(rel.get("relations"))
        found.notes.append(f"Matched the release “{found.release_title}” "
                           f"({len(matched)} of {len(tracks)} tracks).")
    missing = [i for i in range(len(tracks)) if i not in found.tracks]
    for n, i in enumerate(missing):
        t = tracks[i]
        cl.progress(0.15 + 0.7 * n / max(1, len(missing)), f"Looking up “{t.title}”…")
        rec = _find_recording(cl, proj, t)
        if rec:
            found.tracks[i] = _recording_found(cl, rec)
    if missing:
        got = sum(1 for i in missing if i in found.tracks)
        found.notes.append(f"Found {got} of {len(missing)} tracks one by one"
                           + (" (no matching release)." if not rel else "."))
    if found.tracks and not found.album_roles and not any(
            tf.roles or tf.samples for tf in found.tracks.values()):
        found.notes.append("MusicBrainz knows these recordings but has no credits or samples "
                           "entered for them yet.")
    if bio or not found.bandcamp_url:
        cl.progress(0.9, "Looking for an artist biography…" if bio else "Looking up the artist…")
        found.artist_id, found.artist_name = _album_artist(cl, proj, found, rel)
        if found.artist_id and not found.bandcamp_url:   # the artist's Bandcamp page, then
            found.bandcamp_url = _bandcamp((cl.mb(f"artist/{found.artist_id}", inc="url-rels")
                                            or {}).get("relations"))
        if bio and found.artist_id:
            found.bio, found.bio_source = _bio(cl, found.artist_id, list(bio_sources),
                                               keys or {}, found.notes)
    cl.progress(1.0, "")
    return found


def _labels_in(lines) -> set[str]:
    return {label for label in ROLE_LABELS.values()
            for ln in lines if ln.strip().startswith(label)}


def apply(proj: Project, found: Found, replace_bio: bool = False) -> list[str]:
    """Merge *found* into *proj*. Returns a short summary of what changed."""
    tracks = proj.all_tracks
    summary = []
    proj.mbid = proj.mbid or found.release_id
    proj.artist_mbid = proj.artist_mbid or found.artist_id
    if found.bandcamp_url and not proj.bandcamp_url:
        proj.bandcamp_url = found.bandcamp_url
        summary.append("Bandcamp page (QR code)")
    for i, tf in found.tracks.items():
        if i < len(tracks):
            tracks[i].mbid = tracks[i].mbid or tf.mbid

    # ---- credits: only roles that nothing in the project gives yet
    existing = _labels_in(proj.credits)
    for t in tracks:
        existing |= _labels_in(t.credits.split("; "))
    temp = [Track() for _ in tracks]
    per_track = []
    for i, tt in enumerate(temp):
        roles: dict[str, list[str]] = {}
        tf = found.tracks.get(i)
        for src in ((tf.roles if tf else {}), found.album_roles):
            for role, names in src.items():
                if ROLE_LABELS.get(role) in existing:
                    continue
                for nm in names:
                    _add(roles, role, nm)
        per_track.append((tt, roles))
    # "Method Man" next to "Method Man (vocals)": keep only the more specific credit
    detailed = {nm.split(" (", 1)[0] for _, r in per_track for nm in r.get("performer", []) if " (" in nm}
    for _, r in per_track:
        if "performer" in r:
            r["performer"] = [nm for nm in r["performer"] if " (" in nm or nm not in detailed]
    scratch = Project()
    _build_credits(scratch, per_track)
    new_album = [ln for ln in scratch.credits if ln not in proj.credits]
    if new_album:
        # after the role lines already there, before copyright and credits.txt text
        role_labels = tuple(ROLE_LABELS.values())
        at = max((k + 1 for k, ln in enumerate(proj.credits) if ln.startswith(role_labels)), default=0)
        proj.credits[at:at] = new_album
    n_track_lines = 0
    for t, tt in zip(tracks, temp):
        if tt.credits:
            have = [x for x in t.credits.split("; ") if x]
            add = [x for x in tt.credits.split("; ") if x not in have]
            t.credits = "; ".join(have + add)
            n_track_lines += len(add)
    if new_album or n_track_lines:
        n = len(new_album) + n_track_lines
        summary.append(f"{n} credit line{'s' if n != 1 else ''}")

    # ---- samples
    n_samples = 0
    for i, tf in found.tracks.items():
        if i < len(tracks) and tf.samples:
            t = tracks[i]
            t.samples = t.samples + [s for s in tf.samples if s not in t.samples]
            n_samples += 1
    if n_samples:
        summary.append(f"samples on {n_samples} track{'s' if n_samples != 1 else ''}")
    if new_album or n_track_lines or n_samples:
        _add_source(proj, "Credits: MusicBrainz")

    # ---- biography
    if found.bio and (replace_bio or not proj.bio.strip()):
        proj.bio = found.bio
        proj.sources = [s for s in proj.sources if not s.startswith("Biography:")]
        _add_source(proj, found.bio_source)
        summary.append("an artist biography")
    elif found.bio:
        found.notes.append("Kept the biography already in the project.")
    return summary


def _add_source(proj: Project, line: str):
    if line and line not in proj.sources:
        proj.sources.append(line)


# ---------------------------------------------------------------- WhoSampled (opened in a browser)
# WhoSampled has no public API and blocks scripts, so the app only opens its pages for
# the user to read; samples are then typed into each track's Samples field.
WHOSAMPLED = "https://www.whosampled.com/"


def _ws_slug(s: str) -> str:
    """WhoSampled's URL form: 'Smile for the Memory (One for 9th)' ->
    'Smile-for-the-Memory-(One-for-9th)'."""
    return urllib.parse.quote(re.sub(r"\s+", "-", s.strip()), safe="()-,!")


def whosampled_album_url(proj: Project) -> str:
    if proj.artist and proj.title:
        return f"{WHOSAMPLED}album/{_ws_slug(proj.artist)}/{_ws_slug(proj.title)}/"
    return whosampled_search_url(proj.artist, proj.title)


def whosampled_search_url(*words: str) -> str:
    q = " ".join(w.strip() for w in words if w and w.strip())
    return f"{WHOSAMPLED}search/?q={urllib.parse.quote_plus(q)}"


# What WhoSampled's album page holds, as copied (Ctrl+A, Ctrl+C) from a browser. The
# clipboard has it twice: as HTML, with every link, and as plain text:
#   Mood Provider (2019)                     <- the album (heading)
#   Flamingosis's Windwaker                  <- "Artist's Title" (ignored)
#   Windwaker                                <- the track, linked to /Flamingosis/Windwaker/
#   sampled                                  <- what follows: samples this track uses
#   Swingin' Spathiphyllums by Mort Garson (1976)   <- linked to /sample/689211/...
# Other headings ("was sampled in", "covered", "remixed" ...) list other songs, not samples.
_WS_SAMPLED = {"sampled", "contains samples of", "contains sample of", "samples"}
_WS_OTHER = {"was sampled in", "sampled in", "covered", "was covered in", "remixed", "was remixed in",
             "covers", "remixes", "contains interpolation of", "interpolated"}
_WS_SAMPLE_LINE = re.compile(r"^(?P<rest>.+?)\s*\((?P<year>\d{4})\)\s*$")
_WS_HEADING = re.compile(r"^(?P<title>.+?)\s*\((?P<year>\d{4})\)$")
_URL = r"(?:https?://|www\.|/)[^\s)>\]]*"
_WS_TRACK_HREF = re.compile(r"^/(?!sample/|album/|search/|cover/|remix/)([^/?#]+)/([^/?#]+)/$")
_WS_SAMPLE_HREF = re.compile(r"^/sample/(\d+)/")


@dataclass
class WSTrack:
    title: str
    url: str = ""                                                   # the track's WhoSampled page
    samples: list[tuple[str, str]] = field(default_factory=list)    # (text, sample page or "")


@dataclass
class WSPage:
    tracks: list[WSTrack] = field(default_factory=list)
    album: str = ""             # the album title in the page's heading
    artist_slug: str = ""       # WhoSampled's name for the artist in its links, e.g. "Flamingosis"

    @property
    def album_url(self) -> str:
        """The album's samples page: WhoSampled's address pattern, from the page's own names."""
        if self.album and self.artist_slug:
            return f"{WHOSAMPLED}album/{self.artist_slug}/{_ws_slug(self.album)}/"
        return ""


def _ws_path(href: str) -> str:
    """'https://www.whosampled.com/Flamingosis/Windwaker/' or a relative link -> its path."""
    parts = urllib.parse.urlsplit(href or "")
    if parts.netloc and not parts.netloc.endswith("whosampled.com"):
        return ""
    return parts.path if parts.path.startswith("/") else ""


def _ws_clean(line: str) -> str:
    """A copied line without the links some browsers and editors carry along:
    "[Windwaker](https://…)", "Windwaker <https://…>", "Windwaker (https://…)", bare URLs."""
    line = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", line)                 # markdown images
    line = re.sub(r"\[([^\]]*)\]\(\s*" + _URL + r"[^)]*\)", r"\1", line)  # markdown links
    line = re.sub(r"[<(]\s*(?:https?://|www\.)[^\s)>]*\s*[>)]", "", line)
    line = re.sub(r"(?:https?://|www\.)\S+", "", line)
    line = line.replace("[", "").replace("]", "") if re.fullmatch(r"\[[^\]]*\]", line.strip()) else line
    return re.sub(r"\s{2,}", " ", line).strip(" \t|*•-")


class _HTMLLines(HTMLParser):
    """HTML -> lines of text, each with the links in it (block elements end a line)."""
    BLOCK = {"p", "div", "li", "ul", "ol", "dl", "dt", "dd", "h1", "h2", "h3", "h4", "h5", "h6",
             "section", "header", "footer", "article", "aside", "nav", "table", "tr", "td", "th",
             "br", "hr", "main", "figure", "blockquote"}
    SKIP = {"script", "style", "svg", "noscript", "template", "head", "title"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lines: list[tuple[str, list[str]]] = []
        self._text, self._links, self._href, self._skip = [], [], [], 0

    def _flush(self):
        text = re.sub(r"\s+", " ", "".join(self._text)).strip()
        if text:
            self.lines.append((text, self._links))
        self._text, self._links = [], []

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip += 1
        elif tag in self.BLOCK:
            self._flush()
        elif tag == "a":
            self._href.append(dict(attrs).get("href") or "")

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self._skip = max(0, self._skip - 1)
        elif tag in self.BLOCK:
            self._flush()
        elif tag == "a" and self._href:
            self._href.pop()

    def handle_data(self, data):
        if self._skip:
            return
        self._text.append(data)
        if self._href and data.strip() and self._href[-1] not in self._links:
            self._links.append(self._href[-1])

    def close(self):
        super().close()
        self._flush()


def html_to_text(html: str) -> str:
    """The text of copied HTML, one block per line (what the paste window shows)."""
    hp = _HTMLLines()
    hp.feed(html)
    hp.close()
    return "\n".join(c for c in (_ws_clean(t) for t, _ in hp.lines) if c)


def decode_clipboard_html(data: bytes) -> str:
    """Clipboard HTML is UTF-8 from Chrome, often UTF-16 from Firefox."""
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", "replace")
    if b"\x00" in data[:200]:
        return data.decode("utf-16-le", "replace")
    return data.decode("utf-8", "replace")


def parse_whosampled(text: str = "", html: str = "") -> WSPage:
    """The samples on a copied WhoSampled album page: from its HTML when there is any
    (keeping the links), else from the plain text (links in it are dropped)."""
    if html.strip():
        hp = _HTMLLines()
        hp.feed(html)
        hp.close()
        lines = [(_ws_clean(t), links) for t, links in hp.lines]
    else:
        lines = [(_ws_clean(ln), []) for ln in text.splitlines()]
    lines = [(t, links) for t, links in lines if t]
    page = WSPage()
    artists: Counter = Counter()
    current, collecting = None, False
    for k, (ln, links) in enumerate(lines):
        low = ln.casefold().rstrip(":")
        if not page.album and not current:
            m = _WS_HEADING.match(ln)
            if m:
                page.album = m.group("title")
        if low in _WS_SAMPLED and k > 0:
            prev, prev_links = lines[k - 1]
            url = ""
            for href in prev_links:
                m = _WS_TRACK_HREF.match(_ws_path(href))
                if m:
                    url = WHOSAMPLED + _ws_path(href).lstrip("/")
                    artists[m.group(1)] += 1
                    break
            current = WSTrack(prev, url)
            page.tracks.append(current)
            collecting = True
            continue
        if low in _WS_OTHER:
            collecting = False
            continue
        m = _WS_SAMPLE_LINE.match(ln)
        if collecting and current and m and " by " in m.group("rest"):
            title, artist = m.group("rest").rsplit(" by ", 1)   # "Stand by Me by Ben E. King"
            url = next((WHOSAMPLED + _ws_path(h).lstrip("/") for h in links
                        if _WS_SAMPLE_HREF.match(_ws_path(h))), "")
            current.samples.append((f"“{title.strip()}” by {artist.strip()} ({m.group('year')})", url))
        elif collecting and current and current.samples:
            collecting = False   # the next track's lines start here
    page.tracks = [t for t in page.tracks if t.samples]
    if artists:
        page.artist_slug = artists.most_common(1)[0][0]
    return page


def _title_key(s: str) -> str:
    t = unicodedata.normalize("NFKD", (s or "").casefold()).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "", t.replace("&", "and"))


def _slug_title(url: str) -> str:
    """'https://www.whosampled.com/Flamingosis/Smile-for-the-Memory-(One-for-9th)/' ->
    'Smile for the Memory (One for 9th)'."""
    m = _WS_TRACK_HREF.match(_ws_path(url))
    return urllib.parse.unquote(m.group(2)).replace("-", " ") if m else ""


def sample_id(url: str) -> str:
    m = _WS_SAMPLE_HREF.match(_ws_path(url))
    return m.group(1) if m else ""


@dataclass
class SampleMatch:
    found: dict[int, list[tuple[str, str]]]    # track index in all_tracks -> [(text, url)]
    unmatched: list[str]                       # WhoSampled tracks that matched none of ours
    track_urls: dict[int, str]                 # track index -> its WhoSampled page
    other_artist: str = ""                     # the page is for another artist than the album's


def match_samples(proj: Project, page: WSPage) -> SampleMatch:
    """Pair the page's tracks with the project's: by title, then by the title in the
    track's WhoSampled address (both ignoring case and punctuation)."""
    tracks = proj.all_tracks
    exact = {_title_key(t.title): i for i, t in enumerate(tracks)}
    loose = {_norm(t.title): i for i, t in enumerate(tracks)}
    res = SampleMatch({}, [], {})
    for wt in page.tracks:
        i = None
        for name in (wt.title, _slug_title(wt.url)):
            if name and i is None:
                i = exact.get(_title_key(name), loose.get(_norm(name)))
        if i is None:
            res.unmatched.append(wt.title)
            continue
        res.found.setdefault(i, []).extend(wt.samples)
        if wt.url:
            res.track_urls[i] = wt.url
    slug = urllib.parse.unquote(page.artist_slug).replace("-", " ")
    if slug and proj.artist and _title_key(slug) != _title_key(proj.artist) \
            and _norm(slug) != _norm(proj.artist):
        res.other_artist = slug
    return res


def add_samples(proj: Project, match: SampleMatch, page: WSPage | None = None) -> int:
    """Add the matched samples to their tracks, skipping any already there (the same
    WhoSampled sample, or the same text). Stores the links, and the album's samples page
    for the QR code if the project has none. Returns how many samples were new."""
    tracks, n = proj.all_tracks, 0
    for i, samples in match.found.items():
        t = tracks[i]
        have_text = {_title_key(s) for s in t.samples}
        have_ids = {sample_id(u) for u in t.sample_urls.values()} - {""}
        for text, url in samples:
            sid = sample_id(url)
            if (sid and sid in have_ids) or _title_key(text) in have_text:
                if url and text in t.samples and not t.sample_urls.get(text):
                    t.sample_urls[text] = url       # an earlier plain-text paste: add the link
                continue
            t.samples.append(text)
            if url:
                t.sample_urls[text] = url
                have_ids.add(sid)
            have_text.add(_title_key(text))
            n += 1
    for i, url in match.track_urls.items():
        tracks[i].whosampled_url = tracks[i].whosampled_url or url
    if page is not None and page.album_url and not proj.samples_url:
        proj.samples_url = page.album_url
    return n
