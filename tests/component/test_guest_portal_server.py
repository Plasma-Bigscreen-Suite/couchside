"""The real guest server checking guests with a guest Wi-Fi portal over HTTP (tests/fake_portal.py,
which answers as the real portal's /auth/verify does), both on 127.0.0.1.

The test client plays the phone. To give phones guest-network addresses (10.0.20.x), most tests
tell Couchside to trust 127.0.0.1 as its reverse proxy and send X-Forwarded-For as that proxy
would; the fake portal trusts 127.0.0.1 too (Couchside's own address when it asks)."""

import asyncio
import time
from types import SimpleNamespace as NS

import pytest
from aiohttp.test_utils import TestClient, TestServer

from couchside.core import guest_portal as gp
from couchside.core.guest_portal import PortalGate
from couchside.core.guest_server import GuestServer
from couchside.core.guests import GuestRules, GuestSession
from tests.conftest import free_port
from tests.fake_portal import FakePortal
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

    def use(access="standard", timeout=2.0, proxies="127.0.0.1", url=None):
        if state.gate is not None:
            state.closing.add(asyncio.ensure_future(state.gate.close()))
        cfg = gp.PortalConfig(url or portal.url, access, timeout, gp.parse_networks(proxies))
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
             base=f"/g/{session.token}/", client=client)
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


def sent_xff(req):
    return {k.lower(): v for k, v in req["headers"].items()}["x-forwarded-for"]


def verifies(env):
    return [r for r in env.portal.requests if r.get("path") == "/auth/verify"]


# --- joining ---------------------------------------------------------------------------------
async def test_registered_standard_phone_joins_and_only_its_address_goes_to_the_portal(env):
    env.portal.devices[PHONE] = "standard"
    status, body = await join(env, headers={
        "Cookie": "session=secret", "Authorization": "Bearer guest", "X-Real-IP": "10.0.20.99",
        "Forwarded": "for=10.0.20.98", "X-Forwarded-Host": "evil.example", "Referer": "http://x/",
        "X-Custom": "1"})
    assert status == 200 and body == {"name": "Sam"}
    assert env.session.guests[DEV].verified_ip == PHONE and not env.session.guests[DEV].admin
    [req] = verifies(env)
    assert (req["method"], req["path"], req["query"]) == ("GET", "/auth/verify", "required_access=standard")
    sent = {k.lower(): v for k, v in req["headers"].items()}
    assert sent["x-forwarded-for"] == PHONE and sent["user-agent"] == "Couchside"
    assert not {"cookie", "authorization", "x-real-ip", "forwarded", "x-forwarded-host", "referer",
                "x-custom"} & set(sent)
    # nothing of the guest's body or query either
    assert "Sam" not in str(req) and DEV not in str(req)


async def test_unregistered_phone_is_denied_and_does_not_join(env):
    status, body = await join(env)
    assert status == 403 and body["code"] == "portal_denied" and body["error"] == gp.DENIED_MESSAGE
    assert env.session.guests == {}


async def test_elevated_check_needs_an_elevated_device(env):
    env.use(access="elevated")
    env.portal.devices.update({PHONE: "standard", PHONE2: "elevated"})
    status, body = await join(env)
    assert status == 403 and body["code"] == "portal_denied"
    status, _ = await join(env, phone=PHONE2, dev=DEV2, name="Eli")
    assert status == 200
    assert {r["query"] for r in verifies(env)} == {"required_access=elevated"}   # only the chosen check


