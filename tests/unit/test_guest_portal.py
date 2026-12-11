"""The guest Wi-Fi portal check's logic: settings, who the client is, the lookup request, what an
answer means, and the remembered passes. No network here (tests/component/test_guest_portal_server.py
has that)."""

import asyncio
import ipaddress
import json
from types import SimpleNamespace as NS
from urllib.parse import parse_qsl, urlsplit

import pytest

from couchside.core import guest_portal as gp
from couchside.core.guest_portal import Answer, PortalGate, Verdict
from couchside.core.settings import AppSettings, load_settings, save_settings

PROXY = gp.parse_networks("192.0.2.10, 10.9.0.0/16, 2001:db8:ffff::/48")
TOKEN = "lookup-token-0123456789abcdefghijklmnop"


# --- settings ------------------------------------------------------------------------------
def test_defaults_are_off_with_the_documented_url():
    st = AppSettings()
    assert st.guest_portal_enabled is False
    assert st.guest_portal_url == gp.DEFAULT_URL == "http://guest-wifi-portal:8080"
    assert st.guest_portal_timeout == 3 and st.guest_trusted_proxies == ""
    assert gp.config_from_settings(st, TOKEN) is None          # off: nothing to ask
    assert gp.config_from_settings(st, None) is None           # and no token needed
    assert gp.LOOKUP_PATH == "/auth/lookup"
    assert gp.lookup_url(gp.DEFAULT_URL, "10.0.20.5") == \
        "http://guest-wifi-portal:8080/auth/lookup?ip=10.0.20.5"


def test_lookup_url_encodes_an_ipv6_address():
    url = gp.lookup_url("http://[2001:db8::1]:8080", "2001:DB8:20::5")
    assert url == "http://[2001:db8::1]:8080/auth/lookup?ip=2001%3Adb8%3A20%3A%3A5"
    u = urlsplit(url)
    assert u.path == "/auth/lookup" and parse_qsl(u.query, strict_parsing=True) == [("ip", "2001:db8:20::5")]
    assert gp.lookup_url(gp.DEFAULT_URL, "::ffff:10.0.20.5").endswith("?ip=10.0.20.5")


@pytest.mark.parametrize("bad", ["", "portal.example", "10.0.20.5&ip=10.0.20.6", "10.0.20.5:80",
                                 "[2001:db8::5]", "10.0.20.5 ", None, 5])
def test_lookup_url_takes_only_an_address(bad):
    with pytest.raises(ValueError):
        gp.lookup_url(gp.DEFAULT_URL, bad)


def test_settings_round_trip(tmp_path):
    path = tmp_path / "settings.json"
    st = AppSettings(guest_portal_enabled=True, guest_portal_url="https://portal.example:8443",
                     guest_portal_timeout=5, guest_trusted_proxies="192.0.2.10")
    save_settings(st, path)
    back = load_settings(path)
    assert (back.guest_portal_enabled, back.guest_portal_url, back.guest_portal_timeout,
            back.guest_trusted_proxies) == (True, "https://portal.example:8443", 5, "192.0.2.10")


@pytest.mark.parametrize("typed,url", [
    ("", gp.DEFAULT_URL), ("   ", gp.DEFAULT_URL),
    ("guest-wifi-portal:8080", "http://guest-wifi-portal:8080"),
    ("HTTPS://Portal.Example/", "https://portal.example"),
    ("http://192.0.2.5:8080/", "http://192.0.2.5:8080"),
    ("http://[2001:db8::5]:8080", "http://[2001:db8::5]:8080"),
])
def test_portal_url_normalised(typed, url):
    assert gp.normalize_url(typed) == url


