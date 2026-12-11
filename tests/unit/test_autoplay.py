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
