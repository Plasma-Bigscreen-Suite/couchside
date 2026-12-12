from types import SimpleNamespace as NS

import pytest
from aiohttp.test_utils import TestClient, TestServer

from couchside.core.guest_server import GuestServer
from couchside.core.guests import GuestRules, GuestSession
from tests.unit.test_admin_actions import Host
from tests.unit.test_guest_actions import FakeMusic, FakePlayers, FakeQueues, item

DEV, OTHER = "device-abcdef12", "device-other123"
ADMIN_ROUTES = [("queue", {"itemId": "next", "action": "remove"}), ("shuffle", {"on": True}),
                ("volume", {"level": 10}), ("speaker", {"playerId": "kitchen", "action": "control"}),
                ("guest", {"guestId": "x", "action": "reset"})]


@pytest.fixture
async def env(tmp_path):
    page = tmp_path / "guest.html"
    page.write_text("<html>guest page</html>")
    session = GuestSession(GuestRules(skips=0))
    queues = FakeQueues([item("cur", "Now"), item("next", "Next"), item("later", "Later")])
    calls = []
    for m in ("move_up", "move_down", "delete_item", "play_index"):
        async def f(qid, iid, _m=m):
            calls.append((_m, iid))
        setattr(queues, m, f)
    client = NS(player_queues=queues, players=FakePlayers(queues), music=FakeMusic(),
                server_info=NS(base_url="http://ma:8095"))
    host = Host()
    events = []
    server = GuestServer(lambda: session, lambda: (client, "tvqueue", "tv"), page_path=page,
                         clock=lambda: 1000.0, get_admin_host=host.host,
                         on_admin_event=lambda kind, name: events.append((kind, name)))
    tc = TestClient(TestServer(server.app))
    await tc.start_server()
    base = f"/g/{session.token}/"
    for dev, name in ((DEV, "Sam"), (OTHER, "Olly")):
        r = await tc.post(base + "api/join", json={"deviceId": dev, "name": name})
        assert r.status == 200
    yield NS(tc=tc, session=session, client=client, host=host, calls=calls, base=base, events=events)
    await tc.close()
    await server.stop()


async def post(env, path, dev=DEV, **body):
    r = await env.tc.post(env.base + "api/" + path, json={"deviceId": dev, **body})
    return r.status, await r.json()


async def state(env, dev=DEV):
    r = await env.tc.get(env.base + "api/state", params={"deviceId": dev})
    return await r.json()


async def test_every_admin_route_refuses_guests(env):
    for route, body in ADMIN_ROUTES:
        status, data = await post(env, "admin/" + route, **body)
        assert status == 403, route
        assert "admin" in data["error"]
    assert env.calls == [] and env.host.calls == []
    st = await state(env)
    assert st["admin"] is False and "adminInfo" not in st


async def test_code_makes_an_admin_once(env):
    code = env.session.new_admin_code(now=1000.0)
    status, data = await post(env, "code", code=code)
    assert status == 200 and data["admin"] is True
    assert env.events == [("admin", "Sam")]
    status, _ = await post(env, "code", dev=OTHER, code=code)
    assert status == 400
    st = await state(env)
    assert st["admin"] is True and [g["name"] for g in st["adminInfo"]["guests"]] == ["Sam", "Olly"]
    assert DEV not in repr(st) and OTHER not in repr(st)


async def test_wrong_codes_cancel_and_tell_the_tv(env, monkeypatch):
    import couchside.core.guests as g
    monkeypatch.setattr(g, "CODE_TRIES", 3)
    code = env.session.new_admin_code(now=1000.0)
    wrong = "000000" if code != "000000" else "111111"
    r = await env.tc.post(env.base + "api/join", json={"deviceId": "device-extra0xx", "name": "X0"})
    assert r.status == 200  # third phone on this address
    for dev in (DEV, OTHER, "device-extra0xx"):
        await post(env, "code", dev=dev, code=wrong)
    assert env.session.admin_code is None
    assert ("code_cancelled", "") in env.events


async def test_removed_guest_cannot_rejoin_from_a_new_browser_on_the_lan(env):
    other = env.session.guests[OTHER]
    env.session.remove(other.public_id)
    r = await env.tc.post(env.base + "api/join", json={"deviceId": "device-private1", "name": "New me"})
    assert r.status == 403 and "removed" in (await r.json())["error"]


async def test_code_tries_are_rate_limited(env):
    env.session.new_admin_code(now=1000.0)
    codes = [(await post(env, "code", code="12345x"))[0] for _ in range(6)]
    assert 429 in codes