@pytest.mark.parametrize("bad,why", [
    ("ftp://portal.example", "http"), ("file:///etc/passwd", "http"),
    ("http://user:pw@portal.example", "user name"), ("http://user@portal.example", "user name"),
    ("http://portal.example/auth/lookup", "no path"), ("http://portal.example?x=1", "no path"),
    ("http://portal.example#frag", "no path"), ("http://portal.example?", "no path"),
    ("http://portal example", "spaces"), ("http://portal.example:99999", "valid URL"),
    ("http://:8080", "host name"), ("http://portal\x00.example", "spaces"),
])
def test_portal_url_refused(bad, why):
    with pytest.raises(ValueError, match=why):
        gp.normalize_url(bad)


@pytest.mark.parametrize("value", [1, 3, 10])
def test_timeouts_in_range(value):
    assert gp.check_timeout(value) == value


@pytest.mark.parametrize("value", [0, 11, -1, 2.5, True, "3", None])
def test_timeouts_out_of_range(value):
    with pytest.raises(ValueError, match="1 to 10"):
        gp.check_timeout(value)


def test_trusted_proxies_parse_and_format():
    nets = gp.parse_networks("192.0.2.10 ,10.9.0.0/16  2001:db8::1, 10.9.1.1/16")
    assert gp.format_networks(nets) == "192.0.2.10, 10.9.0.0/16, 2001:db8::1, 10.9.0.0/16"
    assert gp.parse_networks("") == () and gp.parse_networks("  ") == ()


@pytest.mark.parametrize("bad,why", [("proxy.example", "isn't an address"), ("10.0.0.0/33", "isn't"),
                                     ("0.0.0.0/0", "every address"), ("::/0", "every address")])
def test_trusted_proxies_refused(bad, why):
    with pytest.raises(ValueError, match=why):
        gp.parse_networks(bad)


def config_settings(**kw):
    base = {"guest_portal_enabled": True, "guest_portal_url": "portal.example:8080",
            "guest_portal_timeout": 2, "guest_trusted_proxies": "192.0.2.10"}
    return NS(**{**base, **kw})


def test_config_from_settings():
    cfg = gp.config_from_settings(config_settings(), TOKEN)
    assert cfg.base_url == "http://portal.example:8080" and cfg.token == TOKEN
    assert cfg.url_for("10.0.20.5") == "http://portal.example:8080/auth/lookup?ip=10.0.20.5"
    assert cfg.timeout == 2.0 and cfg.trusted_proxies == (ipaddress.ip_network("192.0.2.10/32"),)
    cfg = gp.config_from_settings(config_settings(guest_portal_url="", guest_trusted_proxies=""),
                                  f"  {TOKEN}\n")
    assert cfg.base_url == gp.DEFAULT_URL and cfg.token == TOKEN and cfg.trusted_proxies == ()


@pytest.mark.parametrize("token", [None, "", "   \n"])
def test_check_on_without_a_token_does_not_validate(token):
    with pytest.raises(ValueError, match="token"):
        gp.config_from_settings(config_settings(), token)


def test_the_token_never_shows_in_the_config_or_its_errors():
    cfg = gp.config_from_settings(config_settings(), TOKEN)
    assert TOKEN not in repr(cfg) and TOKEN not in str(cfg)
    for bad in ({"guest_portal_timeout": 60}, {"guest_portal_url": "ftp://x"},
                {"guest_trusted_proxies": "nope"}):
        with pytest.raises(ValueError) as e:
            gp.config_from_settings(config_settings(**bad), TOKEN)
        assert TOKEN not in str(e.value) and TOKEN not in repr(e.value)


@pytest.mark.parametrize("bad", [{"guest_portal_timeout": 60}, {"guest_portal_url": "ftp://x"},
                                 {"guest_trusted_proxies": "nope"}])
def test_hand_edited_bad_settings_do_not_validate(bad):
    with pytest.raises(ValueError):
        gp.config_from_settings(config_settings(**bad), TOKEN)


# --- who the client is -----------------------------------------------------------------------
def test_untrusted_peer_is_the_client_and_its_forwarding_header_is_ignored():
    assert gp.resolve_client_ip("10.0.20.5", ["203.0.113.9"], PROXY) == "10.0.20.5"
    assert gp.resolve_client_ip("10.0.20.5", ["192.0.2.10, 10.0.20.77"], PROXY) == "10.0.20.5"
    assert gp.resolve_client_ip("10.0.20.5", [], ()) == "10.0.20.5"        # nobody trusted


