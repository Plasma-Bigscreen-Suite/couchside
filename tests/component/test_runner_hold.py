"""The supervisor's hold (a video app is in front: the speaker stays off) and its watchdog
(no server for a while: restart the daemon), on a fake clock with fake daemons."""

import json
import os
import re
import signal
import subprocess

import pytest

from couchside.sendspin import runner
from couchside.sendspin.runner import read_hold, read_status, request_exit, supervise

POLL = 2.0


class FakeDaemon:
    """A daemon that lives `life` seconds of fake time (None: until it is stopped)."""

    def __init__(self, world, argv):
        self.world, self.argv, self.rc = world, argv, None
        self.started_at = world.now
        self.life = world.life

    def poll(self):
        return self.rc

    def wait(self, timeout=None):
        if self.rc is None and timeout is not None:
            self.world.advance(timeout)
            if self.life is not None and self.world.now - self.started_at >= self.life:
                self.rc = 1
        if self.rc is None:
            raise subprocess.TimeoutExpired(self.argv, timeout)
        return self.rc

    def terminate(self):
        self.rc = -signal.SIGTERM

    def send_signal(self, signum):
        self.rc = -signum


class World:
    def __init__(self, tmp_path, monkeypatch):
        self.now = 0.0
        self.life = None
        self.daemons: list[FakeDaemon] = []
        self.holds: list[tuple[float, float, str]] = []    # (from, until, reason)
        self.links = lambda now: None                     # what connected() says at `now`
        self.dial_links = lambda now: None                # ...and connected(url), while dialling
        self.argv = ["sendspin", "daemon", "--name", "Living Room TV"]
        self.events: list[tuple[float, object]] = []
        self.states: list[tuple[str, int | None]] = []
        self.log = tmp_path / "sendspin.log"
        self.control = tmp_path / "sendspin.control"
        monkeypatch.setattr(runner.subprocess, "Popen", self.popen)

    def popen(self, argv, **_kw):
        daemon = FakeDaemon(self, argv)
        self.daemons.append(daemon)
        return daemon

    def at(self, when, action):
        self.events.append((when, action))

    def exit_at(self, when):
        self.at(when, lambda: request_exit(self.control))

    def advance(self, dt):
        self.now += dt
        assert self.now < 10_000, "the supervisor never finished"
        for event in [e for e in self.events if self.now >= e[0]]:
            self.events.remove(event)
            event[1]()

    def hold(self):
        return next((r for start, end, r in self.holds if start <= self.now < end), None)

    def connected(self, url=None):
        return (self.dial_links if url else self.links)(self.now)

    def command(self, url=None):
        return [*self.argv, "--url", url] if url else list(self.argv)

    def run(self, **kw):
        options = {"sleep": self.advance, "clock": lambda: self.now, "hold": self.hold,
                   "connected": self.connected, "poll": POLL,
                   "control_file": self.control, "on_state": lambda s, rc: self.states.append((s, rc)),
                   **kw}
        return supervise(self.command, self.log, **options)

    def lines(self, pattern):
        return re.findall(pattern, self.log.read_text()) if self.log.exists() else []

    def starts(self):
        return [d.started_at for d in self.daemons]


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


# --- hold ----------------------------------------------------------------------------------

def test_held_at_start_starts_the_daemon_only_when_the_hold_ends(world):
    world.holds = [(0, 10, "stremio")]
    world.exit_at(30)
    assert world.run() == 0
    assert world.starts() == [10.0]
    assert world.states == [("held", None), ("running", None)]
    assert world.lines(r"speaker held \(stremio\), daemon not started") \
        and world.lines("hold ended, starting the daemon")


def test_held_while_running_stops_the_daemon_until_released(world):
    world.holds = [(10, 20, "vacuumtube")]
    world.exit_at(40)
    assert world.run() == 0
    first, second = world.daemons
    assert first.rc == -signal.SIGTERM and first.started_at == 0
    assert second.started_at == 20.0
    assert world.states == [("running", None), ("held", None), ("running", None)]
    assert world.lines(r"couchside-sendspin: speaker held \(vacuumtube\), daemon stopped")


def test_a_hold_file_runs_out_by_itself(world, tmp_path):
    wall = 1_800_000_000.0
    path = tmp_path / "sendspin.hold"
    path.write_text(json.dumps({"until": wall + 31, "reason": "filmmer"}))   # the bridge died
    world.exit_at(60)
    assert world.run(hold=lambda: read_hold(path, now=wall + world.now)) == 0
    assert world.starts() == [32.0]                       # held from the start, on at 32 s
    assert path.exists()                                  # never touched by the supervisor


