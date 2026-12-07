"""The app's D-Bus endpoints on a real session bus: the private one tests/conftest.py starts
(never the desktop's). Stand-ins for the services on the other side (the Flatpak portal, the
desktop portal) own their real names on that bus."""

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from dbus_next import Message, MessageType, Variant
from dbus_next.aio import MessageBus
from dbus_next.service import ServiceInterface, method, signal

from couchside.core import flatpak_portal as fp
from couchside.core import idle_inhibit as ii
from couchside.core.bridge_control import BUS_NAME, OBJECT_PATH
from couchside.core.connection import ConnState
from couchside.core.settings import AppSettings
from tests.conftest import settle, until

PEERS = Path(__file__).parent / "peers"


@pytest.fixture
def bus_address(private_bus):
    if private_bus is None:
        pytest.skip("needs dbus-daemon")
    return private_bus


async def execute(bus, request):
    reply = await bus.call(Message(destination=BUS_NAME, path=OBJECT_PATH, interface=BUS_NAME,
                                   member="Execute", signature="s", body=[json.dumps(request)]))
    assert reply.message_type == MessageType.METHOD_RETURN, reply.body
    return json.loads(reply.body[0])


# --- the UI control endpoint (bigscreen-bridge talks to it) ------------------------------

@pytest.fixture
async def ui(bus_address, qt_app, tmp_path, monkeypatch):
    from couchside.ui.bridge_control import UiControl
    from couchside.ui.controller import AppController
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    controller = AppController(AppSettings())
    controller.conn.client = NS(players=[], music=NS())
    controller.conn.state = ConnState.CONNECTED
    control = UiControl()
    assert await control.acquire() is True
    control.attach(controller)
    control.navigationRequested.connect(lambda request_id, *_: control.completeNavigation(request_id, True))
    caller = await MessageBus().connect()
    yield NS(control=control, controller=controller, caller=caller)
    caller.disconnect()
    control.close()
    await controller.close()


async def test_the_first_instance_owns_the_name_and_answers_on_the_bus(ui):
    state = await execute(ui.caller, {"id": "1", "command": "get_state"})
    assert state["ok"] and state["result"]["ready"] and state["result"]["music_assistant_ready"]
    assert state["result"]["view"] == {"type": "now_playing", "id": ""}
    opened = await execute(ui.caller, {"id": "2", "command": "navigate", "content_type": "video",
                                       "content_id": "library://video/1"})
    assert opened["ok"] is False and opened["error"]["code"] == "unsupported"       # not a kind it shows
    shown = await execute(ui.caller, {"id": "2b", "command": "navigate", "content_type": "now_playing",
                                      "content_id": ""})
    assert shown["ok"] and shown["result"]["view"] == {"type": "now_playing", "id": ""}
    played = await execute(ui.caller, {"id": "3", "command": "play"})
    assert played["error"]["code"] == "unsupported"                                   # UI commands only


async def test_state_changes_are_signalled_on_the_bus(ui):
    heard = []
    await ui.caller.call(Message(destination="org.freedesktop.DBus", path="/org/freedesktop/DBus",
                                 interface="org.freedesktop.DBus", member="AddMatch", signature="s",
                                 body=[f"type='signal',interface='{BUS_NAME}',member='StateChanged'"]))
    ui.caller.add_message_handler(lambda m: heard.append(m.member) if m.member == "StateChanged" else None)
    ui.controller.conn.state = ConnState.RECONNECTING
    ui.controller.changed.emit()
    await until(lambda: heard == ["StateChanged"], what="the StateChanged signal")
    ui.controller.changed.emit()               # nothing in the published state changed
    await settle(0.1)
    assert heard == ["StateChanged"]
    state = await execute(ui.caller, {"id": "s", "command": "get_state"})
    assert state["result"]["music_assistant_ready"] is False


async def test_a_second_instance_focuses_the_first_and_steps_aside(ui):
    from couchside.ui.bridge_control import UiControl
    focused = []
    ui.control.navigationRequested.connect(lambda request_id, kind, _payload: focused.append(kind))
    second = UiControl()
    try:
        assert await second.acquire() is False
        assert focused == ["focus"] and second.endpoint is None
    finally:
        second.close()


