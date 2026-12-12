"""The real guest server checking guests with a guest Wi-Fi portal over HTTP (tests/fake_portal.py,
which answers as the real portal's /auth/lookup does), both on 127.0.0.1.

The test client plays the phone. To give phones guest-network addresses (10.0.20.x), most tests
tell Couchside to trust 127.0.0.1 as its reverse proxy and send X-Forwarded-For as that proxy
would; the fake portal has 127.0.0.1 in its lookup networks (Couchside's own address when it
asks), and Couchside holds the fake portal's lookup token."""

import asyncio
import time
from types import SimpleNamespace as NS
from urllib.parse import parse_qsl

import pytest
from aiohttp.test_utils import TestClient, TestServer

from couchside.core import guest_portal as gp
from couchside.core.guest_portal import PortalGate
from couchside.core.guest_server import GuestServer
from couchside.core.guests import GuestRules, GuestSession
from tests.conftest import free_port
from tests.fake_portal import TOKEN, FakePortal
from tests.unit.test_admin_actions import Host
from tests.unit.test_guest_actions import FakeMusic, FakePlayers, FakeQueues, item

DEV, DEV2 = "device-abcdef12", "device-zyxwvu98"
PHONE, PHONE2, LAN_PHONE = "10.0.20.5", "10.0.20.6", "192.168.1.50"
UNAVAILABLE = "Guest verification is unavailable"


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
async def portal():
    p = await FakePortal().start()
    yield p
    await p.stop()


@pytest.fixture
async def env(tmp_path, portal):
    page = tmp_path / "guest.html"
    page.write_text("<html>guest page</html>")
    session = GuestSession(GuestRules(skips=3))
    queues = FakeQueues([item("cur", "Now"), item("next", "Next")])
    client = NS(player_queues=queues, players=FakePlayers(queues), music=FakeMusic(),
                server_info=NS(base_url="http://ma:8095"))
    clock = Clock()
    state = NS(gate=None, closing=set())
    host = Host()

    def use(token=TOKEN, timeout=2.0, proxies="127.0.0.1", url=None):
        if state.gate is not None:
            state.closing.add(asyncio.ensure_future(state.gate.close()))
        cfg = gp.PortalConfig(url or portal.url, token, timeout, gp.parse_networks(proxies))
        state.gate = PortalGate(cfg, clock=clock)
        return state.gate

    use()
    events = []
    server = GuestServer(lambda: session, lambda: (client, "tvqueue", "tv"), page_path=page,
                         clock=lambda: 1000.0, get_admin_host=host.host,
                         on_admin_event=lambda kind, name: events.append(kind),
                         get_portal=lambda: state.gate)
    tc = TestClient(TestServer(server.app))
    await tc.start_server()
    yield NS(tc=tc, session=session, portal=portal, clock=clock, use=use, state=state, host=host,
             base=f"/g/{session.token}/", client=client, events=events)
    await tc.close()
    await server.stop()
    if state.gate is not None:
        await state.gate.close()


async def post(env, path, phone=PHONE, dev=DEV, headers=None, **body):
    h = {"X-Forwarded-For": phone} if phone else {}
    r = await env.tc.post(env.base + "api/" + path, json={"deviceId": dev, **body},
                          headers={**h, **(headers or {})})
    return r.status, await r.json()


async def get(env, path, phone=PHONE, dev=DEV, **params):
    r = await env.tc.get(env.base + "api/" + path, params={"deviceId": dev, **params},
                         headers={"X-Forwarded-For": phone})
    return r.status, await r.json()


async def join(env, phone=PHONE, dev=DEV, name="Sam", headers=None):
    return await post(env, "join", phone=phone, dev=dev, headers=headers, name=name)


def sent_ip(req):
    """The address Couchside asked about (the one `ip` parameter)."""
    [(key, value)] = parse_qsl(req["query"], strict_parsing=True)
    assert key == "ip"
    return value


def lookups(env):
    assert all(r.get("path") != "/auth/verify" for r in env.portal.requests)   # never ForwardAuth's
    return [r for r in env.portal.requests if r.get("path") == "/auth/lookup"]


