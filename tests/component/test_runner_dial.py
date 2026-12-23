"""The supervisor dialling Music Assistant: the daemon connects to the server itself, falls
back to listening when no server answers, and dials again later. On a fake clock with fake
daemons (see test_runner_hold.World)."""

import json
import signal

import pytest

from couchside.sendspin import runner
from couchside.sendspin.runner import StatusFile, read_status
from tests.component.test_runner_hold import World

URL = "ws://192.0.2.10:8927/sendspin"
OTHER = "ws://192.0.2.20:8927/sendspin"


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    w.dial_to = URL
    w.links_seen = []
    return w


def run(world, **kw):
    options = {"dial": lambda: world.dial_to, "on_link": lambda *link: world.links_seen.append(link), **kw}
    return world.run(**options)


def modes(world):
    return [(d.started_at, d.argv[d.argv.index("--url") + 1] if "--url" in d.argv else "listen")
            for d in world.daemons]


def fallbacks(world):
    return [float(x) for x in world.lines(r"listening instead \(dialling again in ([0-9.]+)s\)")]


def test_with_an_address_the_daemon_dials_it(world):
    world.dial_links = lambda now: now >= 2
    world.exit_at(100)
    assert run(world) == 0
    assert modes(world) == [(0.0, URL)]
    assert world.links_seen == [("dial", URL, None), ("dial", URL, True)]   # told once per change
    assert world.lines(rf"couchside-sendspin: dialling {URL}\n") and fallbacks(world) == []


def test_without_an_address_the_daemon_listens(world):
    world.dial_to = None
    world.links = lambda now: now >= 4
    world.exit_at(100)
    run(world)
    assert modes(world) == [(0.0, "listen")]
    assert world.links_seen == [("listen", None, None), ("listen", None, False), ("listen", None, True)]
    assert world.lines("couchside-sendspin: listening for a server to connect")


def test_no_server_falls_back_to_listening_and_dials_again_later(world):
    world.dial_links = lambda now: False
    world.exit_at(1000)
    run(world)
    assert modes(world) == [(0.0, URL), (20.0, "listen"), (320.0, URL), (340.0, "listen"),
                            (940.0, URL), (960.0, "listen")]
    assert fallbacks(world) == [300.0, 600.0, 1200.0]
    assert world.lines(rf"couchside-sendspin: no server at {URL} for 20s, listening instead")
    assert len(world.lines("couchside-sendspin: time to dial again, restarting the daemon")) == 2
    assert all(d.rc == -signal.SIGTERM for d in world.daemons[:-1])
    assert world.states == [("running", None)] * 6


def test_the_wait_before_dialling_again_stops_at_an_hour(world):
    world.dial_links = lambda now: False
    world.exit_at(9000)
    run(world, dial_retry=300.0, dial_retry_max=3600.0)
    assert fallbacks(world)[:6] == [300.0, 600.0, 1200.0, 2400.0, 3600.0, 3600.0]


def test_a_dial_that_connects_puts_the_short_wait_back(world):
    world.dial_links = lambda now: 320 <= now < 400
    world.exit_at(1000)
    run(world)
    assert modes(world) == [(0.0, URL), (20.0, "listen"), (320.0, URL), (420.0, "listen"),
                            (720.0, URL), (740.0, "listen")]
    assert fallbacks(world) == [300.0, 300.0, 600.0]          # lost at 400: 20 s from then


def test_a_lost_server_counts_from_when_it_went(world):
    world.dial_links = lambda now: now < 50
    world.exit_at(100)
    run(world)
    assert modes(world) == [(0.0, URL), (70.0, "listen")]


def test_cant_tell_never_falls_back(world):
    world.dial_links = lambda now: None
    world.exit_at(500)
    run(world)
    assert modes(world) == [(0.0, URL)]
    assert world.links_seen == [("dial", URL, None)]


def test_no_connected_function_never_falls_back(world):
    world.exit_at(500)
    run(world, connected=None)
    assert modes(world) == [(0.0, URL)]


def test_a_server_on_the_listening_daemon_is_not_cut_off_to_dial_again(world):
    world.dial_links = lambda now: False
    world.links = lambda now: now >= 22                    # found the listening speaker
    world.holds = [(400, 410, "stremio")]
    world.exit_at(500)
    run(world)
    # not at 320 (the retry was due, but music may be playing): after the hold instead
    assert modes(world) == [(0.0, URL), (20.0, "listen"), (410.0, URL), (430.0, "listen")]


