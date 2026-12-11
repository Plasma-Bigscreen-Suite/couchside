import random
from types import SimpleNamespace as NS

import pytest

from couchside.core import autoplay as ap
from couchside.core.autoplay import Autoplay
from couchside.core.guests import GuestError

FRIDAY = {"uri": "spotify://playlist/friday", "name": "Friday Night", "source": "Spotify"}
CHILL = {"uri": "ytmusic://playlist/chill", "name": "Chill Mix", "source": "YouTube Music"}


def song(uri, kind="track"):
    return NS(uri=uri, name=uri, media_type=NS(value=kind))


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


class Music:
    """Playlists by (provider, item id) -> track URIs; `broken` playlists raise."""

    def __init__(self, lists):
        self.lists = {k: list(v) for k, v in lists.items()}
        self.broken: set[str] = set()
        self.calls = []

    async def get_playlist_tracks(self, item_id, provider_instance_id_or_domain, force_refresh=False):
        uri = f"{provider_instance_id_or_domain}://playlist/{item_id}"
        self.calls.append(uri)
        if uri in self.broken or uri not in self.lists:
            raise RuntimeError("can't read that playlist")
        return [song(u) for u in self.lists[uri]]


def client(lists):
    return NS(music=Music(lists))


def autoplay(entries=(FRIDAY,), seed=1, clock=None):
    return Autoplay(list(entries), clock=clock or Clock(), rng=random.Random(seed))


# --- the list ------------------------------------------------------------------------------
def test_constants():
    assert (ap.MAX_PLAYLISTS, ap.REFRESH_SECONDS, ap.BACKOFF_SECONDS) == (10, 1800, 60)


def test_playlists_is_a_copy_and_add_remove_change_it():
    a = autoplay([FRIDAY])
    got = a.playlists
    got.append(CHILL)
    got[0]["name"] = "changed"
    assert a.playlists == [FRIDAY]
    a.add(CHILL)
    assert a.playlists == [FRIDAY, CHILL]
    a.remove(FRIDAY["uri"])
    assert a.playlists == [CHILL]


def test_the_entries_given_are_copied_and_bad_ones_dropped():
    given = [dict(FRIDAY), {"uri": 5}, "junk", {"uri": "", "name": "x", "source": "y"}, dict(FRIDAY)]
    a = Autoplay(given)
    given[0]["name"] = "changed"
    assert a.playlists == [FRIDAY]


def test_a_duplicate_is_refused():
    a = autoplay([FRIDAY])
    with pytest.raises(GuestError, match=r"^That playlist is already on the list$"):
        a.add(dict(FRIDAY))
    assert a.playlists == [FRIDAY]


def test_at_most_ten_playlists():
    a = autoplay([])
    for n in range(10):
        a.add({"uri": f"spotify://playlist/{n}", "name": f"P{n}", "source": "Spotify"})
    with pytest.raises(GuestError, match=r"^Auto-play can hold 10 playlists$"):
        a.add(CHILL)
    assert len(a.playlists) == 10


def test_removing_one_that_is_not_listed_is_refused():
    a = autoplay([FRIDAY])
    with pytest.raises(GuestError, match=r"^That playlist isn't on the list$"):
        a.remove(CHILL["uri"])


# --- picking ---------------------------------------------------------------------------------
async def test_pick_returns_a_track_from_the_list():
    c = client({FRIDAY["uri"]: ["t://1", "t://2", "t://3"]})
    assert await autoplay().pick(c, set()) in {"t://1", "t://2", "t://3"}
    assert c.music.calls == [FRIDAY["uri"]]


async def test_no_song_repeats_until_every_song_has_played_once():
    c = client({FRIDAY["uri"]: ["t://1", "t://2", "t://3"], CHILL["uri"]: ["t://4"]})
    a = autoplay([FRIDAY, CHILL], seed=7)
    first = [await a.pick(c, set()) for _ in range(4)]
    assert sorted(first) == ["t://1", "t://2", "t://3", "t://4"]
    again = [await a.pick(c, set()) for _ in range(4)]
    assert sorted(again) == sorted(first)          # every song once more, then round again


async def test_picks_are_random_across_playlists():
    c = client({FRIDAY["uri"]: ["t://1", "t://2"], CHILL["uri"]: ["t://3", "t://4"]})
    orders = set()
    for seed in range(12):
        a = autoplay([FRIDAY, CHILL], seed=seed)
        orders.add(tuple([await a.pick(c, set()) for _ in range(4)]))
    assert len(orders) > 1