# --- joining ---------------------------------------------------------------------------------
async def test_registered_standard_phone_joins_and_only_its_address_and_the_token_go_to_the_portal(env):
    env.portal.devices[PHONE] = "standard"
    status, body = await join(env, headers={
        "Cookie": "session=secret", "Authorization": "Bearer guest", "X-Real-IP": "10.0.20.99",
        "Forwarded": "for=10.0.20.98", "X-Forwarded-Host": "evil.example", "Referer": "http://x/",
        "X-Custom": "1"})
    assert status == 200 and body == {"name": "Sam"}
    assert env.session.guests[DEV].verified_ip == PHONE and not env.session.guests[DEV].admin
    [req] = lookups(env)
    assert (req["method"], req["path"], req["query"]) == ("GET", "/auth/lookup", f"ip={PHONE}")
    sent = {k.lower(): v for k, v in req["headers"].items()}
    assert sent["authorization"] == f"Bearer {TOKEN}" and sent["user-agent"] == "Couchside"
    assert not {"cookie", "x-forwarded-for", "x-real-ip", "forwarded", "x-forwarded-host", "referer",
                "x-custom"} & set(sent)
    # nothing of the guest's body or query either
    assert "Sam" not in str(req) and DEV not in str(req)


async def test_the_token_never_reaches_a_phone_or_the_log(env, caplog):
    caplog.set_level("DEBUG")
    env.portal.devices[PHONE] = "elevated"
    env.portal.names[PHONE] = "Maya Chen"
    answers = [await name_of(env), await join(env, name=""), await get(env, "state")]
    env.portal.mode = "down"
    env.clock.now += gp.CACHE_SECONDS + 0.1
    answers.append(await post(env, "add", uri="x://t/1"))
    env.use(token="wrong-token-0123456789abcdefghijklmn")
    answers.append(await join(env, phone=PHONE2, dev=DEV2, name="Eli"))
    page = await env.tc.get(env.base)
    assert TOKEN not in str(answers) and TOKEN not in await page.text()
    assert TOKEN not in caplog.text


async def test_unregistered_phone_is_denied_and_does_not_join(env):
    status, body = await join(env)
    assert status == 403 and body["code"] == "portal_denied" and body["error"] == gp.DENIED_MESSAGE
    assert env.session.guests == {}


async def test_an_ipv6_phone_is_asked_about_by_its_address(env):
    phone6 = "2001:db8:20::5"
    env.portal.devices[phone6] = "standard"
    assert (await join(env, phone="2001:DB8:20:0::5"))[0] == 200
    [req] = lookups(env)
    assert req["query"] == "ip=2001%3Adb8%3A20%3A%3A5" and sent_ip(req) == phone6
    assert env.session.guests[DEV].verified_ip == phone6


async def test_phones_outside_the_guest_networks_join_as_plain_guests(env):
    status, _ = await join(env, phone=LAN_PHONE)
    assert status == 200
    _, st = await get(env, "state", phone=LAN_PHONE)
    assert "outside" not in str(st) and st["admin"] is False
    assert [sent_ip(r) for r in lookups(env)] == [LAN_PHONE]


async def test_unavailable_then_retry(env):
    env.portal.devices[PHONE] = "standard"
    env.portal.mode = "down"
    status, body = await join(env)
    assert status == 503 and body == {"error": UNAVAILABLE, "code": "verification_unavailable"}
    assert env.session.guests == {}
    env.portal.mode = ""
    assert (await join(env))[0] == 200            # Try again


@pytest.mark.parametrize("mode", ["down", "error", "redirect"])
async def test_every_other_answer_is_unavailable(env, mode):
    env.portal.devices[PHONE] = "standard"
    env.portal.mode = mode
    status, body = await join(env)
    assert (status, body["code"], body["error"]) == (503, "verification_unavailable", UNAVAILABLE)
    assert env.session.guests == {}
    assert [r["path"] for r in env.portal.requests] == ["/auth/lookup"]     # a redirect isn't followed


@pytest.mark.parametrize("answer", [
    (200, b"ok"), (200, b"[]"), (200, b'"ok"'),
    (200, b'{"allowed": "true", "access": "standard", "name": null}'),
    (200, b'{"allowed": true}'), (200, b'{"allowed": true, "access": "admin", "name": null}'),
    (200, b'{"allowed": true, "access": "standard", "name": 5}'),
    (200, b'{"allowed": true, "access": "elevated", "name": "' + b"x" * 2_000_000 + b'"}'),
    (401, b""), (403, b"Forbidden"), (404, b""), (400, b""), (503, b'{"allowed": true}'),
    (201, b'{"allowed": true, "access": "standard", "name": null}'),
])
async def test_an_answer_of_any_other_shape_is_unavailable(env, answer):
    env.portal.answer = answer
    status, body = await join(env)
    assert (status, body["code"]) == (503, "verification_unavailable")
    assert env.session.guests == {}


