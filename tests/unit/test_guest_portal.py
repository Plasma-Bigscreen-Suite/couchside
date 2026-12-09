"""The guest Wi-Fi portal check's logic: settings, who the client is, what an answer means, and
the remembered passes. No network here (tests/component/test_guest_portal_server.py has that)."""

import asyncio
import ipaddress
from types import SimpleNamespace as NS

import pytest

from couchside.core import guest_portal as gp
from couchside.core.guest_portal import Answer, PortalGate, Verdict
from couchside.core.settings import AppSettings, load_settings, save_settings

PROXY = gp.parse_networks("192.0.2.10, 10.9.0.0/16, 2001:db8:ffff::/48")


# --- settings ------------------------------------------------------------------------------
def test_defaults_are_off_with_the_documented_urls():
    st = AppSettings()
    assert st.guest_portal_enabled is False
    assert st.guest_portal_url == gp.DEFAULT_URL == "http://guest-wifi-portal:8080"
    assert st.guest_portal_access == "standard" and st.guest_portal_timeout == 3
    assert st.guest_trusted_proxies == ""
    assert gp.config_from_settings(st) is None                  # off: nothing to ask
    assert gp.verify_url(gp.DEFAULT_URL, "standard") == \
        "http://guest-wifi-portal:8080/auth/verify?required_access=standard"
    assert gp.verify_url(gp.DEFAULT_URL, "elevated") == \
        "http://guest-wifi-portal:8080/auth/verify?required_access=elevated"


def test_settings_round_trip(tmp_path):
    path = tmp_path / "settings.json"
    st = AppSettings(guest_portal_enabled=True, guest_portal_url="https://portal.example:8443",
                     guest_portal_access="elevated", guest_portal_timeout=5,
                     guest_trusted_proxies="192.0.2.10")
    save_settings(st, path)
    back = load_settings(path)
    assert (back.guest_portal_enabled, back.guest_portal_url, back.guest_portal_access,
            back.guest_portal_timeout, back.guest_trusted_proxies) == \
        (True, "https://portal.example:8443", "elevated", 5, "192.0.2.10")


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
    ("http://portal.example/auth/verify", "no path"), ("http://portal.example?x=1", "no path"),
    ("http://portal.example#frag", "no path"), ("http://portal.example?", "no path"),
    ("http://portal example", "spaces"), ("http://portal.example:99999", "valid URL"),
    ("http://:8080", "host name"), ("http://portal\x00.example", "spaces"),
])
def test_portal_url_refused(bad, why):
    with pytest.raises(ValueError, match=why):
        gp.normalize_url(bad)


def test_verify_url_takes_only_the_two_levels():
    with pytest.raises(ValueError):
        gp.verify_url(gp.DEFAULT_URL, "admin")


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
            "guest_portal_access": "elevated", "guest_portal_timeout": 2,
            "guest_trusted_proxies": "192.0.2.10"}
    return NS(**{**base, **kw})


def test_config_from_settings():
    cfg = gp.config_from_settings(config_settings())
    assert cfg.url == "http://portal.example:8080/auth/verify?required_access=elevated"
    assert cfg.timeout == 2.0 and cfg.trusted_proxies == (ipaddress.ip_network("192.0.2.10/32"),)
    assert gp.config_from_settings(config_settings(guest_portal_url="", guest_trusted_proxies="")).url \
        == "http://guest-wifi-portal:8080/auth/verify?required_access=elevated"


@pytest.mark.parametrize("bad", [{"guest_portal_access": "admin"}, {"guest_portal_timeout": 60},
                                 {"guest_portal_url": "ftp://x"}, {"guest_trusted_proxies": "nope"}])
def test_hand_edited_bad_settings_do_not_validate(bad):
    with pytest.raises(ValueError):
        gp.config_from_settings(config_settings(**bad))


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
@pytest.mark.parametrize("status,statement,verdict", [
    (200, "standard", Verdict.ALLOWED), (200, "elevated", Verdict.ALLOWED),
    (200, "outside-untrusted-networks", Verdict.ALLOWED),
    (200, None, Verdict.UNAVAILABLE),               # some other web server said 200
    (200, "admin", Verdict.UNAVAILABLE),
    (403, None, Verdict.DENIED), (403, "standard", Verdict.DENIED),
    (400, None, Verdict.UNAVAILABLE), (401, None, Verdict.UNAVAILABLE), (404, None, Verdict.UNAVAILABLE),
    (500, None, Verdict.UNAVAILABLE), (502, None, Verdict.UNAVAILABLE), (503, None, Verdict.UNAVAILABLE),
    (301, None, Verdict.UNAVAILABLE), (302, None, Verdict.UNAVAILABLE), (307, None, Verdict.UNAVAILABLE),
    (204, None, Verdict.UNAVAILABLE),
])
def test_classify(status, statement, verdict):
    answer = gp.classify(status, statement)
    assert answer.verdict is verdict
    assert answer.portal_statement == (statement if verdict is Verdict.ALLOWED else None)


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
    cfg = gp.PortalConfig(gp.DEFAULT_URL, timeout=kw.pop("timeout", 1.0))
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
    gate = PortalGate(gp.PortalConfig(gp.DEFAULT_URL, timeout=2), ask=ask)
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


