"""Guest mode: the session (token, guests, who added what) and its rules. Qt-free.

Rules (host settings): skips and boosts per guest, songs a guest may have waiting in the
queue at once, and an optional cooldown between adds. A skip ends whatever is playing,
whoever added it. A boost moves one of the guest's own waiting songs to play next (the
newest boost wins, because each one is moved right after the current song).

Admins have no limits. A guest is an admin when the host made them one (a one-time code or
promotion on the TV) or when the guest Wi-Fi portal currently says their phone is elevated. The two
are kept apart, so the portal's level going up and down never touches what the host granted.
Revoking on the TV takes both away for the rest of the guest-mode session (the portal's level
included); promotion or a redeemed code undoes that. Admin status belongs to the device.
"""

from __future__ import annotations

import asyncio
import re
import secrets
from collections import OrderedDict
from collections.abc import Iterable
from dataclasses import InitVar, dataclass, field

_DEVICE_ID = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
MAX_NAME = 24
MAX_GUESTS = 50
MAX_OFFERED_PLAYLISTS = 50   # auto-play playlists one admin's lookups are remembered for
CODE_TTL = 600.0   # seconds an admin code stays valid
CODE_TRIES = 20            # wrong tries (all phones together) before the code is cancelled
CODE_TRIES_PER_PHONE = 3   # wrong tries one phone gets per code (so one guest can't burn it)
_WRONG_CODE = "That code isn't right — ask the host for a new one"


class GuestError(Exception):
    """A rule said no; the message is shown to the guest as is."""


class NotAdmin(GuestError):
    """An admin-only action from a guest who isn't (or is no longer) an admin."""


@dataclass
class GuestRules:
    skips: int = 3
    boosts: int = 2
    max_waiting: int = 3
    cooldown: float = 0.0  # seconds between a guest's adds (0 = off)


@dataclass
class Guest:
    device_id: str
    name: str
    skips_used: int = 0
    boosts_used: int = 0
    last_add: float | None = None
    # Guest(..., admin=True) means "made an admin by the host"; read `admin` for the combined answer
    admin: InitVar[bool] = False
    # made an admin by the host (a code or promotion on the TV)
    host_admin: bool = False
    # the guest Wi-Fi portal's last fresh answer for this phone said elevated
    portal_admin: bool = False
    # the host revoked this guest: the portal's level doesn't make them an admin this session
    admin_revoked: bool = False
    # the address the guest Wi-Fi portal last let in for this phone (None: not checked yet)
    verified_ip: str | None = None
    # the name came from the guest Wi-Fi portal (the person it identified), not typed by the guest
    name_verified: bool = False
    # shown in lists; the device id is the phone's secret and never leaves the server
    public_id: str = field(default_factory=lambda: secrets.token_urlsafe(9))
    # songs this guest's own searches returned: the only URIs they may add
    offered: OrderedDict[str, None] = field(default_factory=OrderedDict)
    # playlists this admin's own auto-play lookups returned (URI -> entry): the only ones they may add
    offered_playlists: OrderedDict[str, dict] = field(default_factory=OrderedDict)

    def __post_init__(self, admin: bool) -> None:
        if admin:
            self.host_admin = True

    def offer(self, uris) -> None:
        for uri in uris:
            self.offered[uri] = None
            self.offered.move_to_end(uri)
            if len(self.offered) > 500:
                self.offered.popitem(last=False)

    def offer_playlists(self, entries) -> None:
        for e in entries:
            self.offered_playlists[e["uri"]] = {k: e[k] for k in ("uri", "name", "source")}
            self.offered_playlists.move_to_end(e["uri"])
            if len(self.offered_playlists) > MAX_OFFERED_PLAYLISTS:
                self.offered_playlists.popitem(last=False)


def _is_admin(guest: Guest) -> bool:
    return guest.host_admin or (guest.portal_admin and not guest.admin_revoked)


def _set_admin(guest: Guest, value: bool) -> None:
    """`guest.admin = x` is the host's decision: True promotes, False revokes."""
    guest.host_admin = bool(value)
    guest.admin_revoked = not value


# Set after the class is made, so the dataclass keeps `admin=` as an argument of its own
Guest.admin = property(_is_admin, _set_admin,  # type: ignore[assignment]
                       doc="An admin by the host's grant or by the portal's elevated level.")