async def test_a_wrong_or_missing_token_or_a_portal_without_the_endpoint_is_unavailable(env, portal):
    portal.devices[PHONE] = "elevated"
    for token in ("wrong-token-0123456789abcdefghijklmn", " "):
        env.use(token=token)
        assert (await join(env))[1]["code"] == "verification_unavailable"
    env.use()
    portal.networks = []                  # the TV is missing from GUEST_LOOKUP_NETWORKS ...
    assert (await join(env))[1]["code"] == "verification_unavailable"
    portal.networks, portal.token = [__import__("ipaddress").ip_network("127.0.0.1/32")], ""
    assert (await join(env))[1]["code"] == "verification_unavailable"     # ... or the endpoint is off
    assert env.session.guests == {}
    portal.token = TOKEN
    assert (await join(env))[0] == 200


async def test_a_slow_portal_times_out_and_other_phones_do_not_wait_in_line(env):
    env.use(timeout=0.3)
    env.portal.mode, env.portal.delay = "slow", 3
    start = time.monotonic()
    results = await asyncio.gather(*(join(env, phone=f"10.0.20.{i}", dev=f"device-phone{i:04d}", name=f"P{i}")
                                     for i in range(10, 16)))
    assert time.monotonic() - start < 0.3 * 2.5
    assert all(s == 503 and b["error"] == UNAVAILABLE for s, b in results)


async def test_a_portal_that_is_not_there_or_not_http(env):
    env.use(url=f"http://127.0.0.1:{free_port()}")
    assert (await join(env))[1]["code"] == "verification_unavailable"
    env.use(url=await env.portal.garbage())
    assert (await join(env))[1]["code"] == "verification_unavailable"
    assert env.session.guests == {}


async def test_check_on_without_a_token_lets_nobody_in_and_asks_nobody(env):
    env.state.gate = PortalGate(None)      # what the TV builds when no token is saved
    env.portal.devices[PHONE] = "elevated"
    assert (await join(env))[1]["code"] == "verification_unavailable"
    assert (await name_of(env))[1]["code"] == "verification_unavailable"
    assert env.portal.requests == [] and env.session.guests == {}


# --- whose address ---------------------------------------------------------------------------
async def test_forged_forwarding_headers_from_a_phone_are_dropped(env, portal):
    env.use(proxies="")                     # no trusted proxy: the socket's peer is the phone
    portal.untrusted.append(__import__("ipaddress").ip_network("127.0.0.0/8"))
    portal.devices[PHONE] = "elevated"      # the address the phone pretends to have
    status, body = await join(env, headers={"X-Real-IP": PHONE, "Forwarded": f"for={PHONE}"})
    assert status == 403 and body["code"] == "portal_denied"
    [req] = lookups(env)
    assert sent_ip(req) == "127.0.0.1"


async def test_proxy_chain_from_the_trusted_proxy(env):
    env.use(proxies="127.0.0.1, 10.9.0.0/16")
    env.portal.devices[PHONE] = "standard"
    assert (await join(env, phone=f"10.0.20.99, {PHONE}, 10.9.1.1"))[0] == 200
    assert sent_ip(lookups(env)[0]) == PHONE


async def test_a_trusted_proxy_that_names_nobody_gets_nobody_in(env):
    status, body = await join(env, phone=None)       # the proxy sent no X-Forwarded-For
    assert status == 503 and body["code"] == "verification_unavailable"
    assert (await join(env, phone="not-an-address"))[0] == 503
    assert lookups(env) == []


# --- after joining -----------------------------------------------------------------------------
async def test_actions_are_checked_again_and_a_pass_is_remembered_briefly(env):
    env.portal.devices[PHONE] = "standard"
    await join(env)
    assert (await get(env, "search", q="love"))[0] == 200
    assert (await post(env, "add", uri="x://t/1"))[0] == 200
    assert len(lookups(env)) == 1          # the join (always asked), then remembered for a moment
    env.clock.now += gp.CACHE_SECONDS + 0.1
    assert (await post(env, "skip", currentItemId=env.client.player_queues.current))[0] == 200
    assert len(lookups(env)) == 2