def test_a_hold_ends_with_the_daemon_dialling(world):
    world.dial_links = lambda now: True
    world.holds = [(10, 20, "stremio")]
    world.exit_at(100)
    run(world)
    assert modes(world) == [(0.0, URL), (20.0, URL)]
    assert world.states == [("running", None), ("held", None), ("running", None)]
    assert world.links_seen == [("dial", URL, None), ("dial", URL, True),
                                ("dial", URL, None), ("dial", URL, True)]


def test_a_hold_before_the_retry_is_due_keeps_listening(world):
    world.dial_links = lambda now: False
    world.holds = [(100, 110, "stremio")]
    world.exit_at(200)
    run(world)
    assert modes(world) == [(0.0, URL), (20.0, "listen"), (110.0, "listen")]


def test_held_time_does_not_count_towards_falling_back(world):
    world.dial_links = lambda now: False
    world.holds = [(10, 100, "stremio")]
    world.exit_at(200)
    run(world)
    assert modes(world) == [(0.0, URL), (100.0, URL), (120.0, "listen")]


def test_a_new_address_while_listening_dials_it_at_once(world):
    world.dial_links = lambda now: False
    world.at(100, lambda: setattr(world, "dial_to", OTHER))
    world.exit_at(110)
    run(world)
    assert modes(world) == [(0.0, URL), (20.0, "listen"), (100.0, OTHER)]
    assert world.lines("settings changed, restarting the daemon")


def test_new_settings_while_listening_dial_again(world):
    world.dial_links = lambda now: False
    world.at(100, lambda: setattr(world, "argv", ["sendspin", "daemon", "--name", "Den TV"]))
    world.exit_at(110)
    run(world)
    assert modes(world) == [(0.0, URL), (20.0, "listen"), (100.0, URL)]
    assert world.daemons[-1].argv[3] == "Den TV"


def test_the_address_going_away_switches_to_listening(world):
    world.dial_links = lambda now: True
    world.at(50, lambda: setattr(world, "dial_to", None))
    world.exit_at(100)
    run(world)
    assert modes(world) == [(0.0, URL), (50.0, "listen")]


def test_the_listen_watchdog_still_works_after_falling_back(world):
    world.dial_links = lambda now: False
    world.links = lambda now: 22 <= now < 30              # found it, then went away
    world.exit_at(200)
    run(world)
    # the listening daemon is announced again after 60 s without a server
    assert modes(world)[:3] == [(0.0, URL), (20.0, "listen"), (90.0, "listen")]
    assert world.lines(r"no server for 60s, restarting the daemon")


def test_unreadable_settings_keep_the_daemon_dialling(world):
    world.dial_links = lambda now: True
    calls = {"n": 0}

    def dial():
        calls["n"] += 1
        if calls["n"] > 1:
            raise ValueError("corrupt settings")
        return URL
    world.exit_at(50)
    run(world, dial=dial)
    assert modes(world) == [(0.0, URL)]


# --- the status file -------------------------------------------------------------------------

def test_the_status_file_says_how_the_speaker_is_connected(tmp_path, monkeypatch):
    path = tmp_path / "sendspin.status"
    writes = []
    real = runner.write_status

    def spy(*a, **k):
        writes.append(k.get("connected"))
        real(*a, **k)
    monkeypatch.setattr(runner, "write_status", spy)
    status = StatusFile(path, "abc", 42, lambda: "stremio")
    status.on_link("dial", URL, None)                    # not running yet: nothing written
    assert read_status(path) is None
    status.on_state("running", None)
    assert read_status(path) | {"updated": 0} == {
        "state": "running", "exit_code": None, "build": "abc", "pid": 42, "updated": 0,
        "reason": None, "mode": "dial", "server": URL, "connected": None}
    status.on_link("dial", URL, None)                    # nothing changed: not written again
    assert len(writes) == 1
    status.on_link("dial", URL, True)
    assert read_status(path)["connected"] is True and len(writes) == 2
    status.on_state("held", None)
    held = read_status(path)
    assert (held["state"], held["reason"], held["mode"], held["server"], held["connected"]) == \
        ("held", "stremio", None, None, None)
    status.on_link("listen", None, None)                 # the next start: written with "running"
    assert len(writes) == 3
    status.on_state("running", None)
    assert (read_status(path)["mode"], read_status(path)["server"]) == ("listen", None)
    status.on_link("listen", None, False)
    assert read_status(path)["connected"] is False
    status.on_state("restarting", 1)
    assert read_status(path)["exit_code"] == 1 and read_status(path)["mode"] is None
    status.on_state("stopped", None)
    assert read_status(path)["state"] == "stopped" and len(writes) == 7