def test_trusted_proxy_chain_is_walked_right_to_left():
    # the phone wrote the first entry itself; the proxy appended the address it saw
    assert gp.resolve_client_ip("192.0.2.10", ["203.0.113.9, 10.0.20.5"], PROXY) == "10.0.20.5"
    # two proxies in a row: both skipped
    assert gp.resolve_client_ip("192.0.2.10", ["10.0.20.5, 10.9.3.4"], PROXY) == "10.0.20.5"
    # several header lines count as one list, in order
    assert gp.resolve_client_ip("192.0.2.10", ["1.2.3.4", "10.0.20.5, 10.9.3.4"], PROXY) == "10.0.20.5"


def test_ipv6_and_mapped_addresses():
    assert gp.resolve_client_ip("::ffff:10.0.20.5", [], PROXY) == "10.0.20.5"
    assert gp.resolve_client_ip("2001:DB8:20::5", [], PROXY) == "2001:db8:20::5"
    assert gp.resolve_client_ip("fe80::1%eth0", [], PROXY) == "fe80::1"
    assert gp.resolve_client_ip("2001:db8:ffff::1", ["2001:db8:20::5"], PROXY) == "2001:db8:20::5"
    assert gp.resolve_client_ip("::ffff:192.0.2.10", ["10.0.20.5"], PROXY) == "10.0.20.5"


@pytest.mark.parametrize("peer,xff", [
    ("192.0.2.10", []),                              # a proxy that names nobody
    ("192.0.2.10", ["10.9.0.1, 192.0.2.10"]),        # only proxies
    ("192.0.2.10", ["10.0.20.5, not-an-ip"]),        # junk where the client should be
    ("192.0.2.10", ["10.0.20.5:51234"]),             # a port is not an address
    ("192.0.2.10", ["[2001:db8::5]"]),
    ("192.0.2.10", [" , "]),
    ("", []), (None, []), ("garbage", ["10.0.20.5"]),
])
def test_cannot_tell_the_client(peer, xff):
    assert gp.resolve_client_ip(peer, xff, PROXY) is None


def test_parse_address_only_takes_text():
    assert gp.parse_address(None) is None and gp.parse_address(5) is None


# --- what an answer means --------------------------------------------------------------------
def body(obj) -> bytes:
    return json.dumps(obj).encode()


@pytest.mark.parametrize("access", ["standard", "elevated", "outside-untrusted-networks"])
def test_allowed_answers_carry_the_level(access):
    answer = gp.read_answer(200, body({"allowed": True, "access": access, "name": None}))
    assert answer == Answer(Verdict.ALLOWED, access, None)
    assert answer.elevated is (access == "elevated")


def test_a_refusal_is_a_denial():
    answer = gp.read_answer(200, b'{"allowed": false}')
    assert answer is gp.DENIED and answer.verdict is Verdict.DENIED and not answer.elevated
    assert gp.read_answer(200, b' {"allowed":false}\n') is gp.DENIED


@pytest.mark.parametrize("status", [201, 204, 301, 302, 307, 400, 401, 403, 404, 429, 500, 502, 503])
def test_every_other_status_is_unavailable_whatever_the_body(status):
    for b in (body({"allowed": True, "access": "elevated", "name": "Maya"}), b'{"allowed": false}', b""):
        answer = gp.read_answer(status, b)
        assert answer is gp.UNAVAILABLE and not answer.elevated


