from couchside.core.discovery import MassServer, _dedupe, choose_server, parse_mass_service

REAL_TXT = {
    b"server_id": b"9cc41ff7c04e48e6a502301970c5af11",
    b"server_version": b"2.10.9",
    b"schema_version": b"65",
    b"base_url": b"http://192.168.30.3:8095",
    b"name": b"Music Assistant (d5369777-music-assistant)",
    b"external_url": None,
}


def test_parse_uses_base_url_txt():
    s = parse_mass_service(REAL_TXT, ["10.0.0.9"], 8095)
    assert s == MassServer(
        server_id="9cc41ff7c04e48e6a502301970c5af11",
        name="Music Assistant (d5369777-music-assistant)",
        base_url="http://192.168.30.3:8095",
        version="2.10.9",
    )


def test_parse_falls_back_to_address():
    txt = {k: v for k, v in REAL_TXT.items() if k != b"base_url"}
    assert parse_mass_service(txt, ["10.0.0.9"], 8095).base_url == "http://10.0.0.9:8095"


def test_parse_brackets_ipv6_address():
    txt = {k: v for k, v in REAL_TXT.items() if k != b"base_url"}
    assert parse_mass_service(txt, ["fe80::1"], 8095).base_url == "http://[fe80::1]:8095"


def test_parse_returns_none_without_address_or_url():
    txt = {k: v for k, v in REAL_TXT.items() if k != b"base_url"}
    assert parse_mass_service(txt, [], 8095) is None


def test_discover_returns_all_servers():
    a = MassServer("a", "A", "http://a:8095", "2.10.9")
    b = MassServer("b", "B", "http://b:8095", "2.10.9")
    a2 = MassServer("a", "A again", "http://a2:8095", "2.10.9")
    assert _dedupe([a, b, a2]) == [a, b]


def _srv(sid, url):
    return MassServer(server_id=sid, name=sid, base_url=url, version="2.10.9")


def test_choose_server_prefers_the_one_used_before():
    servers = [_srv("a", "http://a:8095"), _srv("b", "http://b:8095")]
    assert choose_server(servers, "b").server_id == "b"


def test_choose_server_first_when_no_preference_or_gone():
    servers = [_srv("a", "http://a:8095"), _srv("b", "http://b:8095")]
    assert choose_server(servers, None).server_id == "a"
    assert choose_server(servers, "zzz").server_id == "a"
    assert choose_server([], "a") is None


async def test_discover_resolves_what_the_browser_finds(monkeypatch):
    """discover_mass on a stand-in zeroconf: two announcements of one server and one that
    doesn't resolve give one server, and the browser and zeroconf are closed."""
    import asyncio
    from types import SimpleNamespace as NS

    from zeroconf import ServiceStateChange

    from couchside.core import discovery

    log = []

    class Zeroconf:
        def __init__(self):
            self.zeroconf = NS()

        async def async_close(self):
            log.append("zeroconf closed")

    class Info:
        def __init__(self, service_type, name):
            assert service_type == discovery.SERVICE_TYPE
            self.name, self.port = name, 8095
            self.properties = {**REAL_TXT, b"base_url": None}

        async def async_request(self, zc, timeout_ms):
            await asyncio.sleep(0.05)          # still resolving when the browse time is up
            return "silent" not in self.name

        def parsed_scoped_addresses(self):
            return [] if "noaddress" in self.name else ["10.0.0.9"]

    class Browser:
        def __init__(self, zc, service_type, handlers):
            assert service_type == discovery.SERVICE_TYPE
            for name in ("ma", "ma-again", "silent", "noaddress"):
                handlers[0](zc, service_type, f"{name}.{service_type}", ServiceStateChange.Added)
            handlers[0](zc, service_type, f"gone.{service_type}", ServiceStateChange.Removed)

        async def async_cancel(self):
            log.append("browser cancelled")

    monkeypatch.setattr("zeroconf.asyncio.AsyncZeroconf", Zeroconf)
    monkeypatch.setattr("zeroconf.asyncio.AsyncServiceInfo", Info)
    monkeypatch.setattr("zeroconf.asyncio.AsyncServiceBrowser", Browser)
    servers = await discovery.discover_mass(timeout=0.01)
    assert servers == [MassServer(server_id="9cc41ff7c04e48e6a502301970c5af11",
                                  name="Music Assistant (d5369777-music-assistant)",
                                  base_url="http://10.0.0.9:8095", version="2.10.9")]
    assert log == ["browser cancelled", "zeroconf closed"]


async def test_discover_with_nothing_on_the_network(monkeypatch):
    from types import SimpleNamespace as NS

    from couchside.core import discovery

    closed = []

    class Zeroconf:
        zeroconf = NS()

        async def async_close(self):
            closed.append("zeroconf")

    class Browser:
        def __init__(self, *a, **k):
            pass

        async def async_cancel(self):
            closed.append("browser")

    monkeypatch.setattr("zeroconf.asyncio.AsyncZeroconf", Zeroconf)
    monkeypatch.setattr("zeroconf.asyncio.AsyncServiceBrowser", Browser)
    assert await discovery.discover_mass(timeout=0.01) == []
    assert closed == ["browser", "zeroconf"]
