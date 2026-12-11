"""Auto-play: the admins' playlists that keep the music going while guest mode is on. Qt-free.

Couchside keeps the list (saved in settings.json as `autoplay_playlists`) and adds one song at a
time to the end of the queue when nothing is waiting after the current song. Guests' songs go in
right after the current song, so they always play first.

Picking is random across every song of every listed playlist; no song repeats until every song has
been picked once; a song already playing or waiting is not picked. A playlist's songs are read when
it is first needed and again once they are 30 minutes old; one that can't be read is left out of
that pick.
"""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable
from typing import Any

from couchside.core import library
from couchside.core.guests import GuestError
from couchside.core.settings import MAX_AUTOPLAY_PLAYLISTS, clean_playlists

log = logging.getLogger(__name__)

MAX_PLAYLISTS = MAX_AUTOPLAY_PLAYLISTS
REFRESH_SECONDS = 1800    # a playlist's songs are read again when older than this
BACKOFF_SECONDS = 60      # after a top-up that added nothing


def _split_playlist_uri(uri: str) -> tuple[str, str] | None:
    """(provider, item id) of a Music Assistant playlist URI such as `spotify://playlist/<id>`."""
    provider, sep, rest = uri.partition("://")
    kind, slash, item_id = rest.partition("/")
    if not sep or not provider or kind != "playlist" or not slash or not item_id:
        return None
    return provider, item_id


class Autoplay:
    def __init__(self, playlists: list[dict], clock: Callable[[], float] = time.monotonic,
                 rng: random.Random | None = None) -> None:
        self._list = clean_playlists(playlists)
        self._clock = clock
        self._rng = rng or random.Random()
        self._tracks: dict[str, tuple[float, list[str]]] = {}   # playlist URI -> (read at, songs)
        self._played: set[str] = set()                          # picked this round

    # --- the list ------------------------------------------------------------------------
    @property
    def playlists(self) -> list[dict]:
        return [dict(e) for e in self._list]

    def add(self, entry: dict) -> None:
        clean = clean_playlists([entry])
        if not clean:
            raise GuestError("Bad request")
        if any(e["uri"] == clean[0]["uri"] for e in self._list):
            raise GuestError("That playlist is already on the list")
        if len(self._list) >= MAX_PLAYLISTS:
            raise GuestError(f"Auto-play can hold {MAX_PLAYLISTS} playlists")
        self._list.append(clean[0])

    def remove(self, uri: str) -> None:
        """A song of it already in the queue stays there; later picks leave the playlist out."""
        if not any(e["uri"] == uri for e in self._list):
            raise GuestError("That playlist isn't on the list")
        self._list = [e for e in self._list if e["uri"] != uri]
        self._tracks.pop(uri, None)

    # --- picking -------------------------------------------------------------------------
    async def _songs(self, client: Any, uri: str) -> list[str]:
        """The playlist's track URIs (cached for REFRESH_SECONDS); raises when it can't be read."""
        now = self._clock()
        cached = self._tracks.get(uri)
        if cached is not None and now - cached[0] < REFRESH_SECONDS:
            return cached[1]
        parts = _split_playlist_uri(uri)
        if parts is None:
            raise ValueError(f"not a playlist URI: {uri}")
        items = await client.music.get_playlist_tracks(parts[1], parts[0])
        # tracks only (a playlist may also hold radio stations, podcast episodes...)
        songs = list(dict.fromkeys(
            u for i in items or [] if library._kind(i) in ("track", "")
            and isinstance(u := getattr(i, "uri", None), str) and u))
        self._tracks[uri] = (now, songs)
        return songs

    async def _pool(self, client: Any) -> list[str]:
        """Every song of every listed playlist that could be read, each once."""
        pool: dict[str, None] = {}
        for entry in list(self._list):
            try:
                songs = await self._songs(client, entry["uri"])
            except Exception as e:
                log.warning("auto-play: couldn't read playlist %s: %s", entry["name"], e)
                continue
            pool.update(dict.fromkeys(songs))
        return list(pool)

    def _choose(self, pool: list[str], skip: set[str]) -> str | None:
        candidates = [u for u in pool if u not in skip]
        if not candidates:
            return None
        fresh = [u for u in candidates if u not in self._played]
        if not fresh:   # every song has had its turn: start another round
            self._played.difference_update(pool)
            fresh = candidates
        uri = self._rng.choice(fresh)
        self._played.add(uri)
        return uri

    async def pick(self, client: Any, skip: set[str]) -> str | None:
        """A track URI from the listed playlists, never one in `skip` (None: nothing to pick)."""
        return self._choose(await self._pool(client), skip)
