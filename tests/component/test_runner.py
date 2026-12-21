import sys
from pathlib import Path

import pytest

from couchside.core.settings import AppSettings
from couchside.sendspin.runner import acquire_lock, build_daemon_argv, prepare_log, supervise


def test_argv():
    argv = build_daemon_argv(AppSettings(), Path("/cfg/sendspin"))
    # sendspin has no __main__ module, so call its console-script entry point.
    assert argv == [sys.executable, "-c", "import sys; from sendspin.cli import main; sys.exit(main())",
                    "daemon", "--settings-dir", "/cfg/sendspin", "--port", "8937",
                    "--name", "Living Room TV"]


def test_argv_uses_sendspin_port():
    argv = build_daemon_argv(AppSettings(sendspin_port=9000), Path("/x"))
    assert argv[argv.index("--port") + 1] == "9000"


def test_argv_dials_a_server_instead_of_listening():
    argv = build_daemon_argv(AppSettings(sendspin_port=9000, player_name="Den TV"), Path("/cfg/sendspin"),
                             url="ws://192.0.2.10:8927/sendspin")
    assert argv == [sys.executable, "-c", "import sys; from sendspin.cli import main; sys.exit(main())",
                    "daemon", "--settings-dir", "/cfg/sendspin", "--url", "ws://192.0.2.10:8927/sendspin",
                    "--name", "Den TV"]
    listening = build_daemon_argv(AppSettings(), Path("/x"))
    assert build_daemon_argv(AppSettings(), Path("/x"), url=None) == listening


def test_a_dialling_argv_keeps_the_audio_options():
    s = AppSettings(sendspin_audio_device="sink:alsa_output.hdmi", sendspin_delay_ms=120)
    argv = build_daemon_argv(s, Path("/x"), url="ws://192.0.2.10:8927/sendspin")
    assert "--url" in argv and "--port" not in argv
    assert argv[-4:] == ["--audio-device", "pulse", "--output-delay-ms", "120"]


def test_argv_uses_player_name():
    argv = build_daemon_argv(AppSettings(player_name="Den TV"), Path("/x"))
    assert argv[-2:] == ["--name", "Den TV"]


def test_single_instance(tmp_path):
    first = acquire_lock(tmp_path / "sendspin.lock")
    assert first is not None
    assert acquire_lock(tmp_path / "sendspin.lock") is None
    first.close()
    again = acquire_lock(tmp_path / "sendspin.lock")
    assert again is not None
    again.close()


def test_log_truncated_when_large(tmp_path):
    p = tmp_path / "sendspin.log"
    p.write_text("x" * 2_000_000)
    prepare_log(p, max_bytes=1_000_000)
    assert p.stat().st_size == 0


def test_log_kept_when_small(tmp_path):
    p = tmp_path / "sendspin.log"
    p.write_text("hello\n")
    prepare_log(p, max_bytes=1_000_000)
    assert p.read_text() == "hello\n"


def test_supervise_restarts_after_failure(tmp_path):
    counter = tmp_path / "count"
    script = (
        "import pathlib,sys;p=pathlib.Path(sys.argv[1]);"
        "n=int(p.read_text()) if p.exists() else 0;p.write_text(str(n+1));"
        "print('run',n+1);sys.exit(1 if n==0 else 0)"
    )
    log = tmp_path / "out.log"
    rc = supervise([sys.executable, "-c", script, str(counter)], log, restart_delay=0)
    assert rc == 0
    assert counter.read_text() == "2"
    assert "run 1" in log.read_text() and "run 2" in log.read_text()


FAIL_N_TIMES = (
    "import pathlib,sys;p=pathlib.Path(sys.argv[1]);"
    "n=int(p.read_text()) if p.exists() else 0;p.write_text(str(n+1));"
    "print('x'*100);sys.exit(1 if n < int(sys.argv[2]) else 0)"
)