def test_an_exit_request_is_honoured_while_held(world):
    world.holds = [(0, 1000, "stremio")]
    world.exit_at(6)
    assert world.run() == 0
    assert world.daemons == [] and world.now == 6.0 and not world.control.exists()


def test_sigterm_is_honoured_while_held(world):
    world.holds = [(0, 1000, "stremio")]
    world.at(6, lambda: os.kill(os.getpid(), signal.SIGTERM))
    assert world.run() == 0
    assert world.daemons == [] and world.now == 6.0


def test_sigterm_while_held_after_the_daemon_was_stopped(world):
    world.holds = [(4, 1000, "stremio")]
    world.at(8, lambda: os.kill(os.getpid(), signal.SIGTERM))
    assert world.run() == 0
    assert len(world.daemons) == 1 and world.now == 8.0


def test_a_settings_change_while_held_is_used_when_it_starts(world):
    world.holds = [(0, 10, "stremio")]
    world.at(5, lambda: setattr(world, "argv", ["sendspin", "daemon", "--name", "Den TV"]))
    world.exit_at(20)
    world.run()
    assert [d.argv[-1] for d in world.daemons] == ["Den TV"]
    assert not world.lines("settings changed")


def test_settings_unreadable_while_held_keep_the_command(world):
    world.holds = [(0, 10, "stremio")]
    world.exit_at(20)
    calls = {"n": 0}

    def argv():
        calls["n"] += 1
        if calls["n"] == 2:
            raise ValueError("corrupt settings")
        return ["sendspin", "daemon"]
    supervise(argv, world.log, sleep=world.advance, hold=world.hold, poll=POLL, control_file=world.control)
    assert [d.argv for d in world.daemons] == [["sendspin", "daemon"]]


def test_a_settings_change_into_a_hold_does_not_start_the_daemon(world):
    world.holds = [(4, 20, "stremio")]
    world.at(4, lambda: setattr(world, "argv", ["sendspin", "daemon", "--name", "Den TV"]))
    world.exit_at(30)
    world.run()
    assert world.starts() == [0.0, 20.0] and world.daemons[1].argv[-1] == "Den TV"
    assert world.states == [("running", None), ("held", None), ("running", None)]
    assert world.lines(r"speaker held \(stremio\), daemon not started")


def test_held_during_the_restart_delay_and_the_delay_is_reset_after(world):
    world.life = 4                                        # every daemon fails after 4 s
    world.holds = [(12, 20, "stremio")]
    world.exit_at(26)
    world.run(restart_delay=3.0)
    assert [float(x) for x in world.lines(r"restarting in ([0-9.]+)s")] == [3.0, 6.0, 3.0]
    assert world.starts() == [0.0, 7.0, 21.0]
    assert world.states == [("running", None), ("restarting", 1), ("running", None), ("restarting", 1),
                            ("held", None), ("running", None), ("restarting", 1)]


def test_no_hold_function_is_never_held(world):
    world.exit_at(10)
    assert world.run(hold=None) == 0 and world.starts() == [0.0]


# --- watchdog ------------------------------------------------------------------------------

def waits(world):
    return [float(x) for x in world.lines(r"couchside-sendspin: no server for ([0-9.]+)s, restarting")]


def test_the_watchdog_waits_for_a_first_connection(world):
    world.links = lambda now: False                       # never seen a server: not armed
    world.exit_at(1000)
    world.run()
    assert world.starts() == [0.0] and waits(world) == []


def test_the_watchdog_restarts_a_daemon_no_server_came_back_to(world):
    world.links = lambda now: now < 10
    world.exit_at(100)
    world.run()
    assert waits(world) == [60.0]
    assert world.starts() == [0.0, 70.0]                  # quiet from the poll at 10 s
    assert world.states == [("running", None), ("running", None)]


def test_the_watchdog_backs_off_and_stays_armed_across_restarts(world):
    world.links = lambda now: now < 10
    world.exit_at(1100)
    world.run(reconnect_after=60.0, reconnect_max=300.0)
    assert waits(world) == [60.0, 120.0, 240.0, 300.0, 300.0]


def test_the_watchdog_wait_goes_back_once_a_server_connects(world):
    world.links = lambda now: now < 10 or 100 <= now < 110
    world.exit_at(300)
    world.run()
    assert waits(world) == [60.0, 60.0, 120.0]           # back to 60 s, then doubling again


def test_cant_tell_never_counts_as_no_server(world):
    world.links = lambda now: True if now < 10 else None
    world.exit_at(1000)
    world.run()
    assert waits(world) == []