async def test_revoked_mid_session_loses_their_place(env):
    env.portal.devices[PHONE] = "standard"
    await join(env)
    await get(env, "search", q="love")
    del env.portal.devices[PHONE]           # the owner revokes the device in the portal
    env.clock.now += gp.CACHE_SECONDS + 0.1
    status, body = await post(env, "add", uri="x://t/1")
    assert status == 403 and body["code"] == "portal_denied"
    assert DEV not in env.session.guests
    status, body = await get(env, "state")
    assert status == 400 and "name first" in body["error"]
    assert (await join(env))[0] == 403      # and can't come back while the portal says no
    env.portal.devices[PHONE] = "standard"
    assert (await join(env))[0] == 200     # until the portal lets them in again


async def test_revoked_admin_loses_admin_too(env):
    env.portal.devices[PHONE] = "standard"
    await join(env)
    env.session.guests[DEV].admin = True
    del env.portal.devices[PHONE]
    env.clock.now += gp.CACHE_SECONDS + 0.1
    assert (await post(env, "admin/volume", level=10))[0] == 403
    assert DEV not in env.session.guests and env.host.calls == []


async def test_portal_outage_refuses_actions_but_keeps_the_guest(env):
    env.portal.devices[PHONE] = "standard"
    await join(env)
    env.portal.mode = "down"
    env.clock.now += gp.CACHE_SECONDS + 0.1
    for path, body in (("add", {"uri": "x://t/1"}), ("skip", {"currentItemId": "cur"}),
                       ("boost", {"itemId": "next"}), ("code", {"code": "123456"})):
        status, data = await post(env, path, **body)
        assert (status, data["error"]) == (503, UNAVAILABLE), path
    assert (await get(env, "search", q="x"))[0] == 503
    assert DEV in env.session.guests and env.session.guests[DEV].skips_used == 0
    # nothing reached Music Assistant
    assert env.client.player_queues.calls == [] and env.client.players.calls == [] \
        and env.client.music.calls == []
    assert (await get(env, "state"))[0] == 200            # still in the party
    env.portal.mode = ""
    assert (await get(env, "search", q="love"))[0] == 200


async def test_a_session_from_another_address_is_checked_for_that_address(env):
    env.portal.devices.update({PHONE: "standard", "10.0.20.7": "standard"})
    await join(env)
    # within the remembered pass for PHONE, but from a new address: asked about that one
    status, _ = await get(env, "search", phone="10.0.20.7", q="love")
    assert status == 200 and env.session.guests[DEV].verified_ip == "10.0.20.7"
    assert sent_ip(lookups(env)[-1]) == "10.0.20.7"
    status, body = await get(env, "search", phone=PHONE2, q="love")      # unregistered address
    assert status == 403 and body["code"] == "portal_denied" and DEV not in env.session.guests


async def test_disabled_check_makes_no_portal_requests(env):
    env.state.gate = None
    env.portal.mode = "down"
    assert (await join(env))[0] == 200
    assert (await get(env, "search", q="love"))[0] == 200
    assert (await post(env, "add", uri="x://t/1"))[0] == 200
    assert (await post(env, "skip", currentItemId="cur"))[0] == 200
    assert env.session.guests[DEV].verified_ip is None
    assert env.portal.requests == []


async def test_gate_request_itself(portal):
    """The gate against the fake portal without the guest server: the one URL, the one header."""
    portal.devices[PHONE] = "elevated"
    portal.names[PHONE] = "Maya Chen"
    portal.devices[PHONE2] = "standard"
    gate = PortalGate(gp.PortalConfig(portal.url, TOKEN, 2.0))
    try:
        answer = await gate.check(PHONE)
        assert answer == gp.Answer(gp.Verdict.ALLOWED, "elevated", "Maya Chen") and answer.elevated
        assert await gate.check(PHONE2) == gp.Answer(gp.Verdict.ALLOWED, "standard", None)
        assert (await gate.check("10.0.20.99")).verdict is gp.Verdict.DENIED
        assert await gate.check(LAN_PHONE) == gp.Answer(gp.Verdict.ALLOWED, "outside-untrusted-networks")
        assert [r["query"] for r in lookups(NS(portal=portal))] == \
            [f"ip={PHONE}", f"ip={PHONE2}", "ip=10.0.20.99", f"ip={LAN_PHONE}"]
    finally:
        await gate.close()
        await gate.close()     # twice is fine


