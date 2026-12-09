import asyncio
from types import SimpleNamespace as NS

import pytest
from aiohttp.test_utils import TestClient, TestServer

from couchside.core.guest_server import GuestServer
from couchside.core.guests import GuestRules, GuestSession
from tests.unit.test_guest_actions import FakeMusic, FakePlayers, FakeQueues, item

DEV = "device-abcdef12"


@pytest.fixture
async def env(tmp_path):
    page = tmp_path / "guest.html"
    page.write_text("<html>guest page</html>")
    session = GuestSession(GuestRules(skips=1))
    client = NS(player_queues=FakeQueues([item("cur", "Now"), item("next", "Next")]),
                players=FakePlayers(), music=FakeMusic(), server_info=NS(base_url="http://ma:8095"))
    state = {"client": client}
    server = GuestServer(lambda: session,
                         lambda: (state["client"], "tvqueue", "tv") if state["client"] else None,
                         page_path=page, clock=lambda: 1000.0)
    tc = TestClient(TestServer(server.app))
    await tc.start_server()
    yield NS(tc=tc, session=session, client=client, server=server, state=state,
             base=f"/g/{session.token}/")
    await tc.close()
    await server.stop()  # closes the image proxy's HTTP session


async def join(env, name="Sam"):
    r = await env.tc.post(env.base + "api/join", json={"deviceId": DEV, "name": name})
    return r.status, await r.json()


async def test_page_served_only_with_the_token(env):
    r = await env.tc.get(env.base)
    assert r.status == 200 and "guest page" in await r.text()
    assert (await env.tc.get("/g/wrong-token-1234/")).status == 403
    r = await env.tc.get(f"/g/{env.session.token}", allow_redirects=False)
    assert r.status in (301, 302, 307, 308) and r.headers["Location"].endswith("/")


async def test_api_rejects_wrong_token(env):
    r = await env.tc.post("/g/nope-nope-nope-1/api/join", json={"deviceId": DEV, "name": "Sam"})
    assert r.status == 403


async def test_join_then_state(env):
    status, body = await join(env)
    assert status == 200 and body["name"] == "Sam"
    r = await env.tc.get(env.base + "api/state", params={"deviceId": DEV})
    st = await r.json()
    assert r.status == 200 and st["nowPlaying"]["title"] == "Now" and st["remaining"]["skips"] == 1


async def test_bad_join_is_400_with_message(env):
    r = await env.tc.post(env.base + "api/join", json={"deviceId": DEV, "name": ""})
    assert r.status == 400 and "name" in (await r.json())["error"]
    r = await env.tc.post(env.base + "api/join", data="not json")
    assert r.status == 400


async def test_actions_need_a_joined_guest(env):
    r = await env.tc.post(env.base + "api/skip", json={"deviceId": DEV})
    assert r.status == 400 and "name" in (await r.json())["error"]


async def test_add_skip_boost(env):
    await join(env)
    await env.tc.get(env.base + "api/search", params={"deviceId": DEV, "q": "love"})
    r = await env.tc.post(env.base + "api/add", json={"deviceId": DEV, "uri": "x://t/1"})
    assert r.status == 200
    new = next(i.queue_item_id for i in env.client.player_queues.items
               if env.session.added_by(i.queue_item_id))
    assert env.session.added_by(new) == "Sam"
    r = await env.tc.post(env.base + "api/boost", json={"deviceId": DEV, "itemId": new})
    assert r.status == 200
    cur = env.client.player_queues.current
    r = await env.tc.post(env.base + "api/skip", json={"deviceId": DEV, "currentItemId": cur})
    assert r.status == 200
    cur = env.client.player_queues.current
    r = await env.tc.post(env.base + "api/skip", json={"deviceId": DEV, "currentItemId": cur})
    assert r.status == 400 and "No skips left" in (await r.json())["error"]


async def test_search_and_query_cap(env):
    await join(env)
    r = await env.tc.get(env.base + "api/search", params={"deviceId": DEV, "q": "love"})
    assert r.status == 200 and (await r.json())["results"][0]["uri"] == "x://t/1"


async def test_not_connected_is_503(env):
    await join(env)
    env.state["client"] = None
    r = await env.tc.get(env.base + "api/state", params={"deviceId": DEV})
    assert r.status == 503


async def test_body_size_capped(env):
    r = await env.tc.post(env.base + "api/join", data=b"x" * 100_000,
                          headers={"Content-Type": "application/json"})
    assert r.status in (400, 413)