async def test_elevated_pass_never_makes_an_admin(env):
    env.use(access="elevated")
    env.portal.devices[PHONE] = "elevated"
    assert (await join(env))[0] == 200
    status, st = await get(env, "state")
    assert status == 200 and st["admin"] is False and "adminInfo" not in st
    # nothing about the portal's level is shown to the phone
    assert "elevated" not in str(st) and "level" not in str(st).lower()
    for route, body in (("admin/volume", {"level": 10}), ("admin/shuffle", {"on": True}),
                        ("admin/guest", {"guestId": "x", "action": "reset"})):
        status, data = await post(env, route, **body)
        assert status == 403 and "admin" in data["error"], route
    assert env.host.calls == []
    # admin still comes only from the host's code
    code = env.session.new_admin_code(now=1000.0)
    assert (await post(env, "code", code=code))[0] == 200
    assert env.session.guests[DEV].admin is True


async def test_phones_outside_the_guest_networks_pass_both_checks_without_a_level(env):
    for access in ("standard", "elevated"):
        env.use(access=access)
        status, _ = await join(env, phone=LAN_PHONE)
        assert status == 200
        _, st = await get(env, "state", phone=LAN_PHONE)
        assert "outside" not in str(st) and "elevated" not in str(st) and st["admin"] is False
    assert len(verifies(env)) == 2


async def test_unavailable_then_retry(env):
    env.portal.devices[PHONE] = "standard"
    env.portal.mode = "down"
    status, body = await join(env)
    assert status == 503 and body == {"error": UNAVAILABLE, "code": "verification_unavailable"}
    assert env.session.guests == {}
    env.portal.mode = ""
    assert (await join(env))[0] == 200            # Try again


@pytest.mark.parametrize("mode", ["down", "error", "bad-request", "redirect", "no-header"])
async def test_every_other_answer_is_unavailable(env, mode):
    env.portal.devices[PHONE] = "standard"
    env.portal.mode = mode
    status, body = await join(env)
    assert (status, body["code"], body["error"]) == (503, "verification_unavailable", UNAVAILABLE)
    assert env.session.guests == {}
    assert [r["path"] for r in env.portal.requests] == ["/auth/verify"]     # a redirect isn't followed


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


async def test_portal_that_does_not_trust_this_tv_denies_everyone(env, portal):
    portal.trusted = []        # the TV's address is missing from TRUSTED_PROXIES
    portal.devices[PHONE] = "elevated"
    assert (await join(env))[0] == 403


# --- whose address ---------------------------------------------------------------------------
async def test_forged_forwarding_headers_from_a_phone_are_dropped(env, portal):
    env.use(proxies="")                     # no trusted proxy: the socket's peer is the phone
    portal.untrusted.append(__import__("ipaddress").ip_network("127.0.0.0/8"))
    portal.devices[PHONE] = "elevated"      # the address the phone pretends to have
    status, body = await join(env, headers={"X-Real-IP": PHONE, "Forwarded": f"for={PHONE}"})
    assert status == 403 and body["code"] == "portal_denied"
    [req] = verifies(env)
    assert {k.lower(): v for k, v in req["headers"].items()}["x-forwarded-for"] == "127.0.0.1"


async def test_proxy_chain_from_the_trusted_proxy(env):
    env.use(proxies="127.0.0.1, 10.9.0.0/16")
    env.portal.devices[PHONE] = "standard"
    assert (await join(env, phone=f"10.0.20.99, {PHONE}, 10.9.1.1"))[0] == 200
    sent = {k.lower(): v for k, v in verifies(env)[0]["headers"].items()}
    assert sent["x-forwarded-for"] == PHONE


async def test_a_trusted_proxy_that_names_nobody_gets_nobody_in(env):
    status, body = await join(env, phone=None)       # the proxy sent no X-Forwarded-For
    assert status == 503 and body["code"] == "verification_unavailable"
    assert (await join(env, phone="not-an-address"))[0] == 503
    assert verifies(env) == []


