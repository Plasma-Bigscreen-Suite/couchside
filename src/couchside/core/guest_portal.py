"""Optional check of joining guests against the owner's guest Wi-Fi portal (Qt-free).

The portal answers `GET /auth/lookup?ip=<address>` for callers that send `Authorization: Bearer
<token>` with a token made for that purpose (and connect from its GUEST_LOOKUP_NETWORKS). A 200 with
`{"allowed": true, "access": "standard"|"elevated"|"outside-untrusted-networks", "name": ...}` lets
the phone in at that level, `{"allowed": false}` keeps it out. Couchside asks about the address of the
phone that is joining or acting, worked out here from the TCP connection (or from the
X-Forwarded-For of a reverse proxy this TV was told to trust). See docs/guest-portal.md.

Only a 200 with exactly that JSON lets a guest in, and only `"access": "elevated"` in it makes the
guest a portal admin (core/guests.py). `{"allowed": false}` is a denial. Anything else (a timeout, a
refused connection, 401, 403, 404, 503, any other status, a redirect, a body of any other shape) is
"unavailable": nobody gets in on it, and the guest can try again.

The name in the answer is display text only: it is used only beside `standard` or `elevated` (a
device the portal identified), cleaned by `clean_name`, and never lets anyone in. The token is sent
only to the configured portal address and never logged or shown.
"""

from __future__ import annotations

import asyncio
import contextlib
import enum
import ipaddress
import json
import logging
import time
import unicodedata
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from urllib.parse import quote, urlsplit

from couchside.core.guests import MAX_NAME

log = logging.getLogger(__name__)

DEFAULT_URL = "http://guest-wifi-portal:8080"
LOOKUP_PATH = "/auth/lookup"
TOKEN_FILE = "portal_token"  # the lookup token's own 0600 file next to settings.json (core/settings.py)
DEFAULT_TIMEOUT = 3          # seconds for one check, connection included
TIMEOUTS = (1, 2, 3, 5, 10)  # what the TV offers; anything from 1 to 10 s is valid
MIN_TIMEOUT, MAX_TIMEOUT = 1, 10
# A guest who passed is not asked about again for this long (per address). The portal itself reuses
# its IP -> MAC table for 5 s by default (FORWARD_AUTH_NEIGHBOR_CACHE_SECONDS), so a revocation takes
# that long there anyway; this keeps a busy party at one portal request per phone per 5 s. Only a
# pass is remembered (with the level it came with): a denial or a failure is asked again next time.
CACHE_SECONDS = 5.0
MAX_IN_FLIGHT = 16           # different addresses checked at once; more are "unavailable" at once
MAX_ANSWER = 4096            # bytes of the portal's answer; longer is not the portal's answer
# The portal's levels on a pass. Only "elevated" makes a portal admin.
ACCESS = ("standard", "elevated", "outside-untrusted-networks")
ELEVATED = "elevated"
# Levels that mean "the portal found this device and its owner": only these may carry a name.
IDENTIFIED = ("standard", "elevated")
NAME_LENGTH = MAX_NAME      # characters, as for a typed guest name
_NAME_RAW_LIMIT = 1024      # characters as sent; longer is malformed, not cut

UNAVAILABLE_MESSAGE = "Guest verification is unavailable"
DENIED_MESSAGE = ("This phone isn't allowed to join: sign in to the guest Wi-Fi first, "
                  "or ask the host")

Network = ipaddress.IPv4Network | ipaddress.IPv6Network
Address = ipaddress.IPv4Address | ipaddress.IPv6Address


class Verdict(enum.Enum):
    ALLOWED = "allowed"
    DENIED = "denied"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class Answer:
    verdict: Verdict
    # the portal's level on a pass: standard, elevated or outside-untrusted-networks
    access: str | None = None
    # the person the portal identified (its "name", cleaned); display text, never access
    guest_name: str | None = None

    @property
    def elevated(self) -> bool:
        """A pass at the portal's elevated level: the guest is a portal admin."""
        return self.verdict is Verdict.ALLOWED and self.access == ELEVATED