async def test_a_broken_configuration_lets_nobody_in():
    gate = PortalGate(None)
    assert (await gate.check("10.0.20.5")).verdict is Verdict.UNAVAILABLE
    assert gate.client_ip("10.0.20.5", ["1.2.3.4"]) == "10.0.20.5"
    await gate.close()                 # nothing was opened


def test_client_ip_uses_the_configured_proxies():
    gate = PortalGate(gp.PortalConfig(gp.DEFAULT_URL, trusted_proxies=PROXY))
    assert gate.client_ip("192.0.2.10", ["10.0.20.5"]) == "10.0.20.5"
    assert gate.client_ip("10.0.20.6", ["10.0.20.5"]) == "10.0.20.6"


# --- the guest's name from the portal ---------------------------------------------------------
@pytest.mark.parametrize("header,name", [
    ("Maya%20Chen", "Maya Chen"),
    ("maya", "maya"),
    ("Zo%C3%AB%20%F0%9F%8E%89", "Zoë 🎉"),                               # UTF-8, an emoji
    ("Zoe%CC%88", "Zoë"),                                               # combined to one character
    ("%E2%80%AEnehC%20ayaM", "nehC ayaM"),                              # a bidi override is dropped
    ("%E2%81%A6Maya%E2%81%A9%E2%80%8B", "Maya"),                        # isolates, zero-width space
    ("Maya%07%1B%5B31m%00", "Maya[31m"),                                # control characters dropped
    ("%20%20Maya%0A%0D%09Chen%C2%A0%E2%80%A8x%20", "Maya Chen x"),      # breaks and odd spaces: one space
    ("%3Cimg%20src%3Dx%20onerror%3Dalert(1)%3E", None),                 # "(" isn't percent-encoded: strict
    ("%3Cimg%20src%3Dx%3E", "<img src=x>"),                             # plain text, shown as such
    ("Maximilian%20Alexander%20Habsburg", "Maximilian Alexander"),      # cut at a word
    ("Maximilian%20Alexander%20von%20Habsburg", "Maximilian Alexander von"),  # ends on a word
    ("A" * 30, "A" * 24),                                               # one long word: cut
    ("abcdefghijklmnopqrstuvw%20xyz", "abcdefghijklmnopqrstuvw"),       # the 24th is a space
])
def test_guest_name_is_decoded_and_cleaned(header, name):
    got = gp.guest_name([header])
    assert got == name
    if got is not None:
        assert len(got) <= gp.NAME_LENGTH and all(c.isprintable() for c in got) and got == got.strip()


@pytest.mark.parametrize("values", [
    [], ["Maya%20Chen", "Maya%20Chen"],              # none, or more than one
    [""], ["   "], ["%E2%80%AE%E2%80%8B"], ["%20%0A"],  # nothing left to show
    ["Maya Chen"], ["Maya+Chen"], ["Maya%2"], ["%ZZ"], ["%"], ["Maya%"],  # not strictly encoded
    ["%FF"], ["Maya%C3"], ["%C0%AE"], ["%ED%A0%80"],  # not UTF-8 (overlong, a surrogate)
    ["Zoë"],                                        # raw non-ASCII
    ["A" * 1025],                                   # absurdly long
    [None], [b"Maya"],
])
def test_malformed_guest_name_is_no_name(values):
    assert gp.guest_name(values) is None


def test_name_only_comes_with_a_pass_for_an_identified_device():
    name = ["Maya%20Chen"]
    assert gp.classify(200, "standard", name) == Answer(Verdict.ALLOWED, "standard", "Maya Chen")
    assert gp.classify(200, "elevated", name).guest_name == "Maya Chen"
    assert gp.classify(200, "standard").guest_name is None          # a portal that sends none
    # a client outside the guest networks wasn't identified: a name there is ignored
    assert gp.classify(200, "outside-untrusted-networks", name) == \
        Answer(Verdict.ALLOWED, "outside-untrusted-networks", None)
    assert gp.classify(403, "standard", name) is gp.DENIED
    assert gp.classify(200, None, name) is gp.UNAVAILABLE
    assert gp.classify(503, None, name) is gp.UNAVAILABLE
    # a malformed name is no name, and still a pass: the name never decides access
    assert gp.classify(200, "standard", ["%FF"]) == Answer(Verdict.ALLOWED, "standard", None)


async def test_a_remembered_pass_has_no_name():
    answers = {"10.0.20.5": Answer(Verdict.ALLOWED, "standard", "Maya Chen")}
    gate, asked, _ = gate_with(answers)
    assert (await gate.check("10.0.20.5", fresh=True)).guest_name == "Maya Chen"
    assert (await gate.check("10.0.20.5")) == Answer(Verdict.ALLOWED)   # from memory: no name kept
    assert len(asked) == 1
    answers["10.0.20.5"] = gp.DENIED                                    # revoked
    assert (await gate.check("10.0.20.5", fresh=True)).guest_name is None