async def test_changes_made_while_the_portal_is_asked_are_respected(env):
    env.portal.devices[PHONE] = "standard"
    await join(env)
    env.clock.now += gp.CACHE_SECONDS + 0.1

    async def host_removes_them(ip):
        env.session.remove(env.session.guests[DEV].public_id)
        return gp.Answer(gp.Verdict.ALLOWED, "standard")
    env.state.gate.ask = host_removes_them
    status, body = await post(env, "add", uri="x://t/1")
    assert status == 400 and "name first" in body["error"] and env.client.player_queues.calls == []

    async def guest_mode_restarts(ip):
        env.session.new_token()
        return gp.Answer(gp.Verdict.ALLOWED, "standard")
    env.state.gate.ask = guest_mode_restarts
    status, body = await join(env, dev=DEV2)
    assert status == 403 and "expired" in body["error"] and env.session.guests == {}


# --- the guest's name from the portal (GET api/name, and joining under it) --------------------
async def name_of(env, phone=PHONE, headers=None, **params):
    h = {"X-Forwarded-For": phone} if phone else {}
    r = await env.tc.get(env.base + "api/name", params=params, headers={**h, **(headers or {})})
    return r.status, await r.json()


def named(env, phone=PHONE, name="Maya Chen", level="standard"):
    env.portal.devices[phone] = level
    env.portal.names[phone] = name


async def test_a_named_phone_learns_its_name_and_joins_under_it(env):
    named(env)
    assert await name_of(env) == (200, {"name": "Maya Chen"})
    [req] = lookups(env)
    assert sent_ip(req) == PHONE and req["query"] == f"ip={PHONE}"
    status, body = await join(env, name="")
    assert (status, body) == (200, {"name": "Maya Chen"})
    guest = env.session.guests[DEV]
    assert guest.name_verified and guest.verified_ip == PHONE and not guest.admin
    assert len(lookups(env)) == 2                 # the join asked afresh
    _, st = await get(env, "state")
    assert st["admin"] is False and "elevated" not in str(st)


async def test_a_posted_name_never_replaces_the_portals(env):
    named(env)
    status, body = await join(env, name="Sam")
    assert (status, body) == (200, {"name": "Maya Chen"})
    status, body = await join(env, name="Someone Else")    # rejoining: still the portal's
    assert (status, body) == (200, {"name": "Maya Chen"})
    assert env.session.guests[DEV].name == "Maya Chen"


async def test_the_name_is_for_the_callers_own_address_only(env):
    named(env, PHONE2, "Eli")                       # someone else's phone, named
    env.portal.devices[PHONE] = "standard"          # this one: registered, no name
    # parameters and the phone's own forwarding headers don't choose whose name it is
    status, body = await name_of(env, ip=PHONE2, address=PHONE2, deviceId=DEV,
                                 headers={"X-Real-IP": PHONE2, "Forwarded": f"for={PHONE2}"})
    assert (status, body) == (200, {"name": None})
    assert [sent_ip(r) for r in lookups(env)] == [PHONE]
    # an X-Forwarded-For from a phone that isn't a trusted proxy names the phone's own socket
    env.use(proxies="")
    env.portal.untrusted.append(__import__("ipaddress").ip_network("127.0.0.0/8"))
    assert (await name_of(env, phone=PHONE2))[0] == 403          # 127.0.0.1 isn't registered
    assert sent_ip(lookups(env)[-1]) == "127.0.0.1"


async def test_no_name_without_a_pass(env):
    env.portal.names[PHONE] = "Maya Chen"           # a name on record, but not registered
    status, body = await name_of(env)
    assert status == 403 and body == {"error": gp.DENIED_MESSAGE, "code": "portal_denied"}
    status, body = await join(env, name="")
    assert status == 403 and env.session.guests == {}
    # a portal that names it on a refusal anyway: not the portal's answer, so no pass and no name
    env.portal.answer = (200, b'{"allowed": false, "name": "Maya Chen"}')
    status, body = await name_of(env)
    assert status == 503 and "name" not in body and "Maya" not in str(body)
    env.portal.answer = None
    env.portal.devices[PHONE] = "standard"
    env.portal.mode = "down"
    status, body = await name_of(env)
    assert status == 503 and body["code"] == "verification_unavailable" and "name" not in body
    env.portal.mode = ""
    assert await name_of(env) == (200, {"name": "Maya Chen"})


