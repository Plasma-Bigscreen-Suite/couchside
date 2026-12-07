"""Keep the screen saver away while music plays with Couchside in front.

An idle inhibition through the desktop portal (org.freedesktop.portal.Inhibit, flag 8 =
idle), which a Flatpak may ask for without extra permissions; closing the returned Request
releases it. On Plasma the portal hands it to PowerDevil's PolicyAgent as a "block" lock on
"idle", which screen savers such as Plasma Ambient honour. Without the portal (a run outside
Flatpak on a desktop without one) it falls back to org.freedesktop.ScreenSaver.Inhibit. When
neither answers it logs once and carries on. Qt-free (dbus-next)."""

from __future__ import annotations

import asyncio
import itertools
import logging
from collections.abc import Awaitable, Callable
from typing import Any

log = logging.getLogger(__name__)

APP_ID = "io.github.shreyasajj.Couchside"
REASON = "Music is playing in Couchside"

PORTAL = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
INHIBIT_IFACE = "org.freedesktop.portal.Inhibit"
REQUEST_IFACE = "org.freedesktop.portal.Request"
INHIBIT_IDLE = 8

SCREENSAVER = "org.freedesktop.ScreenSaver"
SCREENSAVER_PATH = "/org/freedesktop/ScreenSaver"

_tokens = itertools.count(1)


async def _session_bus():
    from dbus_next.aio import MessageBus
    return await MessageBus().connect()


async def _call(bus, destination: str, path: str, iface: str, member: str, signature: str = "",
                body=()) -> list:
    from dbus_next import Message, MessageType

    reply = await bus.call(Message(destination=destination, path=path, interface=iface, member=member,
                                   signature=signature, body=list(body)))
    if reply is None or reply.message_type == MessageType.ERROR:
        raise RuntimeError(f"{member}: {getattr(reply, 'error_name', None) or 'no reply'} "
                           f"{(reply.body if reply else '')}".rstrip())
    return reply.body


class IdleInhibitor:
    """Holds one idle inhibition while wanted. `want()` may be called as often as the state
    is looked at: only a change of mind reaches the bus, and calls run one at a time."""

    def __init__(self, bus_factory: Callable[[], Awaitable[Any]] = _session_bus,
                 reason: str = REASON) -> None:
        self._bus_factory = bus_factory
        self._reason = reason
        self._bus = None
        self._wanted = False
        self._release: Callable[[], Awaitable[None]] | None = None
        self._task: asyncio.Task | None = None
        self._warned = False

    @property
    def held(self) -> bool:
        return self._release is not None

    def want(self, on: bool) -> None:
        on = bool(on)
        if on == self._wanted:
            return
        self._wanted = on
        if self._task is None or self._task.done():
            self._task = asyncio.ensure_future(self._settle())

    async def settled(self) -> None:
        """Wait until the bus calls asked for so far are done."""
        while self._task is not None and not self._task.done():
            await asyncio.shield(self._task)

    async def close(self) -> None:
        """Release (on quit) and leave the bus."""
        self.want(False)
        await self.settled()
        if self._bus is not None:
            self._bus.disconnect()
            self._bus = None

    async def _settle(self) -> None:
        while self.held != self._wanted:
            if self._wanted:
                if not await self._inhibit():
                    return      # nothing to hold it with: try again on the next start of music
            else:
                await self._drop()

    async def _inhibit(self) -> bool:
        try:
            if self._bus is None:
                self._bus = await self._bus_factory()
        except Exception as e:
            self._failed(f"no session bus: {e}")
            return False
        errors = []
        for name, take in (("portal", self._portal), ("ScreenSaver", self._screensaver)):
            try:
                self._release = await take(self._bus)
            except Exception as e:
                errors.append(f"{name}: {e}")
                continue
            log.info("screen saver held off through the %s: music playing, Couchside in front", name)
            return True
        self._failed("; ".join(errors))
        return False

    async def _drop(self) -> None:
        release, self._release = self._release, None
        try:
            await release()
            log.info("screen saver no longer held off")
        except Exception as e:
            # Leaving the bus ends the lock too: the desktop drops what a gone client held.
            log.info("could not release the idle inhibition (%s); leaving the bus instead", e)
            self._bus.disconnect()
            self._bus = None

    def _failed(self, why: str) -> None:
        if not self._warned:
            self._warned = True
            log.warning("cannot keep the screen saver away while music plays: %s", why)
        else:
            log.debug("idle inhibition still unavailable: %s", why)

    async def _portal(self, bus) -> Callable[[], Awaitable[None]]:
        from dbus_next import Variant

        options = {"handle_token": Variant("s", f"couchside{next(_tokens)}"),
                   "reason": Variant("s", self._reason)}
        (handle,) = await _call(bus, PORTAL, PORTAL_PATH, INHIBIT_IFACE, "Inhibit", "sua{sv}",
                                ["", INHIBIT_IDLE, options])

        async def release() -> None:
            await _call(bus, PORTAL, handle, REQUEST_IFACE, "Close")
        return release

    async def _screensaver(self, bus) -> Callable[[], Awaitable[None]]:
        (cookie,) = await _call(bus, SCREENSAVER, SCREENSAVER_PATH, SCREENSAVER, "Inhibit", "ss",
                                [APP_ID, self._reason])

        async def release() -> None:
            await _call(bus, SCREENSAVER, SCREENSAVER_PATH, SCREENSAVER, "UnInhibit", "u", [cookie])
        return release
