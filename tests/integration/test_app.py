"""The `couchside` entry point as its own process, on the private session bus the tests run
on (tests/conftest.py), offscreen: one instance at a time, a window that fails to load, and a
whole run from start to quit. `couchside-sendspin` is a stand-in on PATH, so no speaker starts."""

import asyncio
import json
import os
import sys
from pathlib import Path

import pytest

from tests.conftest import free_port

WINDOW = Path(__file__).parent / "qml" / "QuitSoon.qml"
RUN_WITH = ("import sys; from pathlib import Path; from couchside.ui.app import main; "
            "sys.exit(main(Path(sys.argv[1])))")


@pytest.fixture
def bus_address(private_bus):
    if private_bus is None:
        pytest.skip("needs dbus-daemon")
    return private_bus


@pytest.fixture
def home(tmp_path, bus_address):
    """The environment the app process gets: its own XDG directories and a stand-in
    couchside-sendspin that only notes it was started."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    started = tmp_path / "sendspin-started"
    stub = bin_dir / "couchside-sendspin"
    stub.write_text(f'#!/bin/sh\necho started >> "{started}"\n')
    stub.chmod(0o755)
    env = dict(os.environ)
    env.pop("QT_QUICK_CONTROLS_STYLE", None)
    env.update({"QT_QPA_PLATFORM": "offscreen", "PATH": f"{bin_dir}:{env['PATH']}",
                "XDG_CONFIG_HOME": str(tmp_path / "config"), "XDG_STATE_HOME": str(tmp_path / "state"),
                "XDG_DATA_HOME": str(tmp_path / "data"), "XDG_CACHE_HOME": str(tmp_path / "cache")})
    return env, tmp_path, started


async def run_app(env, *args, timeout=60):
    proc = await asyncio.create_subprocess_exec(sys.executable, *args, env=env,
                                                stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise
    return proc.returncode, out.decode(errors="replace") + err.decode(errors="replace")


@pytest.fixture
async def first(qt_app, bus_address):
    """A Couchside UI already running: it owns the control name on the bus."""
    from couchside.ui.bridge_control import UiControl
    control = UiControl()
    assert await control.acquire() is True
    yield control
    control.close()


async def test_a_second_start_brings_the_first_to_the_front_and_exits(home, first):
    env, _tmp, started = home
    from couchside.core.settings import AppSettings
    from couchside.ui.controller import AppController
    controller = AppController(AppSettings())
    first.attach(controller)
    asked = []

    def answer(request_id, kind, _payload):
        asked.append(kind)
        first.completeNavigation(request_id, True)
    first.navigationRequested.connect(answer)
    try:
        rc, output = await run_app(env, "-m", "couchside.ui.app")
    finally:
        await controller.close()
    assert rc == 0, output
    assert asked == ["focus"] and not started.exists()     # no second window, no second speaker


async def test_a_second_start_fails_when_the_first_does_not_answer(home, first):
    env, _tmp, started = home
    first.READY_TIMEOUT = 0.05                              # still starting: never ready
    rc, output = await run_app(env, "-m", "couchside.ui.app")
    assert rc == 1 and "Could not acquire the UI control endpoint" in output
    assert not started.exists()


async def test_a_window_that_does_not_load_ends_the_app(home):
    env, tmp, started = home
    broken = tmp / "Broken.qml"
    broken.write_text("import NoSuchModule\nItem {}\n")
    rc, output = await run_app(env, "-c", RUN_WITH, str(broken))
    assert rc == 1 and "NoSuchModule" in output
    assert not started.exists()


async def test_a_whole_run_starts_the_speaker_and_quits_cleanly(home):
    env, tmp, started = home
    settings_file = tmp / "config" / "couchside" / "settings.json"
    settings_file.parent.mkdir(parents=True)
    # a Music Assistant address nothing answers on: no discovery on the network
    settings_file.write_text(json.dumps({"server_url": f"http://127.0.0.1:{free_port()}"}))
    rc, output = await run_app(env, "-c", RUN_WITH, str(WINDOW))
    assert rc == 0, output
    assert started.read_text() == "started\n"              # the speaker supervisor was started
    # no Background portal on this bus: asked once, refused, and not asked again next time
    assert "Background autostart granted: False" in output
    assert json.loads(settings_file.read_text())["autostart_requested"] is True


async def test_a_window_that_cannot_load_its_parts_shows_why_and_keeps_the_speaker(home):
    """The real entry file (Main.qml) under the PyPI wheel, which has neither Kirigami nor KDE
    Bigscreen UI: the app starts, logs one line saying what is missing and how to repair it,
    shows the message instead of nothing, and still starts the speaker."""
    env, _tmp, started = home
    proc = await asyncio.create_subprocess_exec(sys.executable, "-m", "couchside.ui.app", env=env,
                                                stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.STDOUT)
    output = ""
    try:
        async with asyncio.timeout(60):
            while "Couchside cannot open its window" not in output or not started.exists():
                line = await proc.stdout.readline()
                assert line, output                    # the app ended instead of showing the message
                output += line.decode(errors="replace")
    finally:
        proc.terminate()
        await proc.wait()
    assert "flatpak update --user io.github.shreyasajj.Couchside" in output
    assert started.read_text() == "started\n"
