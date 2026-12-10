"""Optional check of joining guests against the owner's guest Wi-Fi portal (Qt-free).

The portal answers Traefik ForwardAuth checks at `GET /auth/verify?required_access=standard|elevated`:
it only answers a caller in its TRUSTED_PROXIES that names the client in X-Forwarded-For, and says
200 (allowed, with an `X-Guest-Access` header), 403 (not registered, or no permission), 400 (a bad
`required_access`) or 503 (it could not look the device up). Couchside asks it the same way, for the
address of the phone that is joining or acting, worked out here from the TCP connection (or from the
X-Forwarded-For of a reverse proxy this TV was told to trust). See docs/guest-portal.md.

Only 200 lets a guest in. 403 is a denial. Anything else (a timeout, a refused connection, 400, 503,
any other status, a redirect, an answer that isn't the portal's) is "unavailable": nobody gets in on
it, and the guest can try again. Access level and guest name are separate: a 200 says only that the
chosen level's check passed (clients outside the portal's guest networks pass every check), so no
level is shown or inferred from it, and it never touches Couchside's admin rights.

A portal that knows whose device it let in may add that person's name to its 200 (`X-Guest-Name`,
percent-encoded UTF-8; see docs/guest-portal.md, "The guest's name"). It is display text only: it is
read only beside a `standard` or `elevated` pass, cleaned by `guest_name`, and anything malformed is
no name. It never lets anyone in or changes what they may do.
"""

from __future__ import annotations

import asyncio
import contextlib
import enum
import ipaddress
import logging
import re
import time
import unicodedata
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from urllib.parse import unquote_to_bytes, urlsplit

from couchside.core.guests import MAX_NAME

log = logging.getLogger(__name__)

DEFAULT_URL = "http://guest-wifi-portal:8080"
VERIFY_PATH = "/auth/verify"
ACCESS_LEVELS = ("standard", "elevated")
DEFAULT_TIMEOUT = 3          # seconds for one check, connection included
TIMEOUTS = (1, 2, 3, 5, 10)  # what the TV offers; anything from 1 to 10 s is valid
MIN_TIMEOUT, MAX_TIMEOUT = 1, 10
# A guest who passed is not asked about again for this long (per address). The portal itself reuses
# its IP -> MAC table for 5 s by default (FORWARD_AUTH_NEIGHBOR_CACHE_SECONDS), so a revocation takes
# that long there anyway; this keeps a busy party at one portal request per phone per 5 s. Only a
# pass is remembered: a denial or a failure is asked again next time.
CACHE_SECONDS = 5.0
MAX_IN_FLIGHT = 16           # different addresses checked at once; more are "unavailable" at once
# The portal's own statement on a 200. Required as a sign that the portal answered (and not some
# other web server at that address); it is never shown as a guest level.
PORTAL_STATEMENTS = ("standard", "elevated", "outside-untrusted-networks")
# Statements that mean "the portal found this device and its owner": only these may carry a name.
IDENTIFIED = ("standard", "elevated")
NAME_HEADER = "X-Guest-Name"
NAME_LENGTH = MAX_NAME      # characters, as for a typed guest name
_NAME_RAW_LIMIT = 1024      # header characters; longer is malformed, not cut
# Strict percent-encoding: unreserved characters and %XX only (what the portal's quote(safe="") sends).
_PERCENT_ENCODED = re.compile(r"(?:[A-Za-z0-9._~-]|%[0-9A-Fa-f]{2})+")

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
    # the portal's X-Guest-Access header on a 200, for the log only (never a guest level)
    portal_statement: str | None = None
    # the person the portal identified (its X-Guest-Name, cleaned); display text, never access
    guest_name: str | None = None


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


