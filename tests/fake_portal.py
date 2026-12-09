"""A small guest Wi-Fi portal for tests: `/auth/verify` as the real one answers it
(opnsense-login/portal app/routes/forwardauth.py), on 127.0.0.1.

- Only a caller in `trusted` that sends X-Forwarded-For gets an answer; anyone else gets 403.
- The client is the right-most X-Forwarded-For hop that isn't trusted.
- `required_access` must be `standard` or `elevated` (none means standard); anything else is 400.
- Clients outside `untrusted` (the guest networks) pass both checks with
  `X-Guest-Access: outside-untrusted-networks`; inside, a device in `devices` passes when its level
  satisfies the check (200 with its level), else 403; an unknown device gets 403.
- `mode` makes it misbehave: "down" (503), "error" (500), "bad-request" (400), "redirect" (302),
  "slow" (answers late),
  "garbage" (not HTTP at all), "no-header" (200 without X-Guest-Access).
- A device whose address is in `names` also gets `X-Guest-Name` on its 200: the person's name,
  percent-encoded UTF-8, as the portal change in docs/guest-portal.md sends it. `name_mode` changes
  that: "omit" (no header, as today's portal), "raw" (the text as is, not encoded), "twice" (the
  header two times), "outside" (a name for clients outside the guest networks too, from
  `names["outside"]`), "on-denial" (a name on a 403 too). Otherwise a denial carries no name.
Every request is kept in `requests` (method, path, query, headers, peer).
"""

from __future__ import annotations

import asyncio
import ipaddress
from urllib.parse import parse_qsl, quote

from aiohttp import web
from multidict import CIMultiDict

LEVELS = ("standard", "elevated")


class FakePortal:
    def __init__(self, trusted=("127.0.0.1/32",), untrusted=("10.0.20.0/24",)):
        self.trusted = [ipaddress.ip_network(n) for n in trusted]
        self.untrusted = [ipaddress.ip_network(n) for n in untrusted]
        self.devices: dict[str, str] = {}      # ip -> "standard" | "elevated"
        self.names: dict[str, str] = {}        # ip -> the owner's display name
        self.name_mode = ""
        self.mode = ""
        self.delay = 5.0
        self.requests: list[dict] = []
        self.runner: web.AppRunner | None = None
        self.port = 0
        self._garbage: asyncio.Server | None = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def _in(self, ip, nets) -> bool:
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            return False
        return any(addr in n for n in nets)

    async def verify(self, request: web.Request) -> web.Response:
        self.requests.append({"method": request.method, "path": request.path, "query": request.query_string,
                              "headers": dict(request.headers), "peer": request.remote})
        if self.mode == "slow":
            await asyncio.sleep(self.delay)
        if self.mode == "down":
            return web.Response(status=503, text="Access could not be checked right now.")
        if self.mode == "error":
            return web.Response(status=500, text="boom")
        if self.mode == "bad-request":
            return web.Response(status=400, text="Access check misconfigured.")
        if self.mode == "redirect":
            raise web.HTTPFound("/login")
        peer, xff = request.remote, request.headers.get("X-Forwarded-For")
        if not self._in(peer, self.trusted) or not xff:
            return web.Response(status=403, text="This service is only available to registered devices.")
        pairs = parse_qsl(request.query_string, keep_blank_values=True)
        if any(k != "required_access" for k, _ in pairs) or len(pairs) > 1 \
                or (pairs and pairs[0][1] not in LEVELS):
            return web.Response(status=400, text="Access check misconfigured.")
        required = pairs[0][1] if pairs else "standard"
        hops = [h.strip() for h in xff.split(",") if h.strip()]
        client = next((h for h in reversed(hops) if not self._in(h, self.trusted)), None)
        if client is None:
            return web.Response(status=403, text="no client")
        headers = {"Cache-Control": "no-store"}
        if self.mode == "no-header":
            return web.Response(text="ok", headers=headers)
        if not self._in(client, self.untrusted):
            outside = CIMultiDict({**headers, "X-Guest-Access": "outside-untrusted-networks"})
            if self.name_mode == "outside":
                outside.add("X-Guest-Name", quote(self.names["outside"], safe=""))
            return web.Response(text="ok", headers=outside)
        level = self.devices.get(client)
        if level is None:
            return web.Response(status=403, text="not registered", headers=self._denial_name(client))
        if LEVELS.index(level) < LEVELS.index(required):
            return web.Response(status=403, text="no permission", headers=self._denial_name(client))
        allowed = CIMultiDict({**headers, "X-Guest-Access": level})
        allowed.extend(self._name(client))
        return web.Response(text="ok", headers=allowed)

    def _denial_name(self, client) -> CIMultiDict:
        return self._name(client) if self.name_mode == "on-denial" else CIMultiDict()

    def _name(self, client) -> CIMultiDict:
        """The X-Guest-Name header(s) for a device on a pass, as `name_mode` says."""
        name = self.names.get(client)
        out = CIMultiDict()
        if name is None or self.name_mode == "omit":
            return out
        value = name if self.name_mode == "raw" else quote(name, safe="")
        out.add("X-Guest-Name", value)
        if self.name_mode == "twice":
            out.add("X-Guest-Name", value)
        return out

    async def login(self, request: web.Request) -> web.Response:
        self.requests.append({"path": request.path})
        return web.Response(text="login page", headers={"X-Guest-Access": "standard"})

    async def _garbage_reply(self, reader, writer):
        self.requests.append({"path": "garbage"})
        await reader.read(1024)
        writer.write(b"\x00\x01 this is not HTTP\r\n\r\n")
        await writer.drain()
        writer.close()

    async def start(self) -> FakePortal:
        app = web.Application()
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