async def test_image_proxy_only_for_ma_images(env, monkeypatch):
    for bad in ("http://evil.example/x.jpg",
                "http://ma:8095/imageproxy/../info",
                "http://ma:8095/imageproxy/%2e%2e/info",
                "http://ma:8095/imageproxy?path=http://192.168.1.1/&provider=builtin",
                "http://ma:8095.evil.com/imageproxy/abc",
                "http://user@ma:8095/imageproxy/abc",
                "http://ma:8095/imageproxy/abc?size=256&path=x",
                "https://ma:8095/imageproxy/abc"):
        r = await env.tc.get(env.base + "api/img", params={"u": bad})
        assert r.status == 400, bad
    r = await env.tc.get(env.base + "api/img", params={"u": "http://ma:8095/imageproxy/abc123?size=256"})
    assert r.status != 400  # allowed (MA isn't reachable in the test, so 502)


async def test_websocket_gets_change_pings(env):
    await join(env)
    ws = await env.tc.ws_connect(env.base + "api/ws", params={"deviceId": DEV})
    await asyncio.sleep(0.05)
    env.server.notify_changed()
    msg = await asyncio.wait_for(ws.receive_json(), 2)
    assert msg == {"type": "changed"}
    await ws.close()


async def test_new_token_locks_out_old_links(env):
    await join(env)
    old = env.base
    env.session.new_token()
    assert (await env.tc.get(old)).status == 403


# --- review fixes: abuse limits and server lifecycle -------------------------------------

async def test_devices_per_address_capped_on_the_lan(env):
    for n in range(3):
        r = await env.tc.post(env.base + "api/join", json={"deviceId": f"device-{n}-abcdef", "name": f"G{n}"})
        assert r.status == 200
    r = await env.tc.post(env.base + "api/join", json={"deviceId": "device-9-abcdef", "name": "Sneaky"})
    assert r.status == 429


async def test_search_is_rate_limited(env):
    await join(env)
    codes = []
    for _ in range(15):
        r = await env.tc.get(env.base + "api/search", params={"deviceId": DEV, "q": "x"})
        codes.append(r.status)
    assert 429 in codes and codes[0] == 200


WS_HEADERS = {"Upgrade": "websocket", "Connection": "Upgrade", "Sec-WebSocket-Version": "13",
              "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ=="}


async def test_websockets_capped(env, monkeypatch):
    import couchside.core.guest_server as gs
    monkeypatch.setattr(gs, "MAX_SOCKETS", 2)
    devices = ["device-one-abcdef", "device-two-abcdef", "device-three-abc"]
    for n, device in enumerate(devices):
        await env.tc.post(env.base + "api/join", json={"deviceId": device, "name": f"G{n}"})
    socks = [await env.tc.ws_connect(env.base + "api/ws", params={"deviceId": d}) for d in devices[:2]]
    r = await env.tc.get(env.base + "api/ws", params={"deviceId": devices[2]}, headers=WS_HEADERS)
    assert r.status == 503
    r.release()
    for w in socks:
        await w.close()


async def test_live_updates_are_for_joined_guests_only(env, monkeypatch):
    """Anyone who saw the QR link could otherwise take every socket without joining (and
    without the guest Wi-Fi check), and the guests' phones would lose their live updates."""
    import couchside.core.guest_server as gs
    monkeypatch.setattr(gs, "MAX_SOCKETS", 3)
    for params in ({}, {"deviceId": DEV}, {"deviceId": "device-never-joined"}):
        r = await env.tc.get(env.base + "api/ws", params=params, headers=WS_HEADERS)
        assert r.status == 400 and "name" in (await r.json())["error"]
    assert len(env.server._sockets) == 0
    await join(env)
    ws = await env.tc.ws_connect(env.base + "api/ws", params={"deviceId": DEV})
    await asyncio.sleep(0.05)
    assert len(env.server._sockets) == 1
    await ws.close()


async def test_one_guest_cannot_take_every_socket(env, monkeypatch):
    import couchside.core.guest_server as gs
    monkeypatch.setattr(gs, "MAX_SOCKETS", 10)
    await join(env)
    mine = [await env.tc.ws_connect(env.base + "api/ws", params={"deviceId": DEV})
            for _ in range(gs.SOCKETS_PER_GUEST)]
    r = await env.tc.get(env.base + "api/ws", params={"deviceId": DEV}, headers=WS_HEADERS)
    assert r.status == 429
    r.release()
    other = "device-other-abcdef"
    await env.tc.post(env.base + "api/join", json={"deviceId": other, "name": "Ana"})
    theirs = await env.tc.ws_connect(env.base + "api/ws", params={"deviceId": other})
    await asyncio.sleep(0.05)
    env.server.notify_changed()
    assert await asyncio.wait_for(theirs.receive_json(), 2) == {"type": "changed"}
    await mine[0].close()                     # a closed tab frees its place
    await asyncio.sleep(0.05)
    again = await env.tc.ws_connect(env.base + "api/ws", params={"deviceId": DEV})
    for w in [*mine[1:], theirs, again]:
        await w.close()