async def test_a_song_waiting_or_playing_is_never_picked():
    c = client({FRIDAY["uri"]: ["t://1", "t://2", "t://3"]})
    a = autoplay()
    for _ in range(6):
        assert await a.pick(c, {"t://1", "t://2"}) == "t://3"


async def test_nothing_to_pick_when_every_song_is_skipped():
    c = client({FRIDAY["uri"]: ["t://1"]})
    assert await autoplay().pick(c, {"t://1"}) is None


async def test_a_song_in_two_playlists_counts_once():
    c = client({FRIDAY["uri"]: ["t://1", "t://2"], CHILL["uri"]: ["t://2"]})
    a = autoplay([FRIDAY, CHILL])
    assert sorted([await a.pick(c, set()) for _ in range(2)]) == ["t://1", "t://2"]


async def test_a_one_song_playlist_plays_again_rather_than_stopping():
    c = client({FRIDAY["uri"]: ["t://1"]})
    a = autoplay()
    assert [await a.pick(c, set()) for _ in range(3)] == ["t://1"] * 3


async def test_a_playlist_that_fails_to_load_is_left_out_of_that_pick():
    c = client({FRIDAY["uri"]: ["t://1"], CHILL["uri"]: ["t://2"]})
    c.music.broken.add(FRIDAY["uri"])
    a = autoplay([FRIDAY, CHILL])
    assert [await a.pick(c, set()) for _ in range(2)] == ["t://2", "t://2"]
    c.music.broken.clear()                         # read again next time, as it failed
    assert await a.pick(c, set()) == "t://1"       # the one song not picked yet
    assert c.music.calls.count(FRIDAY["uri"]) == 3


async def test_every_playlist_failing_picks_nothing():
    c = client({})
    assert await autoplay([FRIDAY, CHILL]).pick(c, set()) is None


async def test_contents_are_read_once_then_again_after_thirty_minutes():
    clock = Clock()
    c = client({FRIDAY["uri"]: ["t://1", "t://2"]})
    a = autoplay(clock=clock)
    await a.pick(c, set())
    clock.t += ap.REFRESH_SECONDS - 1
    await a.pick(c, set())
    assert c.music.calls == [FRIDAY["uri"]]
    c.music.lists[FRIDAY["uri"]] = ["t://9"]
    clock.t += 2
    assert await a.pick(c, set()) == "t://9"
    assert c.music.calls == [FRIDAY["uri"]] * 2


async def test_a_removed_playlist_is_ignored_by_later_picks():
    c = client({FRIDAY["uri"]: ["t://1"], CHILL["uri"]: ["t://2"]})
    a = autoplay([FRIDAY, CHILL])
    await a.pick(c, set())
    a.remove(FRIDAY["uri"])
    assert {await a.pick(c, set()) for _ in range(4)} == {"t://2"}


async def test_only_tracks_are_picked_from_a_playlist():
    c = client({})

    async def tracks(item_id, provider_instance_id_or_domain, force_refresh=False):
        return [song("r://radio", "radio"), NS(uri=None, name="x", media_type=NS(value="track")),
                song("t://1")]
    c.music.get_playlist_tracks = tracks
    assert [await autoplay().pick(c, set()) for _ in range(2)] == ["t://1", "t://1"]


async def test_a_stored_uri_that_is_not_a_playlist_is_left_out():
    c = client({})
    a = Autoplay([{"uri": "nonsense", "name": "N", "source": "S"}])
    assert await a.pick(c, set()) is None and c.music.calls == []


# --- finding playlists -----------------------------------------------------------------------
LINK_ERROR = "Music Assistant couldn't open that link — try searching for the playlist by name"


def ma():
    from tests.fake_ma import FakeMA
    return FakeMA.house()


def test_is_link():
    assert ap.is_link("https://open.spotify.com/playlist/x")
    assert ap.is_link("  spotify://playlist/x  ")
    assert not ap.is_link("friday night")
    assert not ap.is_link("spotify:playlist:x")


def test_to_uri_rewrites_spotify_and_youtube_playlist_links():
    sid, yid = "37i9dQZF1DX4dyzvuaRJ0n", "PLx-y_z1"
    assert ap.to_uri(f"https://open.spotify.com/playlist/{sid}") == f"spotify://playlist/{sid}"
    assert ap.to_uri(f"https://open.spotify.com/playlist/{sid}?si=abc123&pt=1") == f"spotify://playlist/{sid}"
    assert ap.to_uri(f"https://open.spotify.com/intl-de/playlist/{sid}") == f"spotify://playlist/{sid}"
    assert ap.to_uri(f"  https://open.spotify.com/playlist/{sid}/  ") == f"spotify://playlist/{sid}"
    assert ap.to_uri(f"https://music.youtube.com/playlist?list={yid}&si=t") == f"ytmusic://playlist/{yid}"
    assert ap.to_uri(f"https://www.youtube.com/playlist?list={yid}") == f"ytmusic://playlist/{yid}"