async def test_admin_routes_work_for_admins(env):
    env.session.guests[DEV].admin = True
    other = env.session.guests[OTHER]
    assert (await post(env, "admin/queue", itemId="later", action="up"))[0] == 200
    assert (await post(env, "admin/shuffle", on=True))[0] == 200
    assert (await post(env, "admin/volume", step=5))[0] == 200
    assert (await post(env, "admin/speaker", playerId="kitchen", action="transfer"))[0] == 200
    assert (await post(env, "admin/guest", guestId=other.public_id, action="remove"))[0] == 200
    assert env.calls == [("move_up", "later")]
    assert env.host.calls == [("shuffle", True), ("volume", 45), ("transfer", "kitchen")]
    assert OTHER not in env.session.guests
    status, data = await post(env, "join", dev=OTHER, name="Olly again")
    assert status in (400, 403) and "removed" in data["error"]


async def test_admin_inputs_are_checked(env):
    env.session.guests[DEV].admin = True
    for route, body in [("queue", {"itemId": 5, "action": "up"}),
                        ("queue", {"itemId": "x" * 200, "action": "up"}),
                        ("volume", {"level": "loud"}), ("volume", {}), ("volume", {"level": True}),
                        ("speaker", {"playerId": None, "action": "control"}),
                        ("guest", {"guestId": ["x"], "action": "reset"}), ("shuffle", {"on": "yes"})]:
        status, _ = await post(env, "admin/" + route, **body)
        assert status == 400, (route, body)


async def test_admin_skips_are_unlimited(env):
    env.session.guests[DEV].admin = True
    for _ in range(2):
        cur = env.client.player_queues.current
        status, _ = await post(env, "skip", currentItemId=cur)
        assert status == 200


async def test_revoked_admin_is_refused_at_once(env):
    g = env.session.guests[DEV]
    g.admin = True
    env.session.revoke(g.public_id)
    status, _ = await post(env, "admin/shuffle", on=False)
    assert status == 403
    assert (await state(env))["admin"] is False


async def test_portal_and_host_admins_are_both_admins_and_listed_as_such(env):
    me, other = env.session.guests[DEV], env.session.guests[OTHER]
    assert env.session.set_portal_level(me, elevated=True)
    env.session.promote(other.public_id)
    st = await state(env)
    assert st["admin"] is True and [g["admin"] for g in st["adminInfo"]["guests"]] == [True, True]
    assert (await post(env, "admin/shuffle", on=True))[0] == 200
    # admins can't act on each other, whichever way they became one
    for dev, target in ((DEV, other), (OTHER, me)):
        status, data = await post(env, "admin/guest", dev=dev, guestId=target.public_id, action="remove")
        assert status == 400 and "another admin" in data["error"]
    env.session.revoke(me.public_id)
    assert (await post(env, "admin/shuffle", on=False))[0] == 403
    assert env.host.calls == [("shuffle", True)]


# --- auto-play -----------------------------------------------------------------------------------
@pytest.fixture
async def ap_env(tmp_path):
    """The guest server on the fake Music Assistant house, with the TV's auto-play list."""
    from tests.fake_ma import TV, FakeMA
    page = tmp_path / "guest.html"
    page.write_text("<html>guest page</html>")
    session = GuestSession(GuestRules())
    ma = FakeMA.house()
    host = Host()
    server = GuestServer(lambda: session, lambda: (ma, TV, TV), page_path=page,
                         clock=lambda: 1000.0, get_admin_host=host.host)
    tc = TestClient(TestServer(server.app))
    await tc.start_server()
    base = f"/g/{session.token}/"
    for dev, name in ((DEV, "Sam"), (OTHER, "Olly")):
        assert (await tc.post(base + "api/join", json={"deviceId": dev, "name": name})).status == 200
    session.guests[DEV].admin = True
    yield NS(tc=tc, session=session, ma=ma, host=host, base=base)
    await tc.close()
    await server.stop()


LINK_ERROR = "Music Assistant couldn't open that link — try searching for the playlist by name"


async def test_auto_play_routes_refuse_guests(ap_env):
    for route, body in (("autoplay/find", {"query": "mix"}),
                        ("autoplay", {"action": "add", "uri": "library://playlist/1"})):
        status, data = await post(ap_env, "admin/" + route, dev=OTHER, **body)
        assert status == 403 and data == {"error": "Only an admin can do that"}
    assert not [c for c in ap_env.ma.calls if c[0] == "search"] and ap_env.host.saves == 0
    assert "adminInfo" not in await state(ap_env, dev=OTHER)