async def test_a_revoked_device_loses_its_name_with_its_place(env):
    named(env)
    assert (await join(env, name=""))[0] == 200
    del env.portal.devices[PHONE]                   # revoked in the portal
    assert (await name_of(env))[0] == 403           # asked afresh: no remembered name
    env.clock.now += gp.CACHE_SECONDS + 0.1
    assert (await post(env, "add", uri="x://t/1"))[0] == 403
    assert DEV not in env.session.guests


@pytest.mark.parametrize("name", [None, "", "  ", "\u200b\u202e"])
async def test_no_usable_name_keeps_the_name_field(env, name):
    named(env, name=name)
    assert await name_of(env) == (200, {"name": None})
    status, body = await join(env, name="")         # nothing typed, nothing from the portal
    assert status == 400 and "Enter a name" in body["error"] and env.session.guests == {}
    assert (await join(env, name="Sam"))[1] == {"name": "Sam"}    # typed, as before
    assert not env.session.guests[DEV].name_verified


async def test_a_name_that_is_not_text_is_not_a_pass(env):
    env.portal.answer = (200, b'{"allowed": true, "access": "standard", "name": ["Maya"]}')
    assert (await name_of(env))[0] == 503
    assert (await join(env, name="Sam"))[0] == 503 and env.session.guests == {}


async def test_hostile_names_arrive_as_plain_short_text(env):
    named(env, name="\u202e<b>Maya</b>\x07 and a very long tail")
    status, body = await name_of(env)
    assert status == 200 and body["name"] == "<b>Maya</b> and a very"     # the page shows it as text
    assert (await join(env, name=""))[1]["name"] == "<b>Maya</b> and a very"


async def test_phones_outside_the_guest_networks_get_no_name(env):
    env.portal.outside_name = "Maya Chen"           # even if the portal sent one there
    assert await name_of(env, phone=LAN_PHONE) == (200, {"name": None})
    assert (await join(env, phone=LAN_PHONE, name=""))[0] == 400
    assert (await join(env, phone=LAN_PHONE, name="Sam"))[0] == 200


async def test_typed_names_cannot_take_a_named_guests_name(env):
    named(env)
    await join(env, name="")
    env.portal.devices[PHONE2] = "standard"
    status, body = await join(env, phone=PHONE2, dev=DEV2, name="maya chen")
    assert status == 400 and "has that name" in body["error"] and DEV2 not in env.session.guests
    named(env, PHONE2, "Maya Chen")                 # her second phone: named by the portal too
    assert (await join(env, phone=PHONE2, dev=DEV2, name=""))[1] == {"name": "Maya Chen"}


async def test_a_name_survives_a_new_address_but_only_access_is_rechecked(env):
    named(env)
    named(env, PHONE2, "Eli")
    await join(env, name="")
    assert (await get(env, "search", phone=PHONE2, q="love"))[0] == 200
    assert env.session.guests[DEV].name == "Maya Chen"       # names are set when joining


async def test_name_with_the_check_off_asks_nobody(env):
    env.state.gate = None
    env.portal.names[PHONE] = "Maya Chen"
    assert await name_of(env) == (200, {"name": None})
    assert (await join(env, name=""))[0] == 400               # a name is needed, as before
    assert (await join(env, name="Sam"))[1] == {"name": "Sam"}
    assert env.portal.requests == []


async def test_name_needs_the_party_link_and_is_rate_limited(env):
    named(env)
    r = await env.tc.get(f"/g/{'x' * 16}/api/name", headers={"X-Forwarded-For": PHONE})
    assert r.status == 403 and lookups(env) == []
    statuses = [(await name_of(env))[0] for _ in range(12)]
    assert statuses[:10] == [200] * 10 and statuses[-1] == 429


async def test_names_and_addresses_are_not_logged(env, caplog):
    caplog.set_level("DEBUG")
    named(env, name="Maya Chen")
    await name_of(env)
    await join(env, name="")
    env.portal.mode = "down"
    await name_of(env)
    assert "Maya" not in caplog.text and PHONE not in caplog.text


# --- admin from the portal's level ------------------------------------------------------------
ADMIN_CALLS = (("admin/volume", {"level": 10}), ("admin/shuffle", {"on": True}),
               ("admin/guest", {"guestId": "x", "action": "reset"}),
               ("admin/autoplay/find", {"query": "mix"}),
               ("admin/autoplay", {"action": "remove", "uri": "x://playlist/1"}))


def later(env):
    """Past the remembered 5-second pass: the next checked action asks the portal again."""
    env.clock.now += gp.CACHE_SECONDS + 0.1


