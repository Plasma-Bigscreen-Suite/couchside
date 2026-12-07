import asyncio
import logging

import pytest
from dbus_next import Message, MessageType

from couchside.core import idle_inhibit as ii

HANDLE = "/org/freedesktop/portal/desktop/request/1_42/couchside1"


def error(text):
    return Message(message_type=MessageType.ERROR, reply_serial=1, signature="s", body=[text],
                   error_name="org.freedesktop.DBus.Error.ServiceUnknown")


class FakeBus:
    """Answers like the desktop portal (and, when told, like org.freedesktop.ScreenSaver)."""

    def __init__(self, portal=True, screensaver=True):
        self.calls = []
        self.portal, self.screensaver = portal, screensaver
        self.disconnected = False
        self.gate = None          # an asyncio.Event: Inhibit answers only once it is set

    async def call(self, msg):
        self.calls.append(msg)
        if self.gate is not None and msg.member == "Inhibit":
            await self.gate.wait()
        if msg.destination == ii.PORTAL and not self.portal:
            return error("no portal")
        if msg.destination == ii.SCREENSAVER and not self.screensaver:
            return error("no screensaver")
        if msg.member == "Inhibit" and msg.interface == ii.INHIBIT_IFACE:
            return Message(message_type=MessageType.METHOD_RETURN, reply_serial=1, signature="o",
                           body=[HANDLE])
        if msg.member == "Inhibit":
            return Message(message_type=MessageType.METHOD_RETURN, reply_serial=1, signature="u", body=[7])
        return Message(message_type=MessageType.METHOD_RETURN, reply_serial=1)

    def disconnect(self):
        self.disconnected = True

    def members(self):
        return [(m.interface, m.member) for m in self.calls]


def inhibitor(bus, **kw):
    connects = []

    async def factory():
        connects.append(1)
        return bus
    inh = ii.IdleInhibitor(bus_factory=factory, **kw)
    inh.connects = connects
    return inh


async def settled(inh):
    await inh.settled()


INHIBIT = (ii.INHIBIT_IFACE, "Inhibit")
CLOSE = (ii.REQUEST_IFACE, "Close")


async def test_wanting_it_takes_an_idle_inhibition_through_the_portal():
    bus = FakeBus()
    inh = inhibitor(bus)
    inh.want(True)
    await settled(inh)
    assert inh.held and bus.members() == [INHIBIT]
    call = bus.calls[0]
    assert (call.destination, call.path, call.signature) == (ii.PORTAL, ii.PORTAL_PATH, "sua{sv}")
    window, flags, options = call.body
    assert window == "" and flags == ii.INHIBIT_IDLE == 8
    assert options["reason"].value == "Music is playing in Couchside"
    assert options["handle_token"].value.startswith("couchside")


async def test_not_wanting_it_closes_the_request():
    bus = FakeBus()
    inh = inhibitor(bus)
    inh.want(True)
    await settled(inh)
    inh.want(False)
    await settled(inh)
    assert not inh.held and bus.members() == [INHIBIT, CLOSE]
    close = bus.calls[1]
    assert (close.destination, close.path) == (ii.PORTAL, HANDLE)


async def test_wanting_it_again_takes_a_new_one():
    bus = FakeBus()
    inh = inhibitor(bus)
    for on in (True, False, True):
        inh.want(on)
        await settled(inh)
    assert inh.held and bus.members() == [INHIBIT, CLOSE, INHIBIT]
    assert inh.connects == [1]                      # one bus connection, kept
    tokens = [m.body[2]["handle_token"].value for m in bus.calls if m.member == "Inhibit"]
    assert tokens[0] != tokens[1]


async def test_asking_twice_while_held_calls_the_portal_once():
    bus = FakeBus()
    inh = inhibitor(bus)
    inh.want(True)
    inh.want(True)
    await settled(inh)
    inh.want(True)
    await settled(inh)
    assert bus.members() == [INHIBIT]


async def test_releasing_when_nothing_is_held_calls_nothing():
    bus = FakeBus()
    inh = inhibitor(bus)
    inh.want(False)
    await settled(inh)
    assert bus.calls == [] and inh.connects == []


async def test_a_quick_on_off_calls_nothing():
    bus = FakeBus()
    inh = inhibitor(bus)
    inh.want(True)
    inh.want(False)                                  # before anything was sent
    await settled(inh)
    assert not inh.held and bus.calls == []