BAD_BODIES = [
    b"", b"ok", b"[]", b'"ok"', b"null", b"true", b"1", b"{}", b"\xff\xfe{}",
    b'{"allowed": true, "access": "elevated", "name": null',            # cut short
    body({"allowed": "true", "access": "elevated", "name": None}),
    body({"allowed": 1, "access": "elevated", "name": None}),
    body({"allowed": None}), body({"allowed": "false"}), body({"allowed": 0}),
    body({"allowed": True}),                                             # no level
    body({"allowed": True, "name": None}),
    body({"allowed": True, "access": "elevated"}),                       # no name key
    body({"allowed": True, "access": "admin", "name": None}),            # unknown level
    body({"allowed": True, "access": "Elevated", "name": None}),
    body({"allowed": True, "access": "elevated ", "name": None}),
    body({"allowed": True, "access": None, "name": None}),
    body({"allowed": True, "access": ["elevated"], "name": None}),
    body({"allowed": True, "access": "elevated", "name": 5}),            # name a number
    body({"allowed": True, "access": "elevated", "name": True}),
    body({"allowed": True, "access": "elevated", "name": ["Maya"]}),
    body({"allowed": True, "access": "elevated", "name": {"first": "Maya"}}),
    body({"allowed": True, "access": "elevated", "name": None, "admin": True}),   # not exactly the shape
    body({"allowed": False, "access": "elevated"}),
    body({"allowed": False, "reason": "revoked"}),
    b'{"allowed": false, "allowed": true, "access": "elevated", "name": null}',  # a key twice
    b'{"allowed": true, "access": "elevated", "access": "standard", "name": null}',
    body({"allowed": True, "access": "elevated", "name": "x" * 2_000_000}),  # 2 MB
    body({"allowed": True, "access": "elevated", "name": None}) + b" " * 5000,
]


@pytest.mark.parametrize("raw", BAD_BODIES)
def test_a_body_of_the_wrong_shape_is_unavailable_never_a_pass(raw):
    answer = gp.read_answer(200, raw)
    assert answer is gp.UNAVAILABLE and not answer.elevated and answer.guest_name is None


def test_the_body_limit():
    exact = body({"allowed": True, "access": "elevated", "name": None})
    padded = exact + b" " * (gp.MAX_ANSWER - len(exact))
    assert len(padded) == gp.MAX_ANSWER == 4096
    assert gp.read_answer(200, padded).elevated
    assert gp.read_answer(200, padded + b" ") is gp.UNAVAILABLE


# --- the guest's name from the portal ---------------------------------------------------------
@pytest.mark.parametrize("given,name", [
    ("Maya Chen", "Maya Chen"),
    ("maya", "maya"),
    ("Zoë 🎉", "Zoë 🎉"),                                                 # UTF-8, an emoji
    ("Zoe\u0308", "Zoë"),                                                # combined to one character
    ("\u202enehC ayaM", "nehC ayaM"),                                    # a bidi override is dropped
    ("\u2066Maya\u2069\u200b", "Maya"),                                  # isolates, zero-width space
    ("Maya\x07\x1b[31m\x00", "Maya[31m"),                                # control characters dropped
    ("  Maya\n\r\tChen\xa0\u2028x ", "Maya Chen x"),                     # breaks and odd spaces: one space
    ("<img src=x>", "<img src=x>"),                                     # plain text, shown as such
    ("<img src=x onerror=alert(1)>", "<img src=x"),                     # cut at a word
    ("Maximilian Alexander Habsburg", "Maximilian Alexander"),
    ("Maximilian Alexander von Habsburg", "Maximilian Alexander von"),  # ends on a word
    ("A" * 30, "A" * 24),                                               # one long word: cut
    ("abcdefghijklmnopqrstuvw xyz", "abcdefghijklmnopqrstuvw"),         # the 24th is a space
])
def test_the_name_is_cleaned_for_display(given, name):
    got = gp.clean_name(given)
    assert got == name
    assert len(got) <= gp.NAME_LENGTH and all(c.isprintable() for c in got) and got == got.strip()
    answer = gp.read_answer(200, body({"allowed": True, "access": "standard", "name": given}))
    assert answer == Answer(Verdict.ALLOWED, "standard", name)


