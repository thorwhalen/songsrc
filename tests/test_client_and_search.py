"""Which failures are tried again, which search hit is chosen, and paging, on a faked network."""

import json
import re

import httpx
import pytest

from songsrc import GeniusClient, fetch_synced_lyrics, timing


@pytest.fixture
def slept(monkeypatch):
    waits = []
    monkeypatch.setattr("time.sleep", waits.append)
    return waits


def _client(handler, **kw):
    client = GeniusClient(access_token=None, min_interval=0, **kw)
    transport = httpx.MockTransport(handler)
    client._json_client = httpx.Client(transport=transport)
    client._web_client = httpx.Client(transport=transport)
    return client


# ------------------------------------------------------------------ failures


@pytest.mark.parametrize("status", [400, 401, 403, 404])
def test_a_refusal_is_raised_at_once(slept, status):
    calls = []

    def refuse(request):
        calls.append(request)
        return httpx.Response(status)

    client = _client(refuse)
    for ask in (
        lambda: client.song(1),
        lambda: client.fetch_song_page("https://x.org/a"),
    ):
        calls.clear()
        with pytest.raises(RuntimeError, match=str(status)) as failure:
            ask()
        assert len(calls) == 1 and not slept
        assert failure.value.__cause__.response.status_code == status


@pytest.mark.parametrize("status", [429, 500, 503])
def test_a_passing_failure_is_tried_again_and_then_raised(slept, status):
    calls = []

    def fail(request):
        calls.append(request)
        return httpx.Response(status)

    with pytest.raises(RuntimeError, match=f"after retries.*{status}"):
        _client(fail, max_retries=2).song(1)
    assert len(calls) == 3 and len(slept) == 2


def test_a_network_error_is_tried_again(slept):
    calls = []

    def unreachable_once(request):
        calls.append(request)
        if len(calls) == 1:
            raise httpx.ConnectTimeout("no answer", request=request)
        return httpx.Response(200, json={"response": {"song": {"id": 1}}})

    assert _client(unreachable_once).song(1) == {"id": 1} and len(calls) == 2


# ------------------------------------------------------------------ paging


def _paged(name, n, *, says_next, most=50):
    """A server of ``n`` items, that gives at most ``most`` a page."""
    asked = []

    def serve(request):
        query = request.url.params
        page, size = int(query.get("page", 1)), min(int(query["per_page"]), most)
        asked.append(page)
        items = [{"number": i} for i in range(n)][(page - 1) * size : page * size]
        said = {name: items}
        if says_next:
            said["next_page"] = page + 1 if page * size < n else None
        return httpx.Response(200, json={"response": said})

    return serve, asked


@pytest.mark.parametrize("says_next", [True, False])
@pytest.mark.parametrize("n", [0, 3, 50, 120])
def test_all_the_tracks_of_an_album_are_listed(n, says_next):
    serve, asked = _paged("tracks", n, says_next=says_next)
    assert [t["number"] for t in _client(serve).album_tracks(7)] == list(range(n))
    assert asked == list(range(1, len(asked) + 1)) and len(asked) <= n // 50 + 1


def test_a_page_shorter_than_asked_is_not_the_last_when_another_is_named():
    serve, _ = _paged("tracks", 120, says_next=True)
    assert len(_client(serve).album_tracks(7, per_page=100)) == 120


@pytest.mark.parametrize("says_next", [True, False])
def test_all_the_referents_of_a_song_are_listed(says_next):
    serve, _ = _paged("referents", 101, says_next=says_next)
    assert len(_client(serve).referents(7)) == 101


# ------------------------------------------------------------------ the search


def _hit(
    id_, *, track="Rye Song", artist="Ada Baker", duration=200.0, synced=True, **kw
):
    words = "[00:01.00] rye" if synced else None
    said = dict(id=id_, trackName=track, artistName=artist, duration=duration)
    return {**said, "albumName": "Loaves", "syncedLyrics": words, **kw}


@pytest.fixture
def found(monkeypatch):
    """Give the hits of the search, when nothing matches exactly; returns the id that is chosen."""

    def choose(*hits, track="Rye Song", artist="Ada Baker", **asked):
        def get(url, **kw):
            request = httpx.Request("GET", url)
            if re.search("/search$", url):
                return httpx.Response(200, content=json.dumps(hits), request=request)
            return httpx.Response(404, json={}, request=request)

        monkeypatch.setattr(timing.httpx, "get", get)
        return fetch_synced_lyrics(track=track, artist=artist, **asked)["id"]

    return choose


def test_the_hit_nearest_in_duration_is_chosen(found):
    hits = (
        _hit(1, duration=260),
        _hit(2, duration=203),
        _hit(3, duration=190),
        _hit(4, duration=None),
    )
    assert found(*hits, duration=200) == 2
    assert found(*hits) == 1  # nothing says which: the first
    assert found(_hit(1, duration=None), _hit(2, duration=300), duration=200) == 2


def test_a_song_of_the_artist_goes_before_a_cover_and_another_song(found):
    cover = _hit(1, artist="The Oven Choir")
    other = _hit(2, track="Wheat Song")
    own = _hit(3, duration=215)
    assert found(cover, other, own, duration=200) == 3
    assert found(cover, other, own) == 3
    assert found(cover, other, duration=200) == 1  # the same song at least