def test_sigterm_during_restart_delay_starts_no_new_daemon(tmp_path):
    import os
    import signal
    import threading
    counter = tmp_path / "count"
    timer = threading.Timer(0.3, lambda: os.kill(os.getpid(), signal.SIGTERM))
    timer.start()
    try:
        rc = supervise([sys.executable, "-c", FAIL_N_TIMES, str(counter), "99"],
                       tmp_path / "out.log", restart_delay=1.0)
    finally:
        timer.cancel()
    assert rc == 0
    assert counter.read_text() == "1"  # stopped while waiting; never started again


def _delays(log):
    import re
    return [float(x) for x in re.findall(r"restarting in ([0-9.]+)s", log.read_text())]


def test_restart_delay_backs_off(tmp_path):
    slept = []
    rc = supervise([sys.executable, "-c", FAIL_N_TIMES, str(tmp_path / "c"), "3"],
                   tmp_path / "out.log", restart_delay=3.0, sleep=slept.append)
    assert rc == 0
    assert _delays(tmp_path / "out.log") == [3.0, 6.0, 12.0]
    assert sum(slept) == 21.0


def test_restart_delay_capped(tmp_path):
    supervise([sys.executable, "-c", FAIL_N_TIMES, str(tmp_path / "c"), "6"],
              tmp_path / "out.log", restart_delay=10.0, max_delay=60.0, sleep=lambda d: None)
    assert _delays(tmp_path / "out.log") == [10.0, 20.0, 40.0, 60.0, 60.0, 60.0]


def test_log_trimmed_between_restarts(tmp_path):
    log = tmp_path / "out.log"
    supervise([sys.executable, "-c", FAIL_N_TIMES, str(tmp_path / "c"), "2"],
              log, restart_delay=0, max_log_bytes=150, sleep=lambda d: None)
    assert log.stat().st_size < 300  # three runs of 100+ bytes each, trimmed on the way


# --- Phase 7: Sendspin settings and a live supervisor ----------------------------------

from couchside.sendspin.runner import parse_audio_devices, request_exit  # noqa: E402

SLEEPER = ("import pathlib,sys,time;p=pathlib.Path(sys.argv[1]);"
           "p.write_text(p.read_text()+sys.argv[2]+',' if p.exists() else sys.argv[2]+',');time.sleep(30)")


def test_argv_audio_device_and_delay():
    argv = build_daemon_argv(AppSettings(sendspin_audio_device="HD-Audio Generic: HISENSE (hw:0,3)",
                                         sendspin_delay_ms=150), Path("/x"))
    assert argv[argv.index("--audio-device") + 1] == "HD-Audio Generic: HISENSE (hw:0,3)"
    assert argv[argv.index("--output-delay-ms") + 1] == "150"


def test_argv_defaults_leave_sendspin_to_choose():
    argv = build_daemon_argv(AppSettings(), Path("/x"))
    assert "--audio-device" not in argv and "--output-delay-ms" not in argv


def test_supervise_restarts_when_the_command_changes_and_exits_on_request(tmp_path):
    import threading
    import time

    seen = tmp_path / "seen"
    control = tmp_path / "control"
    which = {"v": "a"}

    def argv():
        return [sys.executable, "-c", SLEEPER, str(seen), which["v"]]

    def drive():
        deadline = time.monotonic() + 10
        while not (seen.exists() and "a," in seen.read_text()) and time.monotonic() < deadline:
            time.sleep(0.05)
        which["v"] = "b"  # e.g. the player name changed in Settings
        while not (seen.exists() and "b," in seen.read_text()) and time.monotonic() < deadline:
            time.sleep(0.05)
        request_exit(control)
    t = threading.Thread(target=drive)
    t.start()
    started = time.monotonic()
    rc = supervise(argv, tmp_path / "out.log", restart_delay=0, poll=0.1, control_file=control)
    t.join()
    assert rc == 0
    assert seen.read_text() == "a,b,"           # one daemon each, no failure restarts
    assert time.monotonic() - started < 10      # didn't wait for the 30 s sleeps
    assert not control.exists()                 # the request is consumed