@pytest.mark.parametrize("given", [None, "", "   ", "\u202e\u200b", " \n", "A" * 1025])
def test_nothing_to_show_is_no_name_and_still_a_pass(given):
    assert gp.clean_name(given) is None
    answer = gp.read_answer(200, body({"allowed": True, "access": "elevated", "name": given}))
    assert answer == Answer(Verdict.ALLOWED, "elevated", None) and answer.elevated


def test_a_phone_outside_the_guest_networks_gets_no_name():
    # the portal identified no device there: a name in that answer is not used
    answer = gp.read_answer(200, body({"allowed": True, "access": "outside-untrusted-networks",
                                       "name": "Maya Chen"}))
    assert answer == Answer(Verdict.ALLOWED, "outside-untrusted-networks", None)
    assert not answer.elevated


def test_only_an_allowed_elevated_answer_is_elevated():
    assert Answer(Verdict.ALLOWED, "elevated").elevated
    assert not Answer(Verdict.DENIED, "elevated").elevated
    assert not Answer(Verdict.UNAVAILABLE, "elevated").elevated
    assert not Answer(Verdict.ALLOWED, "standard").elevated
    assert not Answer(Verdict.ALLOWED).elevated


# --- the request -------------------------------------------------------------------------------
class FakeHTTP:
    """Stands in for aiohttp.ClientSession: records how it was made and what was asked."""

    def __init__(self, status=200, raw=b'{"allowed": true, "access": "elevated", "name": "Maya"}',
                 chunk=7):
        self.status, self.raw, self.chunk = status, raw, chunk
        self.made: list = []
        self.calls: list = []
        self.closed = False

    def __call__(self, **kw):
        self.made.append(kw)
        return self

    def get(self, url, **kw):
        self.calls.append((url, kw))
        fake = self

        class Response:
            status = fake.status

            class content:
                @staticmethod
                async def iter_chunked(n):
                    for i in range(0, len(fake.raw), fake.chunk):
                        yield fake.raw[i:i + fake.chunk]

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False
        return Response()

    async def close(self):
        self.closed = True


@pytest.fixture
def fake_http(monkeypatch):
    import aiohttp
    http = FakeHTTP()
    monkeypatch.setattr(aiohttp, "ClientSession", http)
    return http


def real_gate(**kw):
    return PortalGate(gp.PortalConfig("http://portal.example:8080", TOKEN, **kw))


async def test_the_request_carries_the_token_and_the_address_and_nothing_else(fake_http):
    gate = real_gate()
    answer = await gate.check("10.0.20.5")
    assert answer == Answer(Verdict.ALLOWED, "elevated", "Maya")
    [(url, kw)] = fake_http.calls
    assert str(url) == "http://portal.example:8080/auth/lookup?ip=10.0.20.5"
    assert kw == {"headers": {"Authorization": f"Bearer {TOKEN}"}, "allow_redirects": False}
    [made] = fake_http.made
    assert made["trust_env"] is False and made["headers"] == {"User-Agent": "Couchside"}
    import aiohttp
    assert isinstance(made["cookie_jar"], aiohttp.DummyCookieJar)
    await gate.close()
    assert fake_http.closed


async def test_an_ipv6_phone_is_asked_about_url_encoded(fake_http):
    gate = real_gate()
    await gate.check("2001:db8:20::5")
    [(url, kw)] = fake_http.calls
    assert str(url) == "http://portal.example:8080/auth/lookup?ip=2001%3Adb8%3A20%3A%3A5"
    assert "X-Forwarded-For" not in kw["headers"]


async def test_a_long_body_is_not_read_to_the_end(fake_http):
    fake_http.raw = body({"allowed": True, "access": "elevated", "name": "x" * 2_000_000})
    fake_http.chunk = 1024
    assert await real_gate().check("10.0.20.5") is gp.UNAVAILABLE


@pytest.mark.parametrize("status,raw", [(401, b""), (404, b"Not Found"), (503, b'{"allowed": true}'),
                                        (302, b""), (200, b"[]")])