async def test_a_second_instance_fails_when_the_first_cannot_answer(ui):
    from couchside.ui.bridge_control import UiControl
    ui.control.NAVIGATION_TIMEOUT = 0.05
    ui.control.navigationRequested.disconnect()            # the first window never acknowledges
    second = UiControl()
    try:
        with pytest.raises(RuntimeError, match="existing Couchside UI is not ready"):
            await second.acquire()
    finally:
        second.close()


async def test_a_crash_inside_a_command_is_an_error_reply_not_a_dead_endpoint(ui, caplog):
    def broken():
        raise RuntimeError("bug in the snapshot")
    ui.control.dispatcher.snapshot = broken
    reply = await execute(ui.caller, {"id": "boom", "command": "get_state"})
    assert reply == {"id": "boom", "ok": False,
                     "error": {"code": "internal_error", "message": "UI operation failed"}}
    assert "Couchside UI command failed" in caplog.text

    async def broken_handle(payload):
        raise RuntimeError("bug before parsing")
    ui.control.dispatcher.handle = broken_handle
    reply = await ui.caller.call(Message(destination=BUS_NAME, path=OBJECT_PATH, interface=BUS_NAME,
                                         member="Execute", signature="s", body=["not json"]))
    assert json.loads(reply.body[0])["id"] is None and json.loads(reply.body[0])["ok"] is False


# --- self-update through the Flatpak portal ----------------------------------------------

class FakePortal(ServiceInterface):
    """org.freedesktop.portal.Flatpak, as far as the updater uses it."""

    def __init__(self, monitor):
        super().__init__(fp.PORTAL_IFACE)
        self.monitor, self.spawned = monitor, []

    @method()
    def CreateUpdateMonitor(self, options: "a{sv}") -> "o":  # noqa: F722, F821 - D-Bus type signatures
        return MONITOR_PATH

    @method()
    def Spawn(self, cwd: "ay", argv: "aay", fds: "a{uh}", envs: "a{ss}", flags: "u",  # noqa: F722, F821 - D-Bus type signatures
              options: "a{sv}") -> "u":  # noqa: F722, F821 - D-Bus type signatures
        self.spawned.append(([bytes(a) for a in argv], envs, flags))
        return 4242


class FakeMonitor(ServiceInterface):
    def __init__(self):
        super().__init__(fp.MONITOR_IFACE)
        self.calls = []

    @method()
    def Update(self, parent_window: "s", options: "a{sv}"):  # noqa: F722, F821 - D-Bus type signatures
        self.calls.append("Update")
        self.Progress({"n_ops": Variant("u", 1), "op": Variant("u", 0), "progress": Variant("u", 50),
                       "status": Variant("u", 0)})
        self.Progress({"status": Variant("u", 2)})

    @method()
    def Close(self):
        self.calls.append("Close")

    @signal()
    def UpdateAvailable(self, info) -> "a{sv}":  # noqa: F722 - D-Bus type signatures
        return info

    @signal()
    def Progress(self, info) -> "a{sv}":  # noqa: F722 - D-Bus type signatures
        return info


MONITOR_PATH = "/org/freedesktop/portal/Flatpak/update_monitor/1_42/couchside1"


@pytest.fixture
async def portal(bus_address):
    bus = await MessageBus().connect()
    monitor = FakeMonitor()
    service = FakePortal(monitor)
    bus.export(fp.PATH, service)
    bus.export(MONITOR_PATH, monitor)
    await bus.request_name(fp.PORTAL)
    yield service
    bus.disconnect()


async def test_update_through_the_portal_on_a_real_bus(portal):
    events = []
    updater = fp.PortalUpdater()                 # the default: the session bus
    assert await updater.start(lambda info: events.append(("available", info)),
                               lambda p: events.append(("progress", p))) is True
    portal.monitor.UpdateAvailable({"running-commit": Variant("s", "old"),
                                    "local-commit": Variant("s", "old"),
                                    "remote-commit": Variant("s", "new")})
    await until(lambda: len(events) == 1, what="UpdateAvailable")
    assert events[0] == ("available", {"running-commit": "old", "local-commit": "old",
                                       "remote-commit": "new"})
    assert await updater.update() is True
    await until(lambda: len(events) == 3, what="the update's progress")
    assert events[1:] == [("progress", fp.Progress("running", 50, "")),
                          ("progress", fp.Progress("done", 0, ""))]
    assert await updater.spawn_latest(["couchside", "--screen=settings"], {"A": "b"}) == 4242
    assert portal.spawned == [([b"couchside\0", b"--screen=settings\0"], {"A": "b"},
                               fp.SPAWN_LATEST_VERSION)]
    await updater.close()
    await until(lambda: portal.monitor.calls == ["Update", "Close"], what="the monitor to be closed")