def test_to_uri_leaves_everything_else_alone():
    for other in ("https://open.spotify.com/album/abc", "https://open.spotify.com/track/abc",
                  "https://music.youtube.com/watch?v=abc", "https://music.youtube.com/playlist",
                  "https://example.com/playlist/abc", "spotify://playlist/abc", "tidal://playlist/1"):
        assert ap.to_uri(other) == other


async def test_find_by_name_searches_playlists_only():
    from music_assistant_models.enums import MediaType
    m = ma()
    asked = []
    real = m.music.search

    async def search(query, media_types=None, limit=12, library_only=False):
        asked.append((query, media_types, limit))
        return await real(query, media_types=media_types, limit=limit)
    m.music.search = search
    found = await ap.find(m, "  mix ")
    assert found == [
        {"uri": "library://playlist/1", "name": "Party Mix", "source": "Library", "count": None},
        {"uri": "ytmusic://playlist/PLchillmix0001", "name": "Chill Mix", "source": "YouTube Music",
         "count": None}]
    assert asked == [("mix", [MediaType.PLAYLIST], 8)]


async def test_find_by_name_with_nothing_found_or_nothing_typed():
    m = ma()
    assert await ap.find(m, "zzz") == []
    assert await ap.find(m, "   ") == [] and await ap.find(m, None) == []
    assert not [c for c in m.calls if c[0] == "search" and c[1].strip() == ""]


async def test_a_long_query_is_cut_to_500_characters():
    m = ma()
    await ap.find(m, "a" * 900)
    assert [c[1] for c in m.calls if c[0] == "search"] == ["a" * 500]


async def test_a_link_music_assistant_opens_as_typed():
    from tests.fake_ma import SPOTIFY_LINK
    m = ma()
    found = await ap.find(m, f"  {SPOTIFY_LINK}  ")
    assert found == [{"uri": "spotify://playlist/37i9dQZF1DX4dyzvuaRJ0n", "name": "Friday Night",
                      "source": "Spotify", "count": None}]
    assert [c[1] for c in m.calls if c[0] == "get_item_by_uri"] == [SPOTIFY_LINK]


async def test_a_link_music_assistant_opens_only_as_a_uri():
    from tests.fake_ma import YTMUSIC_LINK
    m = ma()
    found = await ap.find(m, YTMUSIC_LINK + "&si=tracking")
    assert [f["name"] for f in found] == ["Chill Mix"]
    assert [c[1] for c in m.calls if c[0] == "get_item_by_uri"] == [
        YTMUSIC_LINK + "&si=tracking", "ytmusic://playlist/PLchillmix0001"]


async def test_a_link_with_tracking_parameters_is_cleaned():
    from tests.fake_ma import SPOTIFY_LINK
    m = ma()
    found = await ap.find(m, f" {SPOTIFY_LINK}?si=0123abcd ")
    assert [f["uri"] for f in found] == ["spotify://playlist/37i9dQZF1DX4dyzvuaRJ0n"]


async def test_a_music_assistant_uri_is_looked_up_directly():
    m = ma()
    assert [f["name"] for f in await ap.find(m, "library://playlist/1")] == ["Party Mix"]
    assert not [c for c in m.calls if c[0] == "search"]


async def test_a_link_that_cannot_be_opened_is_refused_with_the_message():
    m = ma()
    for link in ("https://open.spotify.com/playlist/unknown123", "https://example.com/x",
                 "spotify://playlist/nope"):
        with pytest.raises(GuestError) as e:
            await ap.find(m, link)
        assert str(e.value) == LINK_ERROR
    assert not [c for c in m.calls if c[0] == "search"]


async def test_an_album_or_track_link_is_refused_never_offered():
    from tests.fake_ma import CATALOGUE
    m = ma()
    for uri in ("library://album/1", CATALOGUE[0].uri, "library://artist/1", "library://radio/1"):
        with pytest.raises(GuestError) as e:
            await ap.find(m, uri)
        assert str(e.value) == LINK_ERROR


async def test_a_lookup_answering_nothing_is_refused():
    m = ma()
    with pytest.raises(GuestError):
        await ap.find(m, "library://track/999")       # the fake answers None