async def test_failed_requests_are_unavailable(fake_http, status, raw):
    fake_http.status, fake_http.raw = status, raw
    assert (await real_gate().check("10.0.20.5")).verdict is Verdict.UNAVAILABLE


async def test_the_token_is_never_logged(fake_http, caplog):
    caplog.set_level("DEBUG")
    gate = real_gate()
    await gate.check("10.0.20.5")
    fake_http.raw = b'{"allowed": false}'
    await gate.check("10.0.20.6")

    async def boom(ip):
        raise OSError(f"cannot connect with Bearer {TOKEN}")   # even an error that names it
    gate.ask = boom
    await gate.check("10.0.20.7")
    assert caplog.records and TOKEN not in caplog.text and "Maya" not in caplog.text


# --- remembered passes, shared and bounded checks ---------------------------------------------
class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


def gate_with(answers, **kw):
    """A gate whose portal answers from `answers` (ip -> Answer, or an exception to raise)."""
    asked = []
    clock = Clock()

    async def ask(ip):
        asked.append(ip)
        a = answers[ip]
        if isinstance(a, BaseException):
            raise a
        return a
    cfg = gp.PortalConfig(gp.DEFAULT_URL, TOKEN, timeout=kw.pop("timeout", 1.0))
    return PortalGate(cfg, clock=clock, ask=ask, **kw), asked, clock


async def test_a_pass_is_remembered_for_a_few_seconds_only():
    gate, asked, clock = gate_with({"10.0.20.5": Answer(Verdict.ALLOWED, "standard")})
    assert (await gate.check("10.0.20.5")).verdict is Verdict.ALLOWED
    clock.now += gp.CACHE_SECONDS - 0.1
    assert (await gate.check("10.0.20.5")).verdict is Verdict.ALLOWED
    assert asked == ["10.0.20.5"]
    clock.now += 0.2
    await gate.check("10.0.20.5")
    assert asked == ["10.0.20.5"] * 2
    await gate.check("10.0.20.5", fresh=True)          # a join or a new address: always asked
    assert len(asked) == 3
    assert gp.CACHE_SECONDS <= 10


@pytest.mark.parametrize("access", ["standard", "elevated", "outside-untrusted-networks"])
async def test_a_remembered_pass_keeps_its_level_but_no_name(access):
    answers = {"10.0.20.5": Answer(Verdict.ALLOWED, access, "Maya Chen")}
    gate, asked, _ = gate_with(answers)
    assert (await gate.check("10.0.20.5", fresh=True)).guest_name == "Maya Chen"
    remembered = await gate.check("10.0.20.5")
    assert remembered == Answer(Verdict.ALLOWED, access) and remembered.guest_name is None
    assert remembered.elevated is (access == "elevated")
    assert len(asked) == 1
    answers["10.0.20.5"] = gp.DENIED                                    # revoked
    assert (await gate.check("10.0.20.5", fresh=True)).guest_name is None


async def test_a_fresh_answer_replaces_the_remembered_level():
    answers = {"10.0.20.5": Answer(Verdict.ALLOWED, "elevated")}
    gate, _, clock = gate_with(answers)
    await gate.check("10.0.20.5")
    answers["10.0.20.5"] = Answer(Verdict.ALLOWED, "standard")         # demoted in the portal
    assert (await gate.check("10.0.20.5")).elevated                      # within the 5 s pass
    clock.now += gp.CACHE_SECONDS + 0.1
    assert not (await gate.check("10.0.20.5")).elevated
    assert not (await gate.check("10.0.20.5")).elevated                  # and remembered as such