def test_supervise_keeps_running_when_settings_cant_be_read(tmp_path):
    import threading

    seen = tmp_path / "seen"
    control = tmp_path / "control"
    calls = {"n": 0}

    def argv():
        calls["n"] += 1
        if calls["n"] > 1:
            raise ValueError("corrupt settings")
        return [sys.executable, "-c", SLEEPER, str(seen), "a"]
    threading.Timer(0.8, request_exit, [control]).start()
    assert supervise(argv, tmp_path / "out.log", restart_delay=0, poll=0.1, control_file=control) == 0
    assert seen.read_text() == "a,"


def test_parse_audio_devices():
    text = """Available audio output devices:

  [0] HD-Audio Generic: HISENSE (hw:0,3)
       Channels: 8, Sample rate: 44100.0 Hz
  [4] HD-Audio Generic: ALC897 Analog (hw:2,0)
       Channels: 2, Sample rate: 44100.0 Hz
  [8] pulse
       Channels: 32, Sample rate: 44100.0 Hz
  [9] default (default)
       Channels: 32, Sample rate: 44100.0 Hz

To select an audio device:
  sendspin --audio-device 0
"""
    assert parse_audio_devices(text) == ["HD-Audio Generic: HISENSE (hw:0,3)",
                                         "HD-Audio Generic: ALC897 Analog (hw:2,0)", "pulse"]
    assert parse_audio_devices("") == []


def test_exit_request_honoured_while_the_daemon_keeps_crashing(tmp_path):
    """e.g. a saved audio device that was unplugged: the daemon dies at once, and an
    update must still be able to stop this supervisor."""
    import threading
    import time
    control = tmp_path / "control"
    threading.Timer(0.5, request_exit, [control]).start()
    started = time.monotonic()
    rc = supervise([sys.executable, "-c", "import sys; sys.exit(1)"], tmp_path / "out.log",
                   restart_delay=5.0, poll=0.1, control_file=control)
    assert rc == 0 and time.monotonic() - started < 3
    assert not control.exists()


def test_settings_change_during_backoff_restarts_at_once(tmp_path):
    import threading
    import time
    seen = tmp_path / "seen"
    control = tmp_path / "control"
    which = {"v": "crash"}

    def argv():
        if which["v"] == "crash":
            return [sys.executable, "-c", "import sys; sys.exit(1)"]
        return [sys.executable, "-c", SLEEPER, str(seen), "ok"]
    threading.Timer(0.5, lambda: which.update(v="ok")).start()
    threading.Timer(1.5, request_exit, [control]).start()
    started = time.monotonic()
    supervise(argv, tmp_path / "out.log", restart_delay=30.0, poll=0.1, control_file=control)
    assert seen.read_text() == "ok," and time.monotonic() - started < 5


def test_argv_plays_to_a_chosen_pipewire_output():
    argv = build_daemon_argv(AppSettings(sendspin_audio_device="sink:alsa_output.hdmi"), Path("/x"))
    assert argv[:3] == ["env", "PULSE_SINK=alsa_output.hdmi", sys.executable]
    assert argv[-2:] == ["--audio-device", "pulse"]


def test_argv_direct_device_is_passed_by_name():
    argv = build_daemon_argv(AppSettings(sendspin_audio_device="HDMI 1 (hw:0,7)"), Path("/x"))
    assert argv[0] == sys.executable and argv[-2:] == ["--audio-device", "HDMI 1 (hw:0,7)"]


def test_supervise_reports_running_and_restarting(tmp_path):
    seen = []
    supervise([sys.executable, "-c", FAIL_N_TIMES, str(tmp_path / "c"), "2"], tmp_path / "out.log",
              restart_delay=0, on_state=lambda state, rc: seen.append((state, rc)))
    assert seen == [("running", None), ("restarting", 1), ("running", None), ("restarting", 1),
                    ("running", None)]


