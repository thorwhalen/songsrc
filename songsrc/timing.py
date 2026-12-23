"""Timestamped lyrics for song segmentation.

To play the *right slice of audio* for a lyric, we need to know **when** each
lyric line occurs in the recording. Two levels of precision:

- **Line-level** (this module): fetched for free from `LRCLIB
  <https://lrclib.net>`_, which serves crowd-synced ``.lrc`` lyrics (a
  ``[mm:ss.xx] text`` per line). No audio and no API key required.
- **Word-level** (later, see the ``audio`` module + issue #4): forced alignment
  (aeneas / WhisperX / MFA) run against a local audio file you own.

:func:`fetch_synced_lyrics` returns a raw LRCLIB record; :func:`parse_lrc`
turns its ``syncedLyrics`` into ``LyricTiming`` rows with an explicit
``[start, end)`` window per line (``end`` = next line's start), which is exactly
what you hand to a ``lacing`` ``MediaRef`` / ``TimeInterval`` to cut a segment.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, asdict
from typing import Any

import httpx

_LRCLIB = "https://lrclib.net/api"
_UA = "songsrc (https://github.com/thorwhalen/songsrc; personal research)"
_LRC_LINE = re.compile(r"^\[(\d+):(\d+(?:\.\d+)?)\](.*)$")


@dataclass(frozen=True)
class LyricTiming:
    """One synced lyric line with a half-open ``[start_s, end_s)`` window."""

    index: int
    start_s: float
    end_s: float | None  # None for the final line (unknown tail)
    text: str

    @property
    def duration_s(self) -> float | None:
        return None if self.end_s is None else round(self.end_s - self.start_s, 3)


def search_lrclib(query: str, *, timeout: float = 30.0) -> list[dict[str, Any]]:
    """Search LRCLIB; each result may carry ``syncedLyrics`` (LRC) + metadata."""
    r = httpx.get(
        f"{_LRCLIB}/search",
        params={"q": query},
        headers={"User-Agent": _UA},
        timeout=timeout,
    )
    r.raise_for_status()
    return r.json()


#: What is added to a title or a name: ``(Live)``, ``[2011]``, ``feat. Y``, `` - Remastered``.
_ADDED = re.compile(
    r"\([^)]*\)|\[[^\]]*\]|\s(?:feat|ft|featuring)\b.*|\s[-\u2013\u2014]\s.*"
)
#: Other ways to write the same word.
_SPELLINGS = {"pt": "part", **dict.fromkeys(["&", "feat", "ft", "featuring"], "and")}
#: Marks above and below a letter, as in ``é`` (the vowel signs of other scripts are not).
_ACCENTS = range(200, 256)


def _words(text: str) -> list[str]:
    """The words of a case-folded, decomposed text, whatever their accents and punctuation."""
    text = "".join(
        c if c == "&" or unicodedata.category(c)[0] in "LMN" else " "
        for c in text.replace("&", " & ")
        if unicodedata.combining(c) not in _ACCENTS and c not in "'\u2019"
    )
    return [_SPELLINGS.get(word, word) for word in text.split()]


def _name_distance(a: str | None, b: str | None) -> int:
    """0 for two names that are the same, but for what is added to one of them or more to
    one than to the other; 1 when the additions differ; 2 when one has all the words of the
    other; else 3.

    >>> [_name_distance("Rye", b) for b in ("rye (Live)", "Rye feat. Bo", "Rye Bread", "Oven")]
    [0, 0, 2, 3]
    >>> [_name_distance("Rye (Live)", b) for b in ("Rye", "Rye (Live in Paris)", "Rye (Demo)")]
    [0, 0, 1]
    """
    a, b = (unicodedata.normalize("NFKD", x or "").casefold() for x in (a, b))
    x, y = _words(a), _words(b)
    if not x or not y:  # nothing but signs, or no name
        return 0 if a and a == b else 3
    bare_x, bare_y = _words(_ADDED.sub("", a)), _words(_ADDED.sub("", b))
    contained = set(x) <= set(y) or set(y) <= set(x)
    if x == y or x == bare_y or bare_x == y:
        return 0
    if bare_x and bare_x == bare_y:
        return 0 if contained else 1
    return 2 if contained else 3


def fetch_synced_lyrics(
    *,
    track: str,
    artist: str,
    album: str | None = None,
    duration: float | None = None,
    lrclib_id: int | None = None,
    timeout: float = 30.0,
) -> dict[str, Any]:
    """Return the best LRCLIB record for a song (raw dict with ``syncedLyrics``).

    Prefer the exact-match ``/get`` endpoint (needs track+artist, optionally
    album+duration for disambiguation); fall back to ``/search`` and pick, among
    the results that have synced lyrics, one of that title and that artist if there
    is any, then the nearest to ``duration``, then one of that ``album``. It may still
    be a cover or another edit, when there is nothing better: compare its
    ``artistName`` and ``duration`` with yours.
    """
    headers = {"User-Agent": _UA}
    if lrclib_id is not None:
        r = httpx.get(f"{_LRCLIB}/get/{lrclib_id}", headers=headers, timeout=timeout)
        r.raise_for_status()
        return r.json()

    params: dict[str, Any] = {"track_name": track, "artist_name": artist}
    if album:
        params["album_name"] = album
    if duration is not None:
        params["duration"] = round(duration)
    r = httpx.get(f"{_LRCLIB}/get", params=params, headers=headers, timeout=timeout)
    if r.status_code == 200:
        rec = r.json()
        if rec.get("syncedLyrics"):
            return rec

    def distance(rec: dict[str, Any]) -> tuple:
        off = 0.0
        if duration is not None:
            lasts = rec.get("duration")
            off = float("inf") if lasts is None else abs(lasts - duration)
        title = _name_distance(rec.get("trackName"), track)
        by = _name_distance(rec.get("artistName"), artist)
        return (
            title > 1,  # another song
            title + by,
            title,
            off,
            _name_distance(rec.get("albumName"), album) if album else 0,
        )

    # Fall back to search. Of equally good results, the first.
    results = search_lrclib(f"{track} {artist}", timeout=timeout)
    synced = [rec for rec in results if rec.get("syncedLyrics")]
    if not synced:
        raise LookupError(f"No synced lyrics found for {track!r} by {artist!r}")
    return min(synced, key=distance)


def parse_lrc(synced_lyrics: str) -> list[LyricTiming]:
    """Parse an LRC blob into ``LyricTiming`` rows with computed end times.

    Blank lyric lines (instrumental gaps) are kept as timing anchors only if
    they carry text; empty-text timestamps still advance the clock, so the
    previous line's ``end_s`` reflects the real gap.
    """
    stamped: list[tuple[float, str]] = []
    for raw in synced_lyrics.splitlines():
        m = _LRC_LINE.match(raw.strip())
        if not m:
            continue
        minutes, seconds, text = m.groups()
        start = int(minutes) * 60 + float(seconds)
        stamped.append((round(start, 3), text.strip()))

    stamped.sort(key=lambda t: t[0])
    rows: list[LyricTiming] = []
    idx = 0
    for i, (start, text) in enumerate(stamped):
        end = stamped[i + 1][0] if i + 1 < len(stamped) else None
        if not text:  # pure timing anchor / instrumental — skip as a lyric row
            continue
        rows.append(LyricTiming(index=idx, start_s=start, end_s=end, text=text))
        idx += 1
    return rows


def timings_to_dicts(rows: list[LyricTiming]) -> list[dict[str, Any]]:
    """Serialisable form (for JSON / handing into the lacing loader)."""
    return [asdict(r) | {"duration_s": r.duration_s} for r in rows]