async def test_denials_and_failures_are_never_remembered_and_end_a_pass():
    answers = {"10.0.20.5": Answer(Verdict.ALLOWED, "standard")}
    gate, asked, _ = gate_with(answers)
    await gate.check("10.0.20.5")
    answers["10.0.20.5"] = gp.DENIED
    assert (await gate.check("10.0.20.5", fresh=True)).verdict is Verdict.DENIED
    answers["10.0.20.5"] = Answer(Verdict.ALLOWED, "standard")
    # the denial wiped the pass: asked again, not answered from memory
    assert (await gate.check("10.0.20.5")).verdict is Verdict.ALLOWED and len(asked) == 3
    for failure in (gp.UNAVAILABLE, OSError("refused"), ValueError("garbage")):
        answers["10.0.20.5"] = failure
        assert (await gate.check("10.0.20.5", fresh=True)).verdict is Verdict.UNAVAILABLE
        assert (await gate.check("10.0.20.5")).verdict is Verdict.UNAVAILABLE   # not a pass


async def test_a_slow_portal_is_unavailable_after_the_timeout():
    gate, _, _ = gate_with({}, timeout=0.05)

    async def slow(ip):
        await asyncio.sleep(5)
    gate.ask = slow
    loop = asyncio.get_running_loop()
    start = loop.time()
    assert (await gate.check("10.0.20.5")).verdict is Verdict.UNAVAILABLE
    assert loop.time() - start < 1


async def test_checks_of_one_address_share_a_request_and_many_addresses_are_bounded():
    release = asyncio.Event()
    asked = []

    async def ask(ip):
        asked.append(ip)
        await release.wait()
        return Answer(Verdict.ALLOWED, "standard")
    gate = PortalGate(gp.PortalConfig(gp.DEFAULT_URL, TOKEN, timeout=2), ask=ask)
    same = [asyncio.ensure_future(gate.check("10.0.20.5")) for _ in range(5)]
    others = [asyncio.ensure_future(gate.check(f"10.0.21.{i}")) for i in range(gp.MAX_IN_FLIGHT - 1)]
    await asyncio.sleep(0.01)
    # every slot is taken: one more address is told "unavailable" at once, not queued
    assert (await gate.check("10.0.22.1")).verdict is Verdict.UNAVAILABLE
    release.set()
    assert all(a.verdict is Verdict.ALLOWED for a in await asyncio.gather(*same, *others))
    assert asked.count("10.0.20.5") == 1 and len(asked) == gp.MAX_IN_FLIGHT
    assert gate._in_flight == {}


async def test_old_passes_are_dropped_when_many_build_up():
    gate, _, clock = gate_with({})

    async def ok(ip):
        return Answer(Verdict.ALLOWED, "standard")
    gate.ask = ok
    for i in range(513):
        await gate.check(f"10.1.{i // 250}.{i % 250}")
        clock.now += 0.1          # the first ones expire while the rest are checked
    assert 0 < len(gate._passed) < 513


async def test_a_broken_configuration_lets_nobody_in_and_asks_nobody(fake_http):
    gate = PortalGate(None)
    assert (await gate.check("10.0.20.5")).verdict is Verdict.UNAVAILABLE
    assert gate.client_ip("10.0.20.5", ["1.2.3.4"]) == "10.0.20.5"
    await gate.close()                 # nothing was opened
    assert fake_http.calls == [] and fake_http.made == []


async def test_check_on_without_a_token_asks_nobody(fake_http):
    """What the TV builds when the check is on and no token is saved."""
    with pytest.raises(ValueError):
        gp.config_from_settings(config_settings(), None)
    gate = PortalGate(None)
    for ip in ("10.0.20.5", "10.0.20.5", "2001:db8:20::5"):
        assert await gate.check(ip, fresh=True) is gp.UNAVAILABLE
    assert fake_http.calls == [] and fake_http.made == []


def test_client_ip_uses_the_configured_proxies():
    gate = PortalGate(gp.PortalConfig(gp.DEFAULT_URL, TOKEN, trusted_proxies=PROXY))
    assert gate.client_ip("192.0.2.10", ["10.0.20.5"]) == "10.0.20.5"
    assert gate.client_ip("10.0.20.6", ["10.0.20.5"]) == "10.0.20.6"