@dataclass
class GuestSession:
    rules: GuestRules = field(default_factory=GuestRules)
    token: str = ""
    guests: dict[str, Guest] = field(default_factory=dict)
    _credits: dict[str, str] = field(default_factory=dict)  # queue item id -> device id
    _lock: asyncio.Lock | None = None
    admin_code: str | None = None
    code_expires: float = 0.0
    code_cancelled: bool = False   # the last code was cancelled by wrong tries
    _code_misses: int = 0
    _phone_misses: dict[str, int] = field(default_factory=dict)
    _banned: set[str] = field(default_factory=set)
    _former: dict[str, str] = field(default_factory=dict)  # removed guests' names (credits)
    _revoked: set[str] = field(default_factory=set)     # device ids the host revoked this session
    _announced: set[str] = field(default_factory=set)   # device ids already announced as portal admins

    def __post_init__(self) -> None:
        if not self.token:
            self.new_token()

    @property
    def lock(self) -> asyncio.Lock:
        """Serialises guest actions: a rule check and the change it allows happen together,
        so parallel requests can't slip past the limits."""
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    def new_token(self) -> None:
        """New QR link; old links, guests and credits are forgotten."""
        self.token = secrets.token_urlsafe(12)[:16]
        self.guests.clear()
        self._credits.clear()
        self._banned.clear()
        self._former.clear()
        self._revoked.clear()
        self._announced.clear()
        self.cancel_admin_code()

    # --- guests ---------------------------------------------------------------------
    def check_device(self, device_id: str) -> None:
        """What `join` refuses about the phone itself (not its name)."""
        if not isinstance(device_id, str) or not _DEVICE_ID.match(device_id):
            raise GuestError("This phone couldn't be recognised — reload the page")
        if device_id in self._banned:
            raise GuestError("The host removed you from this party")

    def check_join(self, device_id: str, name: str) -> str:
        """What `join` refuses, without joining; the clean name."""
        self.check_device(device_id)
        name = (name or "").strip() if isinstance(name, str) else ""
        if not name or len(name) > MAX_NAME or any(not c.isprintable() for c in name):
            raise GuestError(f"Enter a name (up to {MAX_NAME} characters)")
        return name

    def join(self, device_id: str, name: str, verified: bool = False) -> Guest:
        """`verified`: the name is the one the guest Wi-Fi portal gave for this phone. A typed
        name can't be one that another guest has from the portal."""
        name = self.check_join(device_id, name)
        if not verified and any(g.name_verified and g.device_id != device_id
                                and g.name.casefold() == name.casefold() for g in self.guests.values()):
            raise GuestError("Someone else at the party has that name — pick another")
        guest = self.guests.get(device_id)
        if guest is None:
            if len(self.guests) >= MAX_GUESTS:
                raise GuestError("This party is full — ask the host")
            guest = self.guests[device_id] = Guest(device_id, name)
            guest.admin_revoked = device_id in self._revoked
        else:
            guest.name = name
        guest.name_verified = verified
        return guest

    def guest(self, device_id: str) -> Guest:
        guest = self.guests.get(device_id) if isinstance(device_id, str) else None
        if guest is None:
            raise GuestError("Enter your name first")
        return guest

    def by_public_id(self, public_id: str) -> Guest:
        for g in self.guests.values():
            if isinstance(public_id, str) and g.public_id == public_id:
                return g
        raise GuestError("That guest has left")

    # --- admins -----------------------------------------------------------------------
    def new_admin_code(self, now: float) -> str:
        self.admin_code = f"{secrets.randbelow(1_000_000):06d}"
        self.code_expires = now + CODE_TTL
        self.code_cancelled = False
        self._code_misses = 0
        self._phone_misses = {}
        return self.admin_code

    def cancel_admin_code(self) -> None:
        self.admin_code = None
        self._code_misses = 0
        self._phone_misses = {}

    def is_banned(self, device_id: str) -> bool:
        return device_id in self._banned

    def redeem_code(self, guest: Guest, code, now: float) -> None:
        """One error text whether or not a code is showing, so guests can't tell."""
        if self.admin_code is not None and now > self.code_expires:
            self.cancel_admin_code()
        if self.admin_code is None or self._phone_misses.get(guest.device_id, 0) >= CODE_TRIES_PER_PHONE:
            raise GuestError(_WRONG_CODE)
        if not isinstance(code, str) or not secrets.compare_digest(code.strip().encode(),
                                                                   self.admin_code.encode()):
            self._phone_misses[guest.device_id] = self._phone_misses.get(guest.device_id, 0) + 1
            self._code_misses += 1
            if self._code_misses >= CODE_TRIES:
                self.cancel_admin_code()
                self.code_cancelled = True
            raise GuestError(_WRONG_CODE)
        self._grant(guest)
        self.cancel_admin_code()

    def _grant(self, guest: Guest) -> None:
        guest.admin = True
        self._revoked.discard(guest.device_id)

    def promote(self, public_id: str) -> Guest:
        g = self.by_public_id(public_id)
        self._grant(g)
        return g

    def revoke(self, public_id: str) -> Guest:
        """Takes host-granted admin away and keeps the portal's level from granting it again
        for the rest of this guest-mode session (until promotion or a code)."""
        g = self.by_public_id(public_id)
        g.admin = False
        self._revoked.add(g.device_id)
        return g

    def set_portal_level(self, guest: Guest, elevated: bool) -> bool:
        """The portal's level from a fresh answer for this guest's phone. True only when this
        made a non-admin an admin for the first time this session (the TV says so once)."""
        was = guest.admin
        guest.portal_admin = bool(elevated)
        if was or not guest.admin or guest.device_id in self._announced:
            return False
        self._announced.add(guest.device_id)
        return True

    def reset(self, public_id: str) -> Guest:
        g = self.by_public_id(public_id)
        g.skips_used = g.boosts_used = 0
        g.last_add = None
        return g

    def forget(self, guest: Guest) -> None:
        """The guest Wi-Fi portal no longer lets this phone in: it leaves the party (and any
        admin rights with it) but may join again once the portal allows it."""
        if self.guests.get(guest.device_id) is guest:
            del self.guests[guest.device_id]
            self._former[guest.device_id] = guest.name

    def remove(self, public_id: str) -> Guest:
        """Forget the guest and keep them out until guest mode restarts; their songs stay
        in the queue with their name."""
        g = self.by_public_id(public_id)
        del self.guests[g.device_id]
        self._banned.add(g.device_id)
        self._former[g.device_id] = g.name
        return g

    # --- rules ----------------------------------------------------------------------
    def waiting_count(self, guest: Guest, upcoming_ids: Iterable[str]) -> int:
        return sum(1 for i in upcoming_ids if self._credits.get(i) == guest.device_id)

    def check_add(self, guest: Guest, upcoming_ids: Iterable[str], now: float) -> None:
        r = self.rules
        if guest.admin:
            return
        if self.waiting_count(guest, upcoming_ids) >= r.max_waiting:
            raise GuestError(f"You already have {r.max_waiting} songs waiting — "
                             "add more once one has played")
        if r.cooldown and guest.last_add is not None and now - guest.last_add < r.cooldown:
            wait = int(r.cooldown - (now - guest.last_add) + 0.999)
            raise GuestError(f"Wait {wait} s before adding another song")

    def note_added(self, guest: Guest, item_id: str | None, now: float) -> None:
        guest.last_add = now
        if item_id:
            self._credits[item_id] = guest.device_id

    def use_skip(self, guest: Guest) -> None:
        if guest.admin:
            return
        if guest.skips_used >= self.rules.skips:
            raise GuestError("No skips left")
        guest.skips_used += 1

    def use_boost(self, guest: Guest, item_id: str, upcoming_ids: Iterable[str]) -> None:
        if self._credits.get(item_id) != guest.device_id:
            raise GuestError("You can only boost your own songs")
        if item_id not in list(upcoming_ids):
            raise GuestError("That song is already playing or not waiting any more")
        if guest.admin:
            return
        if guest.boosts_used >= self.rules.boosts:
            raise GuestError("No boosts left")
        guest.boosts_used += 1

    # --- credits --------------------------------------------------------------------
    def added_by(self, item_id: str | None) -> str | None:
        device = self._credits.get(item_id or "")
        guest = self.guests.get(device) if device else None
        return guest.name if guest else self._former.get(device) if device else None

    def owns(self, guest: Guest, item_id: str) -> bool:
        return self._credits.get(item_id) == guest.device_id

    def remaining(self, guest: Guest, upcoming_ids: Iterable[str]) -> dict:
        return {"skips": max(0, self.rules.skips - guest.skips_used),
                "boosts": max(0, self.rules.boosts - guest.boosts_used),
                "waiting": self.waiting_count(guest, upcoming_ids),
                "maxWaiting": self.rules.max_waiting}