async def test_no_portal_on_the_bus_means_no_updates(bus_address):
    updater = fp.PortalUpdater()
    assert await updater.start(lambda info: None, lambda p: None) is False
    assert await updater.update() is False
    await updater.close()


# --- autostart through the Background portal ----------------------------------------------

@pytest.fixture
async def background_portal(bus_address, tmp_path):
    """A stand-in org.freedesktop.portal.Desktop in its own process (the app calls it with a
    blocking Qt call, so it can't live in this one). It writes what it was asked to a file."""
    procs = []

    async def start(mode):
        log = tmp_path / f"portal-{mode}.json"
        proc = await asyncio.create_subprocess_exec(
            sys.executable, str(PEERS / "background_portal.py"), mode, str(log),
            stdout=asyncio.subprocess.PIPE)
        procs.append(proc)
        assert (await asyncio.wait_for(proc.stdout.readline(), 10)).strip() == b"ready"
        return log
    yield start
    for proc in procs:
        if proc.returncode is None:
            proc.terminate()
        await proc.wait()


@pytest.fixture
async def qt_events(qt_app):
    """The app runs Qt inside asyncio (qasync); here Qt's events are handed out by a task,
    so a D-Bus signal reaches its Qt slot while the test awaits."""
    from PySide6.QtCore import QCoreApplication

    async def pump():
        while True:
            QCoreApplication.processEvents()
            await asyncio.sleep(0.01)
    task = asyncio.ensure_future(pump())
    yield
    task.cancel()


@pytest.mark.parametrize("mode,granted", [("grant", True), ("deny", False)])
async def test_autostart_is_asked_of_the_background_portal(background_portal, qt_events, mode, granted):
    from couchside.sendspin.autostart import REASON, request_autostart
    log = await background_portal(mode)
    assert await request_autostart(True, timeout=10) is granted
    asked = json.loads(log.read_text())
    assert asked["parent_window"] == ""
    assert asked["options"] == {"handle_token": asked["options"]["handle_token"], "reason": REASON,
                                "autostart": True, "commandline": ["couchside-sendspin"],
                                "dbus-activatable": False}
    assert asked["options"]["handle_token"].startswith("couchside_")


async def test_autostart_gives_up_when_the_portal_never_answers(background_portal, qt_events, caplog):
    from couchside.sendspin.autostart import request_autostart
    await background_portal("silent")
    assert await request_autostart(True, timeout=0.3) is False
    assert "Background portal did not answer" in caplog.text


async def test_autostart_refused_by_the_portal(background_portal, qt_events, caplog):
    from couchside.sendspin.autostart import request_autostart
    await background_portal("error")
    assert await request_autostart(False, timeout=5) is False
    assert "RequestBackground failed" in caplog.text


async def test_autostart_without_a_portal(bus_address, qt_events, caplog):
    from couchside.sendspin.autostart import request_autostart
    assert await request_autostart(True, timeout=5) is False     # nobody owns the portal's name
    assert "RequestBackground failed" in caplog.text


