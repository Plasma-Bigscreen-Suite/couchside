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

import asyncio
import logging
import random
import re
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs, urlsplit

from couchside.core import library
from couchside.core.guest_actions import _queue, _upcoming
from couchside.core.guests import GuestError
from couchside.core.settings import MAX_AUTOPLAY_PLAYLISTS, clean_playlists

log = logging.getLogger(__name__)

MAX_PLAYLISTS = MAX_AUTOPLAY_PLAYLISTS
REFRESH_SECONDS = 1800    # a playlist's songs are read again when older than this
BACKOFF_SECONDS = 60      # after a top-up that added nothing
MAX_QUERY = 500           # characters of a search or a pasted link
FIND_LIMIT = 8            # playlists a search by name offers
LINK_ERROR = "Music Assistant couldn't open that link — try searching for the playlist by name"

# provider domains as people know them; any other domain is shown as it is
_SOURCES = {"spotify": "Spotify", "ytmusic": "YouTube Music", "youtube_music": "YouTube Music",
            "tidal": "Tidal", "deezer": "Deezer", "apple_music": "Apple Music", "qobuz": "Qobuz",
            "soundcloud": "SoundCloud", "plex": "Plex", "jellyfin": "Jellyfin", "subsonic": "Subsonic",
            "opensubsonic": "Subsonic", "library": "Library", "builtin": "Music Assistant",
            "filesystem_local": "Local files", "filesystem_smb": "Network files",
            "filesystem_nfs": "Network files"}
_SPOTIFY_PATH = re.compile(r"^/(?:intl-[A-Za-z-]+/)?playlist/([A-Za-z0-9]+)/?$")
_YT_HOSTS = ("music.youtube.com", "www.youtube.com", "youtube.com", "m.youtube.com")
_YT_LIST = re.compile(r"^[A-Za-z0-9_-]+$")


def is_link(text: str) -> bool:
    """A pasted web link or a Music Assistant URI (anything with "://"), not words to search."""
    return isinstance(text, str) and "://" in text.strip()


def to_uri(link: str) -> str:
    """A Spotify or YouTube playlist web link in Music Assistant's URI form (tracking parameters
    such as ?si=... dropped); anything else unchanged."""
    text = link.strip()
    try:
        parts = urlsplit(text)
    except ValueError:
        return link
    host = (parts.hostname or "").lower()
    if parts.scheme in ("http", "https") and host == "open.spotify.com":
        m = _SPOTIFY_PATH.match(parts.path)
        if m:
            return f"spotify://playlist/{m.group(1)}"
    if parts.scheme in ("http", "https") and host in _YT_HOSTS and parts.path.rstrip("/") == "/playlist":
        ids = parse_qs(parts.query).get("list") or []
        if ids and _YT_LIST.match(ids[0]):
            return f"ytmusic://playlist/{ids[0]}"
    return link


def source_name(item: Any) -> str:
    """The service a playlist comes from, for people: its provider's domain (a library playlist
    names the service it is mapped to), with the well-known ones spelt out."""
    domains = sorted({d for m in getattr(item, "provider_mappings", None) or []
                      if isinstance(d := getattr(m, "provider_domain", None), str) and d})
    provider = getattr(item, "provider", None)
    domain = (next((d for d in domains if d != "library"), None)
              or (provider.split("--", 1)[0] if isinstance(provider, str) and provider else None)
              or (domains[0] if domains else ""))
    return _SOURCES.get(domain, domain)


def _entry(item: Any) -> dict:
    return {"uri": item.uri, "name": (getattr(item, "name", "") or "")[:200],
            "source": source_name(item)[:100], "count": None}


async def find(client: Any, query: str) -> list[dict]:
    """Playlists for what an admin typed: a link or URI is opened directly (as typed, then in
    its URI form); anything else is a playlist-only search. A link that doesn't open as a
    playlist raises GuestError(LINK_ERROR). `count` is None: MA's playlist carries no size."""
    text = query.strip()[:MAX_QUERY] if isinstance(query, str) else ""
    if not text:
        return []
    if is_link(text):
        for candidate in dict.fromkeys((text, to_uri(text))):
            try:
                item = await client.music.get_item_by_uri(candidate)
            except Exception as e:
                log.info("auto-play: %s didn't open: %s", candidate, e)
                continue
            if item is None:
                continue
            if library._kind(item) != "playlist" or not getattr(item, "uri", None):
                break   # an album, a song...: never offered as a playlist
            return [_entry(item)]
        raise GuestError(LINK_ERROR)
    from music_assistant_models.enums import MediaType

    res = await client.music.search(text, media_types=[MediaType.PLAYLIST], limit=FIND_LIMIT)
    return [_entry(p) for p in (getattr(res, "playlists", None) or [])
            if library._kind(p) == "playlist" and getattr(p, "uri", None)][:FIND_LIMIT]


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
        self._backoff_until = float("-inf")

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
        self._backoff_until = float("-inf")   # a new playlist gets its chance straight away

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

    # --- topping up ----------------------------------------------------------------------
    def ready(self) -> bool:
        """Something to play from and no back-off running (cheap: no Music Assistant call)."""
        return bool(self._list) and self._clock() >= self._backoff_until

    def _back_off(self, why: str) -> None:
        self._backoff_until = self._clock() + BACKOFF_SECONDS
        log.warning("auto-play: %s; trying again in %s s", why, BACKOFF_SECONDS)

    async def top_up(self, client: Any, queue_id: str, lock: asyncio.Lock) -> bool:
        """Add one song to the end of the queue when nothing is waiting after the current one.

        Runs under `lock` (the guest session's), so it never interleaves with a guest's add, and
        reads the queue afresh there: two top-ups at once add one song. The song playing is not
        picked unless it is the only one there is. Nothing to add, a refused add or Music
        Assistant not answering starts a back-off of BACKOFF_SECONDS; never raises. True when a
        song was added."""
        if not self.ready():
            return False
        async with lock:
            if not self.ready():
                return False
            try:
                current, items = await _queue(client, queue_id)
                if _upcoming(current, items):
                    return False
                playing = {getattr(getattr(i, "media_item", None), "uri", None)
                           for i in items if i.queue_item_id == current} - {None}
                pool = await self._pool(client)
                uri = self._choose(pool, playing) or self._choose(pool, set())
                if uri is None:
                    self._back_off("no song to add")
                    return False
                if not await library.play(client, queue_id, uri, "add"):
                    self._back_off(f"Music Assistant didn't add {uri}")
                    return False
                return True
            except Exception as e:
                self._back_off(f"top-up failed: {e}")
                return False