async def test_an_elevated_phone_joins_as_an_admin_without_a_code(env):
    named(env, level="elevated")
    assert await join(env, name="") == (200, {"name": "Maya Chen"})
    status, st = await get(env, "state")
    assert status == 200 and st["admin"] is True and "adminInfo" in st
    rows = [(g["name"], g["admin"], g["you"]) for g in st["adminInfo"]["guests"]]
    assert rows == [("Maya Chen", True, True)]
    assert "elevated" not in str(st)                    # the level itself isn't shown
    assert (await post(env, "admin/volume", level=10))[0] == 200
    assert env.host.calls == [("volume", 10)]
    assert env.events == ["admin"]                      # the TV says so, as for a code
    g = env.session.guests[DEV]
    assert g.portal_admin and not g.host_admin


@pytest.mark.parametrize("phone", [PHONE, LAN_PHONE])
async def test_standard_and_outside_phones_are_plain_guests_and_can_use_the_code(env, phone):
    env.portal.devices[PHONE] = "standard"
    assert (await join(env, phone=phone))[0] == 200
    _, st = await get(env, "state", phone=phone)
    assert st["admin"] is False and "adminInfo" not in st
    for route, body in ADMIN_CALLS:
        status, data = await post(env, route, phone=phone, **body)
        assert status == 403 and "admin" in data["error"], route
    assert env.host.calls == [] and env.events == []
    code = env.session.new_admin_code(now=1000.0)
    assert (await post(env, "code", phone=phone, code=code))[0] == 200
    assert env.session.guests[DEV].admin and env.session.guests[DEV].host_admin


async def test_demoted_in_the_portal_loses_admin_after_the_pass(env):
    env.portal.devices[PHONE] = "elevated"
    await join(env)
    assert (await post(env, "admin/shuffle", on=True))[0] == 200
    env.portal.devices[PHONE] = "standard"              # demoted in the portal
    assert (await post(env, "admin/shuffle", on=False))[0] == 200     # within the 5 s pass
    later(env)
    status, data = await post(env, "admin/shuffle", on=True)
    assert status == 403 and "admin" in data["error"]
    assert (await get(env, "state"))[1]["admin"] is False
    assert env.host.calls == [("shuffle", True), ("shuffle", False)]
    assert DEV in env.session.guests                    # still at the party, as a plain guest


async def test_elevated_in_the_portal_becomes_an_admin_on_the_next_checked_action(env):
    env.portal.devices[PHONE] = "standard"
    await join(env)
    env.portal.devices[PHONE] = "elevated"
    later(env)
    assert (await get(env, "search", q="love"))[0] == 200
    assert (await get(env, "state"))[1]["admin"] is True
    assert env.events == ["admin"]


async def test_elevated_in_the_portal_reaches_an_admin_endpoint_on_the_first_try(env):
    env.portal.devices[PHONE] = "standard"
    await join(env)
    env.portal.devices[PHONE] = "elevated"
    later(env)
    assert (await post(env, "admin/volume", level=20))[0] == 200
    assert env.host.calls == [("volume", 20)]


async def test_elevated_in_the_portal_becomes_an_admin_on_reload(env):
    env.portal.devices[PHONE] = "standard"
    await join(env)
    env.portal.devices[PHONE] = "elevated"
    assert (await join(env))[0] == 200                  # the page reloads: joining asks afresh
    assert (await get(env, "state"))[1]["admin"] is True


async def test_a_refusal_mid_party_removes_a_portal_admin(env):
    env.portal.devices[PHONE] = "elevated"
    await join(env)
    del env.portal.devices[PHONE]                       # revoked in the portal
    later(env)
    status, body = await post(env, "admin/volume", level=5)
    assert status == 403 and body["code"] == "portal_denied"
    assert DEV not in env.session.guests and env.host.calls == []


@pytest.mark.parametrize("failure", ["401", "404", "503", "timeout"])
async def test_an_outage_keeps_the_guest_and_their_admin_but_refuses_actions(env, failure):
    env.portal.devices[PHONE] = "elevated"
    await join(env)
    later(env)
    if failure == "401":
        env.use(token="wrong-token-0123456789abcdefghijklmn")
    elif failure == "404":
        env.portal.token = ""
    elif failure == "503":
        env.portal.mode = "down"
    else:
        env.use(timeout=0.2)
        env.portal.mode, env.portal.delay = "slow", 2
    status, body = await post(env, "admin/volume", level=5)
    assert (status, body["code"]) == (503, "verification_unavailable")
    assert env.session.guests[DEV].admin and (await get(env, "state"))[1]["admin"] is True
    assert env.host.calls == []
    env.use()
    env.portal.mode, env.portal.token = "", TOKEN
    assert (await post(env, "admin/volume", level=5))[0] == 200