def test_status_file_round_trip(tmp_path):
    from couchside.sendspin.runner import read_status, write_status
    path = tmp_path / "sendspin.status"
    assert read_status(path) is None                      # never written
    write_status(path, "restarting", 1, build="abc", pid=42, now=1000.0)
    assert read_status(path) == {"state": "restarting", "exit_code": 1, "build": "abc",
                                 "pid": 42, "updated": 1000.0, "reason": None,
                                 "mode": None, "server": None, "connected": None}
    write_status(path, "running", build="abc", pid=42, now=1000.5, mode="dial",
                 server="ws://192.0.2.10:8927/sendspin", connected=True)
    assert read_status(path)["mode"] == "dial" and read_status(path)["connected"] is True
    write_status(path, "held", build="abc", pid=42, now=1001.0, reason="stremio")
    assert read_status(path)["state"] == "held" and read_status(path)["reason"] == "stremio"
    path.write_text("not json")
    assert read_status(path) is None


def test_build_id_is_stable_and_short():
    from couchside.sendspin.runner import build_id
    assert build_id() == build_id() and len(build_id()) == 12


def test_supervisor_running_follows_the_lock(tmp_path):
    from couchside.sendspin.runner import acquire_lock, supervisor_running
    lock = tmp_path / "sendspin.lock"
    assert supervisor_running(lock) is False
    held = acquire_lock(lock)
    try:
        assert supervisor_running(lock) is True
    finally:
        held.close()
    assert supervisor_running(lock) is False


# --- signals, stubborn daemons and the entry point ---------------------------------------

def test_state_files_live_in_the_state_directory(tmp_path, monkeypatch):
    from couchside.sendspin import runner
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    state = tmp_path / "couchside"
    assert runner.control_path() == state / "sendspin.control"
    assert runner.lock_path() == state / "sendspin.lock"
    assert runner.status_path() == state / "sendspin.status"
    assert runner.hold_path() == state / "sendspin.hold"
    assert runner.log_path() == state / "sendspin.log"
    runner.request_exit()                               # the default: the control file
    assert (state / "sendspin.control").read_text() == "exit"


def test_a_status_that_cannot_be_written_is_only_a_warning(tmp_path, caplog):
    from couchside.sendspin.runner import read_status, write_status
    blocker = tmp_path / "file"
    blocker.write_text("not a directory")
    write_status(blocker / "sendspin.status", "running")
    assert "can't write the Sendspin status" in caplog.text
    assert read_status(blocker / "sendspin.status") is None


def test_the_daemon_asks_to_die_with_its_supervisor(monkeypatch):
    import ctypes
    import signal

    from couchside.sendspin import runner
    asked = []

    class Libc:
        def prctl(self, option, value):
            asked.append((option, value))
    monkeypatch.setattr(ctypes, "CDLL", lambda name, use_errno=False: Libc())
    runner._die_with_parent()
    assert asked == [(1, signal.SIGTERM)]               # PR_SET_PDEATHSIG

    def no_libc(name, use_errno=False):
        raise OSError("no libc here")
    monkeypatch.setattr(ctypes, "CDLL", no_libc)
    assert runner._die_with_parent() is None            # best effort: never stops the daemon starting


def test_sigterm_is_passed_on_to_the_running_daemon(tmp_path):
    import os
    import signal
    import threading
    import time
    seen = tmp_path / "seen"

    def term_once_running():
        deadline = time.monotonic() + 10
        while not seen.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        os.kill(os.getpid(), signal.SIGTERM)
    t = threading.Thread(target=term_once_running)
    t.start()
    started = time.monotonic()
    states = []
    rc = supervise([sys.executable, "-c", SLEEPER, str(seen), "a"], tmp_path / "out.log",
                   restart_delay=0, on_state=lambda state, code: states.append((state, code)))
    t.join()
    assert rc == 0 and time.monotonic() - started < 10   # the daemon's 30 s sleep was cut short
    assert seen.read_text() == "a," and states == [("running", None)]


def test_a_signal_while_the_daemon_starts_stops_it_at_once(tmp_path):
    import os
    import signal
    import time
    seen = tmp_path / "seen"

    def on_state(state, code):
        os.kill(os.getpid(), signal.SIGTERM)             # lands before the daemon is waited for
    started = time.monotonic()
    rc = supervise([sys.executable, "-c", SLEEPER, str(seen), "a"], tmp_path / "out.log",
                   restart_delay=0, on_state=on_state)
    assert rc == 0 and time.monotonic() - started < 10