async def test_find_add_then_state_lists_it_and_remove(ap_env):
    status, data = await post(ap_env, "admin/autoplay/find", query="friday")
    assert status == 200 and data == {"playlists": [
        {"uri": "spotify://playlist/37i9dQZF1DX4dyzvuaRJ0n", "name": "Friday Night",
         "source": "Spotify", "count": None}]}
    assert (await state(ap_env))["adminInfo"]["autoplay"] == []
    status, data = await post(ap_env, "admin/autoplay", action="add",
                              uri="spotify://playlist/37i9dQZF1DX4dyzvuaRJ0n")
    assert (status, data) == (200, {"ok": True})
    assert (await state(ap_env))["adminInfo"]["autoplay"] == [
        {"uri": "spotify://playlist/37i9dQZF1DX4dyzvuaRJ0n", "name": "Friday Night", "source": "Spotify"}]
    assert ap_env.host.saves == 1
    status, data = await post(ap_env, "admin/autoplay", action="remove",
                              uri="spotify://playlist/37i9dQZF1DX4dyzvuaRJ0n")
    assert (status, data) == (200, {"ok": True})
    assert (await state(ap_env))["adminInfo"]["autoplay"] == [] and ap_env.host.saves == 2


async def test_pasted_links_as_typed_in_uri_form_and_refused(ap_env):
    from tests.fake_ma import SPOTIFY_LINK, YTMUSIC_LINK
    status, data = await post(ap_env, "admin/autoplay/find", query=f"  {SPOTIFY_LINK}?si=abc  ")
    assert status == 200 and [p["name"] for p in data["playlists"]] == ["Friday Night"]
    status, data = await post(ap_env, "admin/autoplay/find", query=YTMUSIC_LINK)
    assert status == 200 and [p["source"] for p in data["playlists"]] == ["YouTube Music"]
    for bad in ("https://open.spotify.com/album/abc?si=1", "https://example.com/nothing"):
        status, data = await post(ap_env, "admin/autoplay/find", query=bad)
        assert (status, data) == (400, {"error": LINK_ERROR})


async def test_a_playlist_not_offered_to_this_admin_is_refused(ap_env):
    status, data = await post(ap_env, "admin/autoplay", action="add", uri="library://playlist/1")
    assert (status, data) == (400, {"error": "Find the playlist first"})
    status, data = await post(ap_env, "admin/autoplay", action="add", uri="library://album/1")
    assert (status, data) == (400, {"error": "Find the playlist first"})
    assert (await state(ap_env))["adminInfo"]["autoplay"] == [] and ap_env.host.saves == 0


async def test_duplicate_limit_and_unknown_removal_errors(ap_env):
    await post(ap_env, "admin/autoplay/find", query="party")
    assert (await post(ap_env, "admin/autoplay", action="add", uri="library://playlist/1"))[0] == 200
    assert await post(ap_env, "admin/autoplay", action="add", uri="library://playlist/1") == (
        400, {"error": "That playlist is already on the list"})
    for n in range(9):
        ap_env.host.autoplay.add({"uri": f"x://playlist/{n}", "name": f"P{n}", "source": "x"})
    await post(ap_env, "admin/autoplay/find", query="chill")
    assert await post(ap_env, "admin/autoplay", action="add", uri="ytmusic://playlist/PLchillmix0001") == (
        400, {"error": "Auto-play can hold 10 playlists"})
    assert await post(ap_env, "admin/autoplay", action="remove", uri="ytmusic://playlist/PLchillmix0001") == (
        400, {"error": "That playlist isn't on the list"})
    assert len((await state(ap_env))["adminInfo"]["autoplay"]) == 10


async def test_auto_play_inputs_are_checked(ap_env):
    for route, body in (("autoplay/find", {}), ("autoplay/find", {"query": 5}),
                        ("autoplay/find", {"query": "x" * 501}),
                        ("autoplay", {"action": "add"}), ("autoplay", {"action": "play", "uri": "x"}),
                        ("autoplay", {"action": None, "uri": "x"}),
                        ("autoplay", {"action": "add", "uri": "x" * 501})):
        status, data = await post(ap_env, "admin/" + route, **body)
        assert (status, data) == (400, {"error": "Bad request"}), (route, body)
    status, data = await post(ap_env, "admin/autoplay/find", query="x" * 500)
    assert (status, data) == (200, {"playlists": []})
    status, data = await post(ap_env, "admin/autoplay/find", query="   ")
    assert (status, data) == (200, {"playlists": []})


async def test_a_failing_search_is_a_message_not_a_crash(ap_env):
    ap_env.ma.fail.add("search")
    assert await post(ap_env, "admin/autoplay/find", query="mix") == (
        400, {"error": "Search didn't work — try again"})


async def test_finding_is_rate_limited_like_other_admin_tools(ap_env):
    codes = [(await post(ap_env, "admin/autoplay/find", query="mix"))[0] for _ in range(14)]
    assert 429 in codes