def test_autostart_without_any_session_bus():
    """Qt keeps its session-bus connection for the whole process, so this runs in one of its own."""
    import os
    import subprocess
    env = {**os.environ, "DBUS_SESSION_BUS_ADDRESS": "unix:path=/nonexistent/couchside-no-bus"}
    script = ("import asyncio; from couchside.sendspin.autostart import request_autostart; "
              "print(asyncio.run(request_autostart(True, timeout=5)))")
    done = subprocess.run([sys.executable, "-c", script], check=False, env=env, capture_output=True,
                          text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "False" and "No session bus" in done.stderr


# --- holding the screen saver off through the Inhibit portal ------------------------------

class FakeRequest(ServiceInterface):
    def __init__(self, closed):
        super().__init__(ii.REQUEST_IFACE)
        self.closed = closed

    @method()
    def Close(self):
        self.closed()


class FakeInhibitPortal(ServiceInterface):
    """org.freedesktop.portal.Inhibit, as xdg-desktop-portal offers it: Inhibit returns a
    Request handle (under the caller's name and token) that is closed to let go."""

    def __init__(self, bus):
        super().__init__(ii.INHIBIT_IFACE)
        self.bus, self.sender = bus, None
        self.asked, self.held = [], set()

    def note_sender(self, msg):
        if msg.member == "Inhibit":
            self.sender = msg.sender

    @method()
    def Inhibit(self, window: "s", flags: "u", options: "a{sv}") -> "o":  # noqa: F722, F821 - D-Bus type signatures
        plain = {key: value.value for key, value in options.items()}
        self.asked.append((window, flags, plain))
        caller = self.sender.lstrip(":").replace(".", "_")
        handle = f"{ii.PORTAL_PATH}/request/{caller}/{plain['handle_token']}"
        request = FakeRequest(lambda: (self.held.discard(handle), self.bus.unexport(handle)))
        self.bus.export(handle, request)
        self.held.add(handle)
        return handle


class FakeScreenSaver(ServiceInterface):
    def __init__(self):
        super().__init__(ii.SCREENSAVER)
        self.held = {}

    @method()
    def Inhibit(self, application_name: "s", reason_for_inhibit: "s") -> "u":  # noqa: F821 - D-Bus type signatures
        cookie = len(self.held) + 11
        self.held[cookie] = (application_name, reason_for_inhibit)
        return cookie

    @method()
    def UnInhibit(self, cookie: "u"):  # noqa: F821 - D-Bus type signatures
        self.held.pop(cookie)


@pytest.fixture
async def inhibit_portal(bus_address):
    bus = await MessageBus().connect()
    service = FakeInhibitPortal(bus)
    bus.add_message_handler(service.note_sender)
    bus.export(ii.PORTAL_PATH, service)
    await bus.request_name(ii.PORTAL)
    yield service
    bus.disconnect()


@pytest.fixture
async def screensaver(bus_address):
    bus = await MessageBus().connect()
    service = FakeScreenSaver()
    bus.export(ii.SCREENSAVER_PATH, service)
    await bus.request_name(ii.SCREENSAVER)
    yield service
    bus.disconnect()


async def test_idle_inhibition_through_the_portal_on_a_real_bus(inhibit_portal):
    inhibitor = ii.IdleInhibitor()               # the default: the session bus
    inhibitor.want(True)
    await inhibitor.settled()
    assert inhibitor.held and len(inhibit_portal.held) == 1
    window, flags, options = inhibit_portal.asked[0]
    assert (window, flags, options["reason"]) == ("", 8, "Music is playing in Couchside")
    inhibitor.want(False)
    await inhibitor.settled()
    await until(lambda: not inhibit_portal.held, what="the request to be closed")
    await inhibitor.close()


async def test_idle_inhibition_falls_back_to_the_screensaver_interface(screensaver):
    inhibitor = ii.IdleInhibitor()
    inhibitor.want(True)
    await inhibitor.settled()
    assert inhibitor.held
    assert list(screensaver.held.values()) == [("io.github.shreyasajj.Couchside",
                                                "Music is playing in Couchside")]
    await inhibitor.close()
    await until(lambda: not screensaver.held, what="UnInhibit")


async def test_no_inhibit_service_on_the_bus_is_logged_once(bus_address, caplog):
    inhibitor = ii.IdleInhibitor()
    inhibitor.want(True)
    await inhibitor.settled()
    assert not inhibitor.held
    assert caplog.text.count("cannot keep the screen saver away") == 1
    await inhibitor.close()


async def test_the_app_in_front_and_playing_holds_the_screen_saver_off(inhibit_portal, qt_app, tmp_path,
                                                                     monkeypatch):
    from PySide6.QtCore import Qt

    from couchside.core.playback import NowPlaying
    from couchside.ui.controller import AppController
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    controller = AppController(AppSettings())
    controller.playback.now_playing = NowPlaying("T", "A", "B", "", "playing")
    controller.on_application_state(Qt.ApplicationState.ApplicationActive)
    await until(lambda: len(inhibit_portal.held) == 1, what="the inhibition")
    controller.on_application_state(Qt.ApplicationState.ApplicationInactive)
    await until(lambda: not inhibit_portal.held, what="the release when another app is in front")
    controller.on_application_state(Qt.ApplicationState.ApplicationActive)
    await until(lambda: len(inhibit_portal.held) == 1, what="the inhibition again")
    await controller.close()                     # quitting lets go
    await until(lambda: not inhibit_portal.held, what="the release on quit")
    assert len(inhibit_portal.asked) == 2