UNAVAILABLE = Answer(Verdict.UNAVAILABLE)
DENIED = Answer(Verdict.DENIED)


# --- settings --------------------------------------------------------------------------------
def normalize_url(text: str) -> str:
    """The portal's base URL from what was typed: scheme, host and port only. Empty means the
    default. Raises ValueError with a message for the TV."""
    text = (text or "").strip()
    if not text:
        return DEFAULT_URL
    if any(c.isspace() or not c.isprintable() for c in text):
        raise ValueError("The portal address can't contain spaces")
    if "://" not in text:
        text = "http://" + text
    try:
        u = urlsplit(text)
        port = u.port
    except ValueError:
        raise ValueError("The portal address isn't a valid URL") from None
    if u.scheme.lower() not in ("http", "https"):
        raise ValueError("The portal address must start with http:// or https://")
    if "@" in u.netloc:
        raise ValueError("The portal address can't contain a user name or password")
    if not u.hostname:
        raise ValueError("The portal address needs a host name")
    if u.path not in ("", "/") or u.query or u.fragment or text.endswith(("?", "#")):
        raise ValueError("The portal address is only scheme, host and port (no path)")
    host = f"[{u.hostname}]" if ":" in u.hostname else u.hostname
    return f"{u.scheme.lower()}://{host}" + (f":{port}" if port is not None else "")


def lookup_url(base: str, ip: str) -> str:
    """The one URL Couchside ever asks: base + fixed path + the phone's address as `ip`."""
    addr = parse_address(ip) if isinstance(ip, str) and ip == ip.strip() else None
    if addr is None:
        raise ValueError("not an IP address")
    return f"{normalize_url(base)}{LOOKUP_PATH}?ip={quote(str(addr), safe='')}"