def test_cant_tell_breaks_a_quiet_spell(world):
    # no server, but every 40 s the tables can't be read: never 60 s of "no server" in a row
    world.links = lambda now: now < 10 or (None if int(now) % 40 == 0 else False)
    world.exit_at(1000)
    world.run()
    assert waits(world) == []


def test_cant_tell_never_arms_the_watchdog(world):
    world.links = lambda now: None if now < 10 else False
    world.exit_at(1000)
    world.run()
    assert waits(world) == []


def test_the_watchdog_never_acts_while_held_and_held_time_does_not_count(world):
    world.links = lambda now: now < 10
    world.holds = [(20, 200, "stremio")]
    world.exit_at(300)
    world.run()
    assert world.starts() == [0.0, 200.0, 228.0, 280.0]   # quiet from 202 s, not from 12 s
    assert waits(world) == [25.0, 50.0]


def test_after_a_hold_the_watchdog_gives_the_server_less_time_to_come_back(world):
    # the daemon said goodbye for the hold, so the server only returns if it notices the
    # new announcement: when it hasn't soon, announce again instead of waiting a minute
    world.links = lambda now: now < 10
    world.holds = [(20, 200, "stremio")]
    world.exit_at(900)
    world.run()
    assert waits(world) == [25.0, 50.0, 100.0, 200.0, 300.0]


def test_a_server_back_after_a_hold_puts_the_usual_wait_back(world):
    world.links = lambda now: now < 10 or 210 <= now < 220
    world.holds = [(20, 200, "stremio")]
    world.exit_at(300)
    world.run()
    assert world.starts() == [0.0, 200.0, 280.0] and waits(world) == [60.0]


def test_a_hold_in_the_middle_of_backing_off_starts_from_the_short_wait(world):
    world.links = lambda now: now < 10
    world.holds = [(100, 150, "vacuumtube")]              # after the 60 s wait, into the 120 s one
    world.exit_at(200)
    world.run()
    assert waits(world) == [60.0, 25.0]


def test_the_wait_after_a_hold_is_never_longer_than_the_usual_one(world):
    world.links = lambda now: now < 10
    world.holds = [(20, 200, "stremio")]
    world.exit_at(230)
    world.run(reconnect_after=10.0)
    assert waits(world)[0] == 10.0


def test_no_connected_function_means_no_watchdog(world):
    world.exit_at(1000)
    world.run(connected=None)
    assert world.starts() == [0.0]


# --- the entry point wires it up -------------------------------------------------------------

def test_main_reads_the_hold_file_and_reports_the_reason(tmp_path, monkeypatch):
    import time
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    seen = {}

    def fake_supervise(argv, log_file, **k):
        assert k["hold"]() is None
        runner.hold_path().write_text(json.dumps({"until": time.time() + 60, "reason": "stremio"}))
        assert k["hold"]() == "stremio"
        k["on_state"]("held", None)
        seen["held"] = read_status()
        k["on_state"]("running", None)
        seen["running"] = read_status()
        seen["connected"] = k["connected"]()
        return 0
    monkeypatch.setattr(runner, "supervise", fake_supervise)
    assert runner.main() == 0
    assert seen["held"]["state"] == "held" and seen["held"]["reason"] == "stremio"
    assert seen["running"]["state"] == "running" and seen["running"]["reason"] is None
    assert seen["connected"] in (True, False, None)
    assert read_status()["state"] == "stopped" and read_status()["reason"] is None


def test_a_restarted_supervisor_finds_the_hold_and_keeps_the_speaker_off(tmp_path, monkeypatch):
    """Logs → Restart this TV's speaker ends the supervisor and starts a new one: it must
    see the bridge's hold at once and not start the daemon."""
    import functools
    import time
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    runner.hold_path().parent.mkdir(parents=True)
    runner.hold_path().write_text(json.dumps({"until": time.time() + 60, "reason": "stremio"}))
    monkeypatch.setattr(runner.subprocess, "Popen", lambda *a, **k: pytest.fail("started the daemon"))
    seen = []

    def sleep(_seconds):                      # one poll while held, then the app asks it to exit
        seen.append(read_status())
        request_exit()
    monkeypatch.setattr(runner, "supervise", functools.partial(runner.supervise, sleep=sleep))
    assert runner.main() == 0
    assert seen[0]["state"] == "held" and seen[0]["reason"] == "stremio"
    assert "speaker held (stremio), daemon not started" in runner.log_path().read_text()
    assert runner.hold_path().exists()