def _free_port():
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


async def _listening(port):
    try:
        _, w = await asyncio.open_connection("127.0.0.1", port)
        w.close()
        return True
    except OSError:
        return False


async def test_start_after_a_failed_bind(tmp_path, monkeypatch):
    from aiohttp import web
    page = tmp_path / "p.html"
    page.write_text("x")
    port = _free_port()
    real_start = web.TCPSite.start

    async def busy(self):
        raise OSError(98, "Address already in use")
    monkeypatch.setattr(web.TCPSite, "start", busy)
    server = GuestServer(lambda: None, lambda: None, page_path=page, port=port)
    with pytest.raises(OSError):
        await server.start()
    monkeypatch.setattr(web.TCPSite, "start", real_start)
    await server.start()                       # works once the port is free
    assert await _listening(port)
    await server.stop()


async def test_quick_off_then_on_keeps_the_server_running(tmp_path):
    page = tmp_path / "p.html"
    page.write_text("x")
    port = _free_port()
    server = GuestServer(lambda: None, lambda: None, page_path=page, port=port)
    await server.start()
    stop = asyncio.ensure_future(server.stop())
    start = asyncio.ensure_future(server.start())
    await asyncio.gather(stop, start)
    assert await _listening(port)
    await server.stop()
    assert not await _listening(port)


def test_lan_ip_never_loopback_when_a_lan_route_exists(monkeypatch):
    import couchside.core.guest_server as gs

    class FakeSock:
        def __init__(self, *a):
            self.target = None
        def connect(self, addr):
            self.target = addr[0]
        def getsockname(self):
            return ("127.0.0.1" if self.target in ("127.0.0.1", "localhost") else "10.0.0.5", 0)
        def close(self):
            pass
    monkeypatch.setattr(gs.socket, "socket", FakeSock)
    assert gs.lan_ip("127.0.0.1") == "10.0.0.5"   # MA on this same box
    assert gs.lan_ip("192.168.30.3") == "10.0.0.5"


def test_the_rate_limiter_forgets_its_oldest_keys():
    from couchside.core.guest_server import RateLimiter
    limiter = RateLimiter(clock=lambda: 0.0)
    for n in range(5001):
        assert limiter.allow(("search", n), burst=1, per=10)
    assert len(limiter._buckets) == 4001
    assert ("search", 0) not in limiter._buckets and ("search", 5000) in limiter._buckets
    assert not limiter.allow(("search", 5000), burst=1, per=10)   # a recent key is still counted


def test_loopback_and_no_network(monkeypatch):
    import couchside.core.guest_server as gs
    assert gs.is_loopback("127.0.0.1") and not gs.is_loopback("192.168.1.9")
    assert not gs.is_loopback("tv.local")          # a host name is not an address

    class NoRoute:
        def __init__(self, *a):
            self.closed = False

        def connect(self, addr):
            raise OSError(101, "Network is unreachable")

        def close(self):
            closed.append(self)
    closed = []
    monkeypatch.setattr(gs.socket, "socket", NoRoute)
    assert gs.lan_ip("192.168.30.3") == "127.0.0.1"
    assert len(closed) == 3                          # every probe socket is closed


async def test_the_bare_address_only_says_to_scan_the_code(env):
    r = await env.tc.get("/")
    assert r.status == 200 and "Scan the QR code" in await r.text()
    assert env.session.token not in await r.text()


async def test_a_body_that_is_not_an_object_is_400(env):
    r = await env.tc.post(env.base + "api/join", json=["deviceId", DEV])
    assert r.status == 400 and (await r.json()) == {"error": "Bad request"}


async def test_trouble_inside_music_assistant_is_503_not_a_crash(env):
    await join(env)

    def broken(qid):
        raise RuntimeError("MA went away")
    env.client.player_queues.get = broken

    async def broken_items(qid, limit=500, offset=0):
        raise RuntimeError("MA went away")
    env.client.player_queues.get_queue_items = broken_items
    r = await env.tc.get(env.base + "api/state", params={"deviceId": DEV})
    assert r.status == 503 and "isn't connected" in (await r.json())["error"]


async def test_a_search_music_assistant_fails_is_a_message_for_the_guest(env):
    await join(env)

    async def broken(q, media_types=None, limit=20):
        raise RuntimeError("provider timeout")
    env.client.music.search = broken
    r = await env.tc.get(env.base + "api/search", params={"deviceId": DEV, "q": "love"})
    assert r.status == 400 and "Search didn't work" in (await r.json())["error"]