# --- after joining -----------------------------------------------------------------------------
async def test_actions_are_checked_again_and_a_pass_is_remembered_briefly(env):
    env.portal.devices[PHONE] = "standard"
    await join(env)
    assert (await get(env, "search", q="love"))[0] == 200
    assert (await post(env, "add", uri="x://t/1"))[0] == 200
    assert len(verifies(env)) == 1          # the join (always asked), then remembered for a moment
    env.clock.now += gp.CACHE_SECONDS + 0.1
    assert (await post(env, "skip", currentItemId=env.client.player_queues.current))[0] == 200
    assert len(verifies(env)) == 2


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
    assert sent_xff(verifies(env)[-1]) == "10.0.20.7"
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
    gate = PortalGate(gp.PortalConfig(portal.url, "elevated", 2.0))
    try:
        answer = await gate.check(PHONE)
        assert answer.verdict is gp.Verdict.ALLOWED and answer.portal_statement == "elevated"
        assert (await gate.check(PHONE2)).verdict is gp.Verdict.DENIED
        assert [r["query"] for r in verifies(NS(portal=portal))] == ["required_access=elevated"] * 2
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
    [req] = verifies(env)
    assert sent_xff(req) == PHONE and req["query"] == "required_access=standard"
    status, body = await join(env, name="")
    assert (status, body) == (200, {"name": "Maya Chen"})
    guest = env.session.guests[DEV]
    assert guest.name_verified and guest.verified_ip == PHONE and not guest.admin
    assert len(verifies(env)) == 2                 # the join asked afresh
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
    assert [sent_xff(r) for r in verifies(env)] == [PHONE]
    # an X-Forwarded-For from a phone that isn't a trusted proxy names the phone's own socket
    env.use(proxies="")
    env.portal.untrusted.append(__import__("ipaddress").ip_network("127.0.0.0/8"))
    assert (await name_of(env, phone=PHONE2))[0] == 403          # 127.0.0.1 isn't registered
    assert sent_xff(verifies(env)[-1]) == "127.0.0.1"


async def test_no_name_without_a_pass(env):
    env.portal.names[PHONE] = "Maya Chen"           # a name on record, but not registered
    status, body = await name_of(env)
    assert status == 403 and body == {"error": gp.DENIED_MESSAGE, "code": "portal_denied"}
    env.portal.devices[PHONE] = "standard"
    env.use(access="elevated")                      # registered, but not enough for the check
    env.portal.name_mode = "on-denial"              # a portal that names it on its 403 anyway
    status, body = await name_of(env)
    assert status == 403 and "name" not in body and "Maya" not in str(body)
    status, body = await join(env, name="")
    assert status == 403 and env.session.guests == {}
    env.use(access="standard")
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


@pytest.mark.parametrize("mode", ["omit", "raw", "twice"])
async def test_no_usable_name_keeps_the_name_field(env, mode):
    named(env)
    env.portal.name_mode = mode
    assert await name_of(env) == (200, {"name": None})
    status, body = await join(env, name="")         # nothing typed, nothing from the portal
    assert status == 400 and "Enter a name" in body["error"] and env.session.guests == {}
    assert (await join(env, name="Sam"))[1] == {"name": "Sam"}    # typed, as before
    assert not env.session.guests[DEV].name_verified


async def test_a_garbled_name_is_no_name_and_still_a_pass(env):
    for garbled in ("%FF%FE", "%E2%80%AE%E2%80%AE", "Maya%2"):
        named(env, name=garbled)
        env.portal.name_mode = "raw"                # sent exactly as given
        assert await name_of(env) == (200, {"name": None}), garbled


async def test_hostile_names_arrive_as_plain_short_text(env):
    named(env, name="\u202e<b>Maya</b>\x07 and a very long tail")
    status, body = await name_of(env)
    assert status == 200 and body["name"] == "<b>Maya</b> and a very"     # the page shows it as text
    assert (await join(env, name=""))[1]["name"] == "<b>Maya</b> and a very"


async def test_phones_outside_the_guest_networks_get_no_name(env):
    env.portal.name_mode = "outside"
    env.portal.names["outside"] = "Maya Chen"       # even if the portal sent one there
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
    assert r.status == 403 and verifies(env) == []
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
