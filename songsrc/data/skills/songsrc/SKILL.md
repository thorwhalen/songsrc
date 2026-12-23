---
name: songsrc
description: Get a song's words and their timing with the songsrc package - lyrics, Genius annotations (referents), LRCLIB synced lyrics and LRC parsing. Use for a lyrics video, karaoke or song study, or on "get the lyrics", "Genius annotations", "what does this line mean", "synced lyrics", "LRC timing", "line timings", "LRCLIB" - before typing any lyrics by hand.
---

# songsrc: lyrics, annotations and line timings

Do not type lyrics by hand or write a scraper: `pip install songsrc` (dependencies: `httpx`, `beautifulsoup4`).

## Line timings (LRCLIB, no token)

```python
from songsrc import fetch_synced_lyrics, parse_lrc, timings_to_dicts

record = fetch_synced_lyrics(track="<title>", artist="<artist>")  # LookupError if none
rows = parse_lrc(record["syncedLyrics"])
(
    rows[0].start_s,
    rows[0].end_s,
    rows[0].text,
)  # [start, end); end_s is None when nothing follows
timings_to_dicts(rows)  # JSON-serialisable
```

`album=` and `duration=` (seconds) narrow the exact match, but when it finds nothing synced, the fallback search returns the best synced hit: that title and artist if there is one, then the nearest to `duration=`, then that `album=`. It can still be a cover or another edit when there is nothing better: compare `record["artistName"]` and `record["duration"]` with your audio, since timings from another edit of a song drift. `search_lrclib(query)` lists candidates. `lrclib_id=` fetches that one record (`track=` and `artist=` are still required), and its `syncedLyrics` may be `None`.

## Lyrics and annotations (Genius)

```python
from songsrc import GeniusClient, acquire_song

with GeniusClient() as client:  # reads GENIUS_ACCESS_TOKEN
    song = acquire_song(client, {"id": song_id})
song["lyrics"], song["referents"]  # referents: the annotated fragments
```

`acquire_song` needs the Genius song id (`client.album_tracks(album_id)` lists an album's songs). Without a token the client uses the public API endpoints, which Cloudflare often refuses to scripts: set `GENIUS_ACCESS_TOKEN`. The token covers metadata and annotations only: the lyrics are always read from the genius.com song page without it, so that request can still be refused (it raises), and a page without a lyrics block gives `lyrics == ""`. Check for it. `extract_lyrics(html)` works on a song page you already have.

## Rights

Lyrics and annotations are other people's copyrighted text. Keep what you fetch with the project that uses it, and do not commit it to a public repository.