async def test_skip_boost_and_code_refuse_malformed_fields(env):
    await join(env)
    r = await env.tc.post(env.base + "api/skip", json={"deviceId": DEV, "currentItemId": 7})
    assert r.status == 400 and "already changed" in (await r.json())["error"]
    r = await env.tc.post(env.base + "api/boost", json={"deviceId": DEV, "itemId": "x" * 101})
    assert r.status == 400 and (await r.json()) == {"error": "Bad request"}
    r = await env.tc.post(env.base + "api/code", json={"deviceId": DEV, "code": 123456})
    assert r.status == 400 and "code isn't right" in (await r.json())["error"]
    assert env.client.players.calls == [] and env.client.player_queues.calls == []


async def test_admin_actions_without_a_player_are_503(env):
    await join(env)
    env.session.guests[DEV].admin = True
    r = await env.tc.post(env.base + "api/admin/shuffle", json={"deviceId": DEV, "on": True})
    assert r.status == 503 and "isn't connected" in (await r.json())["error"]


async def test_start_twice_listens_once_and_stop_hangs_up_the_phones(tmp_path):
    import aiohttp
    page = tmp_path / "p.html"
    page.write_text("x")
    port = _free_port()
    session = GuestSession(GuestRules())
    server = GuestServer(lambda: session, lambda: None, page_path=page, port=port)
    await server.start()
    runner = server._runner
    await server.start()                           # already running: nothing new
    assert server._runner is runner
    session.join(DEV, "Sam")
    async with aiohttp.ClientSession() as http:
        ws = await http.ws_connect(f"http://127.0.0.1:{port}/g/{session.token}/api/ws",
                                   params={"deviceId": DEV})
        await asyncio.sleep(0.05)
        assert len(server._sockets) == 1
        await server.stop()
        msg = await asyncio.wait_for(ws.receive(), 2)
        assert msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.CLOSED)
    assert not await _listening(port)


async def test_a_phone_that_sends_too_much_is_dropped(env):
    """The phone only listens. A frame over the size limit is a protocol error: the socket
    ends and is forgotten."""
    await join(env)
    ws = await env.tc.ws_connect(env.base + "api/ws", params={"deviceId": DEV})
    await asyncio.sleep(0.05)
    assert len(env.server._sockets) == 1
    await ws.send_str("hello")                     # ignored
    await ws.send_str("x" * 5000)                  # over max_msg_size
    for _ in range(100):
        if not env.server._sockets:
            break
        await asyncio.sleep(0.02)
    assert len(env.server._sockets) == 0
    await ws.close()


@pytest.fixture
async def ma_images(env):
    """A stand-in Music Assistant image proxy on 127.0.0.1; the guest server is told it is MA."""
    from aiohttp import web

    async def image(request):
        kind = request.match_info["id"]
        if kind == "missing":
            return web.Response(status=404)
        if kind == "svg":
            return web.Response(body=b"<svg/>", content_type="image/svg+xml")
        if kind == "page":
            return web.Response(text="<html>", content_type="text/html")
        if kind == "large":      # more than one read from the socket, under the limit
            return web.Response(body=bytes(range(256)) * 2000, content_type="image/jpeg")
        if kind == "huge":
            return web.Response(body=b"\0" * (2 * 1024 * 1024 + 10), content_type="image/jpeg")
        return web.Response(body=b"\x89PNG" + request.query["size"].encode(), content_type="image/png")
    app = web.Application()
    app.router.add_get("/imageproxy/{id}", image)
    ma = TestServer(app)
    await ma.start_server()
    base = f"http://127.0.0.1:{ma.port}"
    env.client.server_info.base_url = base
    yield base
    await ma.close()


async def test_image_proxy_hands_on_ma_images_only(env, ma_images):
    r = await env.tc.get(env.base + "api/img", params={"u": f"{ma_images}/imageproxy/cover1?size=512"})
    assert r.status == 200 and await r.read() == b"\x89PNG512"
    assert r.content_type == "image/png" and r.headers["X-Content-Type-Options"] == "nosniff"
    r = await env.tc.get(env.base + "api/img", params={"u": f"{ma_images}/imageproxy/cover1"})
    assert await r.read() == b"\x89PNG256"         # the default size
    r = await env.tc.get(env.base + "api/img", params={"u": f"{ma_images}/imageproxy/large"})
    assert r.status == 200 and await r.read() == bytes(range(256)) * 2000   # whole, not its first part
    for kind, message in (("missing", "Image not available"), ("svg", "Image not available"),
                          ("page", "Image not available"), ("huge", "Image too large")):
        r = await env.tc.get(env.base + "api/img", params={"u": f"{ma_images}/imageproxy/{kind}"})
        assert r.status == 502 and (await r.json()) == {"error": message}, kind