def test_a_name_is_known_when_it_is_written_otherwise(found):
    cover = _hit(1, artist="The Oven Choir")
    for artist in ("ADA BAKER", "Ada Baker feat. Bo Miller", "Áda  Baker"):
        assert found(cover, _hit(2, artist=artist)) == 2
    assert found(cover, _hit(2, artist="Ада"), artist="ада") == 2
    assert found(_hit(1, track="Oven"), _hit(2, track="Rye Song (Live)")) == 2


def test_the_album_tells_two_hits_apart_when_the_duration_does_not(found):
    hits = _hit(1, albumName="Best Of"), _hit(2, albumName="Loaves")
    assert found(*hits, album="Loaves") == 2
    assert found(*hits, album="Loaves", duration=200) == 2


def test_a_hit_without_timings_is_never_chosen(found):
    assert (
        found(
            _hit(1, synced=False),
            _hit(2, artist="The Oven Choir", duration=9),
            duration=200,
        )
        == 2
    )
    with pytest.raises(LookupError):
        found(_hit(1, synced=False))


@pytest.mark.parametrize(
    "asked, near, own",
    [
        (("Rye", "Ada"), ("Rye Bread", "Ada"), ("Rye", "Ada")),
        (("Rye Bread", "Ada"), ("Rye", "Ada"), ("Rye Bread", "Ada")),
        (("Rye", "Ada"), ("Rye", "Ada Baker"), ("Rye", "Ada")),
        (("Rye, Pt. 2", "Ada"), ("Rye", "The Oven Choir"), ("Rye, Part 2", "Ada")),
        (("Salt & Rye", "Ada"), ("Salt", "Ada"), ("Salt and Rye", "Ada")),
        (("Rye (Part 2)", "Ada"), ("Rye (Part 1)", "Ada"), ("Rye (Part 2)", "Ada")),
        (("Oven - Gigue", "Ada"), ("Oven - Prelude", "Ada"), ("Oven - Gigue", "Ada")),
        (("Rye", "Ada"), ("Rye", "The Oven Choir"), ("Rye \u2013 Remastered", "Ada")),
        (("Rye", "Ada"), ("Rye", "The Oven Choir"), ("Rye\uff08Live\uff09", "Ada")),
        (("Rye", "Ada & Bo"), ("Rye", "Bo"), ("Rye", "Ada feat. Bo")),
        (
            ("Rye (2011 Remaster)", "Ada"),
            ("Rye", "The Oven Choir"),
            ("Rye - Remastered 2011", "Ada"),
        ),
        (("Rye", "Ada"), ("Rye Bread", "Ada"), ("Rye", "The Oven Choir")),
        (("???", "Ada"), ("Rye", "Ada"), ("???", "Ada")),
        (("Rye", "Ada"), ("Rye", None), ("Rye", "Ada")),
        (("दिल", "Ada"), ("दाल", "Ada"), ("दिल", "Ada")),
        (("दिल", "Ada"), ("दिल तो", "Ada"), ("दिल", "Ada")),
    ],
)
def test_the_name_that_is_the_same_goes_before_a_nearer_duration(
    found, asked, near, own
):
    hits = [
        _hit(id_, track=track, artist=artist, duration=duration)
        for id_, (track, artist), duration in ((1, near, 200), (2, own, 203))
    ]
    track, artist = asked
    assert found(*hits, track=track, artist=artist, duration=200) == 2


@pytest.mark.parametrize("per_page", [50, 0])
@pytest.mark.parametrize(
    "named", [{}, {"next_page": 2}, {"next_page": "2"}, {"next_page": 0}]
)
def test_a_server_that_does_not_page_is_not_asked_for_ever(named, per_page):
    asked = []

    def serve(request):
        asked.append(request)
        assert len(asked) < 5
        said = {"tracks": [{"number": i} for i in range(60)], **named}
        return httpx.Response(200, json={"response": said})

    assert len(_client(serve).album_tracks(7, per_page=per_page)) == 60


@pytest.mark.parametrize("first", [408, 425, "garbled"])
def test_what_may_pass_is_tried_again(slept, first):
    calls = []

    def serve(request):
        calls.append(request)
        if len(calls) > 1:
            return httpx.Response(200, json={"response": {"song": {"id": 1}}})
        if first == "garbled":
            raise httpx.DecodingError("not gzip", request=request)
        return httpx.Response(first)

    assert _client(serve).song(1) == {"id": 1} and len(calls) == 2


def test_the_line_end_of_a_token_is_dropped():
    client = GeniusClient(access_token="abc\n")
    assert client._json_client.headers["authorization"] == "Bearer abc"
    assert not GeniusClient(access_token=" \n").uses_token


def test_of_two_versions_of_a_song_the_nearest_in_duration_is_chosen(found):
    studio, live = (
        _hit(1, track="Rye", duration=200),
        _hit(2, track="Rye (Live)", duration=300),
    )
    asked = "Rye (Live at the Mill)"
    assert found(studio, live, track=asked, duration=300) == 2
    assert found(live, studio, track="Rye", duration=200) == 1