async def test_off_while_the_inhibit_call_is_in_flight_releases_when_it_returns():
    bus = FakeBus()
    bus.gate = asyncio.Event()
    inh = inhibitor(bus)
    inh.want(True)
    await asyncio.sleep(0.01)
    assert bus.members() == [INHIBIT]                # sent, not answered yet
    inh.want(False)
    inh.want(True)
    inh.want(False)
    bus.gate.set()
    await settled(inh)
    assert not inh.held and bus.members() == [INHIBIT, CLOSE]


async def test_close_releases_and_leaves_the_bus():
    bus = FakeBus()
    inh = inhibitor(bus)
    inh.want(True)
    await settled(inh)
    await inh.close()
    assert not inh.held and bus.members() == [INHIBIT, CLOSE] and bus.disconnected
    await inh.close()                                # twice is fine
    assert bus.members() == [INHIBIT, CLOSE]


async def test_close_while_the_inhibit_call_is_in_flight_still_releases():
    bus = FakeBus()
    bus.gate = asyncio.Event()
    inh = inhibitor(bus)
    inh.want(True)
    await asyncio.sleep(0.01)
    asyncio.get_running_loop().call_later(0.01, bus.gate.set)
    await inh.close()                                # no settled() first
    assert not inh.held and bus.members() == [INHIBIT, CLOSE] and bus.disconnected


async def test_close_without_ever_inhibiting_connects_nothing():
    inh = inhibitor(FakeBus())
    await inh.close()
    assert inh.connects == []


async def test_without_the_portal_it_falls_back_to_the_screensaver_interface():
    bus = FakeBus(portal=False)
    inh = inhibitor(bus)
    inh.want(True)
    await settled(inh)
    assert inh.held
    call = bus.calls[-1]
    assert (call.destination, call.path, call.interface, call.member, call.signature) == (
        ii.SCREENSAVER, ii.SCREENSAVER_PATH, ii.SCREENSAVER, "Inhibit", "ss")
    assert call.body == ["io.github.shreyasajj.Couchside", "Music is playing in Couchside"]
    inh.want(False)
    await settled(inh)
    last = bus.calls[-1]
    assert (last.member, last.signature, last.body) == ("UnInhibit", "u", [7])
    assert not inh.held


async def test_no_bus_is_logged_once_and_never_raises(caplog):
    attempts = []

    async def no_bus():
        attempts.append(1)
        raise OSError("no session bus")
    inh = ii.IdleInhibitor(bus_factory=no_bus)
    caplog.set_level(logging.DEBUG, logger=ii.__name__)
    for on in (True, False, True, False, True):
        inh.want(on)
        await settled(inh)
    assert not inh.held and len(attempts) == 3      # tried again on each new start, not more
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 1 and "no session bus" in warnings[0].getMessage()
    await inh.close()


async def test_neither_service_is_logged_once_and_never_raises(caplog):
    bus = FakeBus(portal=False, screensaver=False)
    inh = inhibitor(bus)
    caplog.set_level(logging.DEBUG, logger=ii.__name__)
    inh.want(True)
    await settled(inh)
    inh.want(False)
    await settled(inh)
    inh.want(True)
    await settled(inh)
    assert not inh.held
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 1
    assert "no portal" in warnings[0].getMessage() and "no screensaver" in warnings[0].getMessage()


async def test_a_failed_release_drops_the_bus_so_the_desktop_lets_go(caplog):
    bus = FakeBus()
    inh = inhibitor(bus)
    inh.want(True)
    await settled(inh)

    async def gone(msg):                             # no reply at all
        bus.calls.append(msg)
    bus.call = gone
    caplog.set_level(logging.DEBUG, logger=ii.__name__)
    inh.want(False)
    await settled(inh)
    assert not inh.held and bus.disconnected        # leaving the bus ends the request
    assert any("Close: no reply" in r.getMessage() for r in caplog.records)
    bus.call = FakeBus.call.__get__(bus)
    bus.disconnected = False
    inh.want(True)                                   # a fresh connection next time
    await settled(inh)
    assert inh.held and inh.connects == [1, 1]


async def test_the_reason_can_be_changed():
    bus = FakeBus()
    inh = inhibitor(bus, reason="Something else")
    inh.want(True)
    await settled(inh)
    assert bus.calls[0].body[2]["reason"].value == "Something else"


@pytest.mark.parametrize("held", [False, True])
async def test_settled_returns_at_once_when_nothing_is_pending(held):
    bus = FakeBus()
    inh = inhibitor(bus)
    if held:
        inh.want(True)
        await settled(inh)
    await asyncio.wait_for(inh.settled(), 1)
    assert inh.held is held