def test_source_names():
    def pl(provider, domains=()):
        return NS(provider=provider, provider_mappings=[NS(provider_domain=d) for d in domains])
    assert ap.source_name(pl("spotify")) == "Spotify"
    assert ap.source_name(pl("spotify--a1b2c3")) == "Spotify"            # an instance id
    assert ap.source_name(pl("library", ["library", "tidal"])) == "Tidal"
    assert ap.source_name(pl("library", ["library"])) == "Library"
    assert ap.source_name(pl("ytmusic")) == "YouTube Music"
    assert ap.source_name(pl("filesystem_local")) == "Local files"
    assert ap.source_name(pl("someservice")) == "someservice"
    assert ap.source_name(NS()) == ""


# --- topping up the queue --------------------------------------------------------------------
def house_at_last_song():
    """The fake house with its last queued song playing: nothing waiting after it."""
    from tests.fake_ma import TV
    m = ma()
    q = m.player_queues.items[TV]
    q.current_id = q.items[-1].queue_item_id
    return m, q


def friday(clock=None, seed=3):
    from tests.fake_ma import PLAYLISTS
    p = PLAYLISTS[1]
    return Autoplay([{"uri": p.uri, "name": p.name, "source": "Spotify"}], clock=clock or Clock(),
                    rng=random.Random(seed))


def adds(m):
    return [c for c in m.calls if c[0] == "play_media"]


async def test_top_up_adds_exactly_one_song_to_the_end_when_nothing_is_waiting():
    import asyncio

    from tests.fake_ma import TV
    m, _ = house_at_last_song()
    before = m.titles()
    assert await friday().top_up(m, TV, asyncio.Lock()) is True
    assert m.titles()[:-1] == before and m.titles()[-1] in ("Paper Moons", "Tidal Love")
    assert [c[3] for c in adds(m)] == ["add"]


async def test_top_up_does_nothing_while_a_song_is_waiting():
    import asyncio

    from tests.fake_ma import TV
    m = ma()                                       # Neon Tide playing, two songs waiting
    a = friday()
    assert await a.top_up(m, TV, asyncio.Lock()) is False
    assert adds(m) == [] and not [c for c in m.calls if c[0] == "get_playlist_tracks"]
    assert a.ready()                               # no back-off: nothing went wrong


async def test_a_second_top_up_while_the_added_song_waits_adds_nothing():
    import asyncio

    from tests.fake_ma import TV
    m, _ = house_at_last_song()
    a, lock = friday(), asyncio.Lock()
    assert await a.top_up(m, TV, lock) is True
    for _ in range(3):
        assert await a.top_up(m, TV, lock) is False
    assert len(adds(m)) == 1


async def test_two_top_ups_at_once_add_one_song():
    import asyncio

    from tests.fake_ma import TV
    m, _ = house_at_last_song()
    a, lock = friday(), asyncio.Lock()
    results = await asyncio.gather(*(a.top_up(m, TV, lock) for _ in range(3)))
    assert sorted(results) == [False, False, True] and len(adds(m)) == 1


async def test_top_up_waits_for_a_guest_holding_the_lock_and_sees_their_song():
    import asyncio

    from tests.fake_ma import CATALOGUE, TV
    m, _ = house_at_last_song()
    a, lock = friday(), asyncio.Lock()
    async with lock:                               # a guest's add is under way
        task = asyncio.ensure_future(a.top_up(m, TV, lock))
        await asyncio.sleep(0.01)
        assert not task.done()
        await m.player_queues.play_media(TV, CATALOGUE[0].uri, option="next")
    assert await task is False and len(adds(m)) == 1   # only the guest's


async def test_a_one_song_list_plays_that_song_again_and_never_piles_it_up():
    import asyncio

    from tests.fake_ma import CATALOGUE, PLAYLISTS, TV
    m, _ = house_at_last_song()
    m.music.playlist_tracks[PLAYLISTS[2].uri] = [CATALOGUE[2]]   # Slow Comet: the song playing
    a = Autoplay([{"uri": PLAYLISTS[2].uri, "name": "Chill Mix", "source": "YouTube Music"}],
                 clock=Clock())
    lock = asyncio.Lock()
    assert await a.top_up(m, TV, lock) is True
    assert await a.top_up(m, TV, lock) is False                  # it is waiting now
    assert m.titles()[-2:] == ["Slow Comet", "Slow Comet"] and len(adds(m)) == 1


async def test_the_song_playing_is_not_picked_when_another_can_be():
    import asyncio

    from tests.fake_ma import CATALOGUE, PLAYLISTS, TV
    for seed in range(8):
        m, _ = house_at_last_song()
        m.music.playlist_tracks[PLAYLISTS[1].uri] = [CATALOGUE[2], CATALOGUE[5]]
        assert await friday(seed=seed).top_up(m, TV, asyncio.Lock()) is True
        assert m.titles()[-1] == "Tidal Love"