async def test_host_revoke_of_a_portal_admin_holds_across_later_checks(env):
    env.portal.devices[PHONE] = "elevated"
    await join(env)
    public_id = env.session.guests[DEV].public_id
    env.session.revoke(public_id)                       # Revoke on the TV
    for _ in range(3):
        later(env)
        status, _ = await post(env, "admin/volume", level=5)
        assert status == 403
        assert (await get(env, "search", q="love"))[0] == 200     # still a guest
    assert (await join(env))[0] == 200                  # reloading doesn't undo it either
    assert (await get(env, "state"))[1]["admin"] is False and env.host.calls == []
    env.session.promote(public_id)                      # Promote on the TV does
    assert (await post(env, "admin/volume", level=5))[0] == 200


async def test_a_code_admin_demoted_in_the_portal_stays_an_admin(env):
    env.portal.devices[PHONE] = "elevated"
    await join(env)
    code = env.session.new_admin_code(now=1000.0)
    assert (await post(env, "code", code=code))[0] == 200
    env.portal.devices[PHONE] = "standard"
    later(env)
    assert (await post(env, "admin/volume", level=5))[0] == 200
    g = env.session.guests[DEV]
    assert g.admin and g.host_admin and not g.portal_admin


async def test_an_admin_whose_phone_changes_address_is_checked_afresh(env):
    env.portal.devices.update({PHONE: "elevated", PHONE2: "standard"})
    await join(env)
    # within the pass remembered for PHONE, but from a new address: asked about that one
    status, data = await post(env, "admin/volume", phone=PHONE2, level=5)
    assert status == 403 and "admin" in data["error"]
    assert sent_ip(lookups(env)[-1]) == PHONE2 and env.session.guests[DEV].verified_ip == PHONE2
    status, _ = await post(env, "admin/volume", phone=PHONE, level=6)      # back: asked again
    assert status == 200 and sent_ip(lookups(env)[-1]) == PHONE
    assert env.host.calls == [("volume", 6)]


async def test_the_tv_hears_of_each_portal_admin_once(env):
    env.portal.devices.update({PHONE: "elevated", PHONE2: "elevated"})
    await join(env)
    await join(env)                                     # a reload
    env.portal.devices[PHONE] = "standard"
    later(env)
    await get(env, "search", q="x")
    env.portal.devices[PHONE] = "elevated"
    later(env)
    await get(env, "search", q="x")
    assert env.session.guests[DEV].admin and env.events == ["admin"]
    await join(env, phone=PHONE2, dev=DEV2, name="Eli")
    assert env.events == ["admin", "admin"]


async def test_auto_play_follows_the_portals_level(env):
    env.host.autoplay.add({"uri": "x://playlist/1", "name": "Mix", "source": "x"})
    env.portal.devices[PHONE] = "elevated"
    await join(env)
    assert (await get(env, "state"))[1]["adminInfo"]["autoplay"] == [
        {"uri": "x://playlist/1", "name": "Mix", "source": "x"}]
    env.portal.devices[PHONE] = "standard"
    later(env)
    status, data = await post(env, "admin/autoplay", action="remove", uri="x://playlist/1")
    assert status == 403 and "admin" in data["error"]
    env.portal.devices[PHONE] = "elevated"
    later(env)
    assert (await post(env, "admin/autoplay", action="remove", uri="x://playlist/1"))[0] == 200
    assert env.host.autoplay.playlists == [] and env.host.saves == 1


async def test_auto_play_is_refused_when_the_portal_denies_the_phone(env):
    env.portal.devices[PHONE] = "elevated"
    await join(env)
    env.host.autoplay.add({"uri": "x://playlist/1", "name": "Mix", "source": "x"})
    del env.portal.devices[PHONE]
    later(env)
    status, data = await post(env, "admin/autoplay", action="remove", uri="x://playlist/1")
    assert status == 403 and data["code"] == "portal_denied"
    assert env.host.autoplay.playlists != [] and env.host.saves == 0