def check_timeout(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not MIN_TIMEOUT <= value <= MAX_TIMEOUT:
        raise ValueError(f"The check timeout must be {MIN_TIMEOUT} to {MAX_TIMEOUT} seconds")
    return value


def parse_networks(text: str) -> tuple[Network, ...]:
    """Trusted reverse proxies: addresses or networks, separated by commas or spaces. Empty =
    trust nobody. Raises ValueError with a message for the TV."""
    nets = []
    for part in (text or "").replace(",", " ").split():
        try:
            net = ipaddress.ip_network(part, strict=False)
        except ValueError:
            raise ValueError(f"“{part[:40]}” isn't an address or network") from None
        if net.prefixlen == 0:
            raise ValueError("Trusting every address would let guests choose their own address")
        nets.append(net)
    return tuple(nets)


def format_networks(nets: Iterable[Network]) -> str:
    return ", ".join(str(n.network_address) if n.num_addresses == 1 else str(n) for n in nets)


# --- who is asking ---------------------------------------------------------------------------
def parse_address(text: str) -> Address | None:
    """An IP address as a phone or proxy gives it; IPv4-mapped IPv6 becomes IPv4 and an IPv6
    zone is dropped. None for anything else (host names, ports, brackets, junk)."""
    if not isinstance(text, str):
        return None
    try:
        addr = ipaddress.ip_address(text.strip().split("%", 1)[0])
    except ValueError:
        return None
    mapped = getattr(addr, "ipv4_mapped", None)
    return mapped or addr


def _in_any(addr: Address, nets: Iterable[Network]) -> bool:
    return any(addr.version == n.version and addr in n for n in nets)


def resolve_client_ip(peer: str | None, forwarded_for: Iterable[str],
                      trusted: Iterable[Network]) -> str | None:
    """The address of the phone behind this request, or None when it can't be told.

    The TCP peer is the client unless it is one of the trusted proxies; then (and only then)
    X-Forwarded-For is read right to left, skipping trusted hops, and the first other hop is the
    client: entries a phone adds itself sit to the left of the real one and are never reached.
    Every other forwarding header (Forwarded, X-Real-IP, ...) is ignored, from anyone. Unlike the
    portal (app/security.py `resolve_client_ip`), a hop that isn't an address, a header made only
    of proxies, or a proxy with no header at all gives None: Couchside then asks nobody and lets
    nobody in."""
    trusted = tuple(trusted)
    addr = parse_address(peer or "")
    if addr is None:
        return None
    if not _in_any(addr, trusted):
        return str(addr)
    hops = [h.strip() for value in forwarded_for for h in value.split(",") if h.strip()]
    for hop in reversed(hops):
        hop_addr = parse_address(hop)
        if hop_addr is None:
            return None
        if not _in_any(hop_addr, trusted):
            return str(hop_addr)
    return None


# --- the portal's answer ---------------------------------------------------------------------
def clean_name(text) -> str | None:
    """The portal's name as plain text to show, or None.

    Line breaks, tabs and other spaces become one space; control characters, bidi overrides and
    every other invisible format character are dropped; at most NAME_LENGTH characters, cut at a
    word where it can be. Anything that isn't text, or is absurdly long, is no name."""
    if not isinstance(text, str) or len(text) > _NAME_RAW_LIMIT:
        return None
    text = unicodedata.normalize("NFC", text)
    kept = "".join(" " if c.isspace() else c for c in text if c.isspace() or c.isprintable())
    name = " ".join(kept.split())
    if len(name) > NAME_LENGTH:
        cut = name[:NAME_LENGTH]
        if name[NAME_LENGTH] != " " and " " in cut:
            cut = cut.rsplit(" ", 1)[0]
        name = cut.rstrip()
    return name or None


def _no_repeats(pairs):
    keys = [k for k, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError("a key twice")
    return dict(pairs)


def read_answer(status: int, body: bytes) -> Answer:
    """A 200 with exactly `{"allowed": true, "access": <level>, "name": <text or null>}` is a pass,
    a 200 with exactly `{"allowed": false}` a denial, anything else unavailable (not the portal
    speaking, or the portal unable to say). A name is read only for a device the portal identified
    (not for clients outside its guest networks); one with nothing to show is no name and still a
    pass: the name never decides access."""
    if status != 200 or not isinstance(body, bytes | bytearray) or len(body) > MAX_ANSWER:
        return UNAVAILABLE
    try:
        data = json.loads(bytes(body).decode("utf-8"), object_pairs_hook=_no_repeats)
    except ValueError:
        return UNAVAILABLE
    if not isinstance(data, dict):
        return UNAVAILABLE
    if data == {"allowed": False} and data["allowed"] is False:
        return DENIED
    if set(data) != {"allowed", "access", "name"} or data["allowed"] is not True:
        return UNAVAILABLE
    access, name = data["access"], data["name"]
    if not isinstance(access, str) or access not in ACCESS or not (name is None or isinstance(name, str)):
        return UNAVAILABLE
    return Answer(Verdict.ALLOWED, access, clean_name(name) if access in IDENTIFIED else None)


@dataclass(frozen=True)
class PortalConfig:
    base_url: str
    token: str = field(default="", repr=False)    # never in a log, a repr or an error
    timeout: float = DEFAULT_TIMEOUT
    trusted_proxies: tuple[Network, ...] = ()

    def url_for(self, ip: str) -> str:
        return lookup_url(self.base_url, ip)


def config_from_settings(st, token: str | None) -> PortalConfig | None:
    """None when the check is off. Raises ValueError for values that don't validate (the TV's
    setters never save those; a hand-edited settings file might) and when no lookup token is
    saved: every check is then unavailable."""
    if not st.guest_portal_enabled:
        return None
    base = normalize_url(st.guest_portal_url or "")
    timeout = float(check_timeout(st.guest_portal_timeout))
    proxies = parse_networks(st.guest_trusted_proxies or "")
    token = token.strip() if isinstance(token, str) else ""
    if not token:
        raise ValueError("no portal lookup token is saved")
    return PortalConfig(base_url=base, token=token, timeout=timeout, trusted_proxies=proxies)


Ask = Callable[[str], Awaitable[Answer]]


@dataclass
class PortalGate:
    """Asks the portal about one address at a time (concurrent checks of the same address share
    one request), remembers passes for CACHE_SECONDS, and never waits longer than the timeout.
    `config=None` is a broken configuration: every check is unavailable."""

    config: PortalConfig | None
    clock: Callable[[], float] = time.monotonic
    cache_seconds: float = CACHE_SECONDS
    ask: Ask | None = None                     # tests replace the HTTP request
    _passed: dict[str, tuple[float, str | None]] = field(default_factory=dict)  # address -> (until, level)
    _in_flight: dict[str, asyncio.Future] = field(default_factory=dict)
    _http: object = None

    def client_ip(self, peer: str | None, forwarded_for: Iterable[str]) -> str | None:
        trusted = self.config.trusted_proxies if self.config else ()
        return resolve_client_ip(peer, forwarded_for, trusted)

    async def check(self, ip: str, fresh: bool = False) -> Answer:
        """`fresh`: don't use a remembered pass (a join, or a phone that changed address). Only a
        fresh answer carries the portal's name for the guest: a remembered pass has none, but keeps
        the level it was given with."""
        if self.config is None:
            return UNAVAILABLE
        until, access = self._passed.get(ip, (None, None))
        if not fresh and until is not None and self.clock() < until:
            return Answer(Verdict.ALLOWED, access)
        task = self._in_flight.get(ip)
        if task is None:
            if len(self._in_flight) >= MAX_IN_FLIGHT:
                log.warning("guest portal: too many checks at once")
                return UNAVAILABLE
            task = self._in_flight[ip] = asyncio.ensure_future(self._settle(ip))
            task.add_done_callback(lambda _t: self._in_flight.pop(ip, None))
        return await asyncio.shield(task)

    async def _settle(self, ip: str) -> Answer:
        try:
            async with asyncio.timeout(self.config.timeout):
                answer = await (self.ask or self._request)(ip)
        except Exception as e:  # timeout, refused, reset, not HTTP: unavailable, never a pass
            log.warning("guest portal check failed: %s", type(e).__name__)
            answer = UNAVAILABLE
        if answer.verdict is Verdict.ALLOWED:
            self._passed[ip] = (self.clock() + self.cache_seconds, answer.access)
            if len(self._passed) > 512:   # forget expired passes
                now = self.clock()
                self._passed = {k: v for k, v in self._passed.items() if v[0] > now}
        else:
            self._passed.pop(ip, None)
        log.debug("guest portal: %s (level %s)", answer.verdict.value, answer.access)
        return answer

    async def _request(self, ip: str) -> Answer:
        """GET base + fixed path + `?ip=<the one address>`; the only header of ours is the token.
        No cookies (none kept), no redirects, no proxy from the environment, and nothing the phone
        sent. Reads the status and at most MAX_ANSWER bytes of the body, nothing else."""
        import aiohttp
        from yarl import URL

        # sent exactly as built (an IPv6 address stays percent-encoded), not re-quoted
        url = URL(self.config.url_for(ip), encoded=True)
        if self._http is None:
            self._http = aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar(), trust_env=False,
                                               headers={"User-Agent": "Couchside"})
        async with self._http.get(url, headers={"Authorization": f"Bearer {self.config.token}"},
                                  allow_redirects=False) as r:
            body = b""
            async for chunk in r.content.iter_chunked(MAX_ANSWER + 1):
                body += chunk
                if len(body) > MAX_ANSWER:
                    return UNAVAILABLE
            return read_answer(r.status, body)

    async def close(self) -> None:
        http, self._http = self._http, None
        if http is not None:
            with contextlib.suppress(Exception):
                await http.close()