async def test_an_empty_list_does_nothing():
    import asyncio

    from tests.fake_ma import TV
    m, _ = house_at_last_song()
    assert await Autoplay([]).top_up(m, TV, asyncio.Lock()) is False
    assert m.calls == []


async def test_nothing_to_add_backs_off_for_sixty_seconds_then_tries_again():
    import asyncio

    from tests.fake_ma import PLAYLISTS, TV
    clock = Clock()
    m, _ = house_at_last_song()
    m.music.playlist_tracks.pop(PLAYLISTS[1].uri)             # the playlist can't be read
    a, lock = friday(clock=clock), asyncio.Lock()
    assert await a.top_up(m, TV, lock) is False and not a.ready()
    reads = len(m.calls)
    clock.t += ap.BACKOFF_SECONDS - 1
    for _ in range(5):                                        # no retry loop while backing off
        assert await a.top_up(m, TV, lock) is False
    assert len(m.calls) == reads
    m.music.playlist_tracks[PLAYLISTS[1].uri] = list(m.music.playlist_tracks[PLAYLISTS[0].uri])
    clock.t += 1
    assert a.ready() and await a.top_up(m, TV, lock) is True


async def test_a_refused_add_backs_off_and_never_raises():
    import asyncio

    from tests.fake_ma import TV
    clock = Clock()
    m, _ = house_at_last_song()
    m.fail.add("play_media")
    a, lock = friday(clock=clock), asyncio.Lock()
    assert await a.top_up(m, TV, lock) is False and not a.ready()
    assert len(adds(m)) == 1
    clock.t += ap.BACKOFF_SECONDS
    m.fail.clear()
    assert await a.top_up(m, TV, lock) is True


async def test_music_assistant_failing_to_answer_backs_off_and_never_raises():
    import asyncio

    from tests.fake_ma import TV
    m, _ = house_at_last_song()
    m.fail.add("get_queue_items")
    a = friday()
    assert await a.top_up(m, TV, asyncio.Lock()) is False and not a.ready()


async def test_adding_a_playlist_ends_the_back_off():
    import asyncio

    from tests.fake_ma import PLAYLISTS, TV
    m, _ = house_at_last_song()
    a = Autoplay([], clock=Clock())
    a._backoff_until = 10 ** 9
    assert not a.ready()
    a.add({"uri": PLAYLISTS[1].uri, "name": "Friday Night", "source": "Spotify"})
    assert a.ready() and await a.top_up(m, TV, asyncio.Lock()) is True


async def test_an_empty_queue_gets_a_song():
    import asyncio

    from tests.fake_ma import TV
    m = ma()
    q = m.player_queues.items[TV]
    q.items, q.current_id = [], None
    assert await friday().top_up(m, TV, asyncio.Lock()) is True and len(m.titles()) == 1


async def test_a_removed_playlists_song_waiting_stays_in_the_queue():
    import asyncio

    from tests.fake_ma import PLAYLISTS, TV
    m, _ = house_at_last_song()
    a = friday()
    assert await a.top_up(m, TV, asyncio.Lock()) is True
    waiting = m.titles()[-1]
    a.remove(PLAYLISTS[1].uri)
    assert m.titles()[-1] == waiting and not a.ready()


# --- the edges ------------------------------------------------------------------------------------
def test_a_link_that_cannot_be_parsed_is_left_alone():
    assert ap.to_uri("http://[not-an-address/playlist/1") == "http://[not-an-address/playlist/1"


def test_adding_something_that_is_not_a_playlist_entry_is_refused():
    a = Autoplay([])
    for bad in ({}, {"uri": "", "name": "x", "source": "y"}, {"uri": 5}):
        with pytest.raises(GuestError, match="Bad request"):
            a.add(bad)
    assert a.playlists == []


async def test_a_top_up_waiting_for_the_lock_gives_up_when_the_list_is_emptied_meanwhile():
    import asyncio

    from tests.fake_ma import PLAYLISTS, TV
    m, _ = house_at_last_song()
    a, lock = friday(), asyncio.Lock()
    await lock.acquire()                     # a guest's add is in progress
    waiting = asyncio.ensure_future(a.top_up(m, TV, lock))
    await asyncio.sleep(0)
    a.remove(PLAYLISTS[1].uri)               # an admin takes the playlist off the list
    lock.release()
    assert await waiting is False and adds(m) == []