def test_old_readers_still_find_every_key(tmp_path):
    from couchside.core.connection import ConnState
    from couchside.core.health import diagnose, speaker_held
    path = tmp_path / "sendspin.status"
    status = StatusFile(path, "abc", 42, lambda: "stremio")
    status.on_link("dial", URL, True)
    status.on_state("running", None)
    data = read_status(path)
    assert {"state", "exit_code", "build", "pid", "updated", "reason"} <= set(data)
    assert not speaker_held(data)
    assert diagnose(status=data, running=True, conn=ConnState.CONNECTED, local_player=True,
                    has_token=True) == []


# --- the entry point wires it up -------------------------------------------------------------

@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    config = tmp_path / "config" / "couchside"
    config.mkdir(parents=True)
    return config


def _capture(monkeypatch):
    seen = {}

    def fake_supervise(argv, log_file, **k):
        seen.update(k)
        seen["dial_now"] = k["dial"]()
        seen["command"] = argv(seen["dial_now"])
        seen["connected"] = k["connected"](URL), k["connected"]()
        k["on_link"]("dial", seen["dial_now"], True)
        k["on_state"]("running", None)
        seen["status"] = read_status()
        return 0
    monkeypatch.setattr(runner, "supervise", fake_supervise)
    return seen


def test_main_dials_the_typed_address(state, monkeypatch):
    (state / "settings.json").write_text(json.dumps({"server_url": "http://192.0.2.10:8095"}))
    seen = _capture(monkeypatch)
    assert runner.main() == 0
    assert seen["dial_now"] == URL
    assert seen["command"][seen["command"].index("--url") + 1] == URL and "--port" not in seen["command"]
    assert all(c in (True, False, None) for c in seen["connected"])
    status = seen["status"]
    assert (status["mode"], status["server"], status["connected"]) == ("dial", URL, True)
    final = read_status()
    assert final["state"] == "stopped" and final["mode"] is None and final["connected"] is None


def test_main_dials_the_address_the_token_belongs_to(state, monkeypatch):
    binding = {"base_url": "https://music.example", "server_id": "x"}
    (state / "token_server.json").write_text(json.dumps(binding))
    seen = _capture(monkeypatch)
    runner.main()
    assert seen["dial_now"] == "wss://music.example:8927/sendspin"


def test_main_listens_when_told_to_or_with_no_address(state, monkeypatch):
    seen = _capture(monkeypatch)
    runner.main()
    assert seen["dial_now"] is None and "--port" in seen["command"]
    (state / "settings.json").write_text(json.dumps({"server_url": "http://192.0.2.10:8095",
                                                     "sendspin_connection": "listen"}))
    seen = _capture(monkeypatch)
    runner.main()
    assert seen["dial_now"] is None and "--url" not in seen["command"]


def test_main_runs_a_dialling_daemon(state, tmp_path, monkeypatch):
    (state / "settings.json").write_text(json.dumps({"server_url": "192.0.2.10"}))
    marker = tmp_path / "argv"
    entry = f"import sys, pathlib; pathlib.Path({str(marker)!r}).write_text(' '.join(sys.argv[1:]))"
    monkeypatch.setattr(runner, "DAEMON_ENTRY", entry)
    assert runner.main() == 0
    args = marker.read_text().split()
    assert args[args.index("--url") + 1] == URL and "--port" not in args
    assert f"couchside-sendspin: dialling {URL}" in runner.log_path().read_text()


def test_main_says_stopped_when_it_cant_get_as_far_as_supervising(state, monkeypatch):
    def full_disk(_path):
        raise OSError("no space left on device")
    monkeypatch.setattr(runner, "prepare_log", full_disk)
    with pytest.raises(OSError, match="no space left"):
        runner.main()
    status = read_status()
    assert (status["state"], status["mode"], status["connected"]) == ("stopped", None, None)
    lock = runner.acquire_lock(runner.lock_path())       # let go: the next start isn't refused
    assert lock is not None
    lock.close()
