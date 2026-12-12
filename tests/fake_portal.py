"""A small guest Wi-Fi portal for tests: `GET /auth/lookup?ip=<address>` as the real one answers it
(guest-wifi-portal, the lookup endpoint), on 127.0.0.1.

- Only a caller in `networks` (GUEST_LOOKUP_NETWORKS) gets an answer (403 otherwise), and only with
  `Authorization: Bearer <token>` (401 otherwise). `networks` or `token` empty: 404 (off).
- `ip` must be the only parameter, given once, a literal address; anything else is 400.
- An address outside `untrusted` (the guest networks) is allowed as `outside-untrusted-networks`
  without a name; inside, a device in `devices` is allowed at its level ("standard" or "elevated")
  with its owner's name from `names` (or null); an unknown device is `{"allowed": false}`.
- `mode` makes it misbehave: "down" (503), "error" (500), "redirect" (302), "slow" (answers late).
  `answer = (status, raw body)` makes it answer exactly that. `outside_name` puts a name in the
  answer for clients outside the guest networks (the real portal never does).
- `garbage()` gives another port that doesn't speak HTTP at all.
Every request is kept in `requests` (method, path, query, headers, peer).
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
from urllib.parse import parse_qsl

from aiohttp import web

TOKEN = "fake-portal-lookup-token-0123456789abcdef"
LEVELS = ("standard", "elevated")


class FakePortal:
    def __init__(self, networks=("127.0.0.1/32",), untrusted=("10.0.20.0/24", "2001:db8:20::/64"),
                 token=TOKEN):
        self.networks = [ipaddress.ip_network(n) for n in networks]
        self.untrusted = [ipaddress.ip_network(n) for n in untrusted]
        self.token = token
        self.devices: dict[str, str] = {}      # ip -> "standard" | "elevated"
        self.names: dict[str, str] = {}        # ip -> the owner's display name
        self.outside_name: str | None = None
        self.mode = ""
        self.answer: tuple[int, bytes] | None = None
        self.delay = 5.0
        self.requests: list[dict] = []
        self.runner: web.AppRunner | None = None
        self.port = 0
        self._garbage: asyncio.Server | None = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @staticmethod
    def _in(ip, nets) -> bool:
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            return False
        return any(addr.version == n.version and addr in n for n in nets)

    @staticmethod
    def _json(obj) -> web.Response:
        return web.Response(text=json.dumps(obj), content_type="application/json",
                            headers={"Cache-Control": "no-store"})

    async def lookup(self, request: web.Request) -> web.Response:
        # the query as sent on the wire (aiohttp's query_string is already decoded)
        self.requests.append({"method": request.method, "path": request.path,
                              "query": request.raw_path.partition("?")[2],
                              "headers": dict(request.headers), "peer": request.remote})
        if self.mode == "slow":
            await asyncio.sleep(self.delay)
        if self.mode == "down":
            return web.Response(status=503, text="Access could not be checked right now.")
        if self.mode == "error":
            return web.Response(status=500, text="boom")
        if self.mode == "redirect":
            raise web.HTTPFound("/login")
        if self.answer is not None:
            status, raw = self.answer
            return web.Response(status=status, body=raw, content_type="application/json")
        if not self.networks or not self.token:
            return web.Response(status=404, text="Not Found")
        if not self._in(request.remote, self.networks):
            return web.Response(status=403, text="Forbidden")
        if request.headers.get("Authorization") != f"Bearer {self.token}":
            return web.Response(status=401, text="Unauthorized")
        pairs = parse_qsl(request.raw_path.partition("?")[2], keep_blank_values=True)
        if len(pairs) != 1 or pairs[0][0] != "ip":
            return web.Response(status=400, text="Bad request")
        try:
            client = str(ipaddress.ip_address(pairs[0][1]))
        except ValueError:
            return web.Response(status=400, text="Bad request")
        if not self._in(client, self.untrusted):
            return self._json({"allowed": True, "access": "outside-untrusted-networks",
                               "name": self.outside_name})
        level = self.devices.get(client)
        if level not in LEVELS:
            return self._json({"allowed": False})
        return self._json({"allowed": True, "access": level, "name": self.names.get(client)})

    async def verify(self, request: web.Request) -> web.Response:
        """The ForwardAuth endpoint: Couchside must never call it."""
        self.requests.append({"method": request.method, "path": request.path, "query": request.query_string,
                              "headers": dict(request.headers), "peer": request.remote})
        return web.Response(text="ok")

    async def login(self, request: web.Request) -> web.Response:
        self.requests.append({"path": request.path})
        return self._json({"allowed": True, "access": "elevated", "name": "From a redirect"})

    async def _garbage_reply(self, reader, writer):
        self.requests.append({"path": "garbage"})
        await reader.read(1024)
        writer.write(b"\x00\x01 this is not HTTP\r\n\r\n")
        await writer.drain()
        writer.close()

    async def start(self) -> FakePortal:
        app = web.Application()
        app.router.add_route("*", "/auth/lookup", self.lookup)
        app.router.add_route("*", "/auth/verify", self.verify)
        app.router.add_get("/login", self.login)
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]
        return self

    async def garbage(self) -> str:
        """Another port that answers with bytes that aren't HTTP; its base URL."""
        self._garbage = await asyncio.start_server(self._garbage_reply, "127.0.0.1", 0)
        return f"http://127.0.0.1:{self._garbage.sockets[0].getsockname()[1]}"

    async def stop(self) -> None:
        if self._garbage is not None:
            self._garbage.close()
            await self._garbage.wait_closed()
        if self.runner is not None:
            await self.runner.cleanup()