STUBBORN = ("import pathlib,signal,sys,time;signal.signal(signal.SIGTERM, signal.SIG_IGN);"
            "pathlib.Path(sys.argv[1]).write_text(sys.argv[2]);time.sleep(30)")


def test_a_daemon_that_ignores_sigterm_is_killed(tmp_path):
    import threading
    import time
    seen, control = tmp_path / "seen", tmp_path / "control"

    def ask_once_running():
        deadline = time.monotonic() + 10
        while not seen.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        request_exit(control)
    t = threading.Thread(target=ask_once_running)
    t.start()
    started = time.monotonic()
    rc = supervise([sys.executable, "-c", STUBBORN, str(seen), "up"], tmp_path / "out.log",
                   restart_delay=0, poll=0.1, control_file=control, stop_timeout=0.3)
    t.join()
    assert rc == 0 and seen.read_text() == "up"
    assert time.monotonic() - started < 10


def test_a_run_that_lasted_resets_the_restart_delay(tmp_path):
    delays = []
    supervise([sys.executable, "-c", FAIL_N_TIMES, str(tmp_path / "c"), "3"], tmp_path / "out.log",
              restart_delay=1.0, sleep=delays.append, healthy_after=0.0)
    assert delays == [1.0, 1.0, 1.0]                     # no doubling: each run counted as healthy


def test_unreadable_settings_during_the_restart_delay_keep_the_command(tmp_path):
    calls = {"n": 0}
    command = [sys.executable, "-c", FAIL_N_TIMES, str(tmp_path / "c"), "1"]

    def argv():
        calls["n"] += 1
        if calls["n"] == 2:                              # asked again while waiting to restart
            raise ValueError("corrupt settings")
        return command
    assert supervise(argv, tmp_path / "out.log", restart_delay=0.01, sleep=lambda s: None) == 0
    assert (tmp_path / "c").read_text() == "2" and calls["n"] >= 2


def test_main_runs_the_daemon_and_reports_its_state(tmp_path, monkeypatch):
    from couchside.sendspin import runner
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    marker = tmp_path / "argv"
    # a stand-in for Sendspin's entry point: records its arguments, then ends cleanly
    entry = f"import sys, pathlib; pathlib.Path({str(marker)!r}).write_text(' '.join(sys.argv[1:]))"
    monkeypatch.setattr(runner, "DAEMON_ENTRY", entry)
    states = []
    real_write = runner.write_status

    def spy(path, state, *a, **k):
        states.append(state)
        real_write(path, state, *a, **k)
    monkeypatch.setattr(runner, "write_status", spy)
    assert runner.main() == 0
    args = marker.read_text().split()
    assert args[:3] == ["daemon", "--settings-dir", str(tmp_path / "config/sendspin")]
    assert "--name" in args and (tmp_path / "config/sendspin").is_dir()
    assert states == ["running", "stopped"]
    status = runner.read_status()
    assert status["state"] == "stopped" and status["build"] == runner.build_id() and status["pid"]
    assert not runner.supervisor_running()               # the lock is released


def test_main_leaves_a_running_supervisor_alone(tmp_path, monkeypatch):
    from couchside.sendspin import runner
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    held = acquire_lock(runner.lock_path())
    try:
        monkeypatch.setattr(runner, "supervise", lambda *a, **k: pytest.fail("started a second daemon"))
        assert runner.main() == 0
        assert runner.read_status() is None              # and didn't touch the other one's status
    finally:
        held.close()


def test_the_module_runs_as_the_couchside_sendspin_command(tmp_path):
    import os
    import subprocess

    from couchside.sendspin import runner
    env = {**os.environ, "XDG_STATE_HOME": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path / "config")}
    lock = tmp_path / "couchside" / "sendspin.lock"
    held = acquire_lock(lock)                               # a supervisor is already running
    try:
        done = subprocess.run([sys.executable, "-m", "couchside.sendspin.runner"], check=False, env=env,
                              capture_output=True, text=True, timeout=60)
    finally:
        held.close()
    assert done.returncode == 0, done.stderr
    assert runner.read_status(tmp_path / "couchside" / "sendspin.status") is None   # left alone