def verify_url(base: str, required_access: str) -> str:
    """The one URL Couchside ever asks: base + fixed path + fixed query."""
    if required_access not in ACCESS_LEVELS:
        raise ValueError(f"unknown access level {required_access!r}")
    return f"{normalize_url(base)}{VERIFY_PATH}?required_access={required_access}"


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
def guest_name(values: Iterable[str]) -> str | None:
    """The name from the portal's X-Guest-Name header values, as plain text to show, or None.

    Exactly one value, strictly percent-encoded UTF-8 (anything else is None, never a guess).
    Line breaks, tabs and other spaces become one space; control characters, bidi overrides and
    every other invisible format character are dropped; at most NAME_LENGTH characters, cut at a
    word where it can be."""
    values = list(values)
    if len(values) != 1 or not isinstance(values[0], str):
        return None
    raw = values[0].strip()
    if len(raw) > _NAME_RAW_LIMIT or not _PERCENT_ENCODED.fullmatch(raw):
        return None
    try:
        text = unquote_to_bytes(raw).decode("utf-8")
    except UnicodeDecodeError:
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


def classify(status: int, statement: str | None, names: Iterable[str] = ()) -> Answer:
    """200 with the portal's X-Guest-Access is a pass, 403 a denial, anything else unavailable
    (a 200 without the header isn't the portal speaking). A name is read only on a pass for a
    device the portal identified (not for clients outside its guest networks)."""
    if status == 200 and statement in PORTAL_STATEMENTS:
        name = guest_name(names) if statement in IDENTIFIED else None
        return Answer(Verdict.ALLOWED, statement, name)
    if status == 403:
        return DENIED
    return UNAVAILABLE


@dataclass(frozen=True)
class PortalConfig:
    base_url: str
    required_access: str = "standard"
    timeout: float = DEFAULT_TIMEOUT
    trusted_proxies: tuple[Network, ...] = ()

    @property
    def url(self) -> str:
        return verify_url(self.base_url, self.required_access)


def config_from_settings(st) -> PortalConfig | None:
    """None when the check is off. Raises ValueError for values that don't validate (the TV's
    setters never save those; a hand-edited settings file might)."""
    if not st.guest_portal_enabled:
        return None
    access = st.guest_portal_access
    if access not in ACCESS_LEVELS:
        raise ValueError(f"unknown access level {access!r}")
    return PortalConfig(base_url=normalize_url(st.guest_portal_url or ""), required_access=access,
                        timeout=float(check_timeout(st.guest_portal_timeout)),
                        trusted_proxies=parse_networks(st.guest_trusted_proxies or ""))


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
    _passed: dict[str, float] = field(default_factory=dict)    # address -> valid until
    _in_flight: dict[str, asyncio.Future] = field(default_factory=dict)
    _http: object = None

    def client_ip(self, peer: str | None, forwarded_for: Iterable[str]) -> str | None:
        trusted = self.config.trusted_proxies if self.config else ()
        return resolve_client_ip(peer, forwarded_for, trusted)

    async def check(self, ip: str, fresh: bool = False) -> Answer:
        """`fresh`: don't use a remembered pass (a join, or a phone that changed address). Only a
        fresh answer carries the portal's name for the guest: a remembered pass has none."""
        if self.config is None:
            return UNAVAILABLE
        until = self._passed.get(ip)
        if not fresh and until is not None and self.clock() < until:
            return Answer(Verdict.ALLOWED)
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
            self._passed[ip] = self.clock() + self.cache_seconds
            if len(self._passed) > 512:   # forget expired passes
                now = self.clock()
                self._passed = {k: v for k, v in self._passed.items() if v > now}
        else:
            self._passed.pop(ip, None)
        log.debug("guest portal: %s (portal says %s)", answer.verdict.value, answer.portal_statement)
        return answer

    async def _request(self, ip: str) -> Answer:
        """GET base + fixed path + fixed query; the only header of ours is X-Forwarded-For with
        the one address. No cookies (none kept), no redirects, no proxy from the environment, and
        nothing the phone sent. Reads the status, X-Guest-Access and X-Guest-Name, nothing else."""
        import aiohttp

        if self._http is None:
            self._http = aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar(), trust_env=False,
                                               headers={"User-Agent": "Couchside"})
        async with self._http.get(self.config.url, headers={"X-Forwarded-For": ip},
                                  allow_redirects=False) as r:
            return classify(r.status, r.headers.get("X-Guest-Access"), r.headers.getall(NAME_HEADER, []))

    async def close(self) -> None:
        http, self._http = self._http, None
        if http is not None:
            with contextlib.suppress(Exception):
                await http.close()
