"""`couchside-sendspin`: keep the bundled Sendspin daemon running, logging to a file.

Started at login by the Background portal (see autostart.py) and by the UI if
it is not already running. A file lock keeps it single-instance. The daemon's command is
rebuilt from Settings every couple of seconds: when it changes (player name, audio
output, delay) the daemon restarts. A control file asks the supervisor to exit (before
an update relaunches the new version). A hold file, written by another program on the TV
while a video app is in front, keeps the daemon stopped until it is deleted or expires.
A watchdog restarts the daemon when Music Assistant stays away from it.

When the app knows which Music Assistant it uses (a typed address, or the one its token
belongs to), the daemon dials that server's Sendspin port itself and reconnects on its
own, so the speaker is back within seconds after a hold. When no server answers it for a
while, the supervisor falls back to listening (the server finds the speaker over mDNS, as
before) and tries dialling again later.
"""

from __future__ import annotations

import fcntl
import functools
import hashlib
import ipaddress
import json
import logging
import os
import re
import signal
import struct
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import IO
from urllib.parse import urlsplit

from couchside.core.audio_devices import SINK_PREFIX
from couchside.core.paths import sendspin_settings_dir, state_dir
from couchside.core.settings import AppSettings, load_settings

log = logging.getLogger(__name__)

MAX_LOG_BYTES = 1_000_000
DAEMON_ENTRY = "import sys; from sendspin.cli import main; sys.exit(main())"


def build_daemon_argv(settings: AppSettings, sendspin_dir: Path, url: str | None = None) -> list[str]:
    """The daemon's command. With `url` it dials that Sendspin server (and nothing listens);
    without, it listens on `sendspin_port` and announces itself over mDNS."""
    # sendspin has no __main__ module; call its console-script entry point.
    # The explicit app ("daemon") must come right after the program name.
    where = ["--url", url] if url else ["--port", str(settings.sendspin_port)]
    argv = [sys.executable, "-c", DAEMON_ENTRY, "daemon",
            "--settings-dir", str(sendspin_dir), *where,
            "--name", settings.player_name]
    device = settings.sendspin_audio_device
    if device and device.startswith(SINK_PREFIX):
        # a PipeWire output: play through the pulse device, routed to that output (the
        # variable rides in the command, so changing it restarts the daemon like any option)
        argv = ["env", f"PULSE_SINK={device[len(SINK_PREFIX):]}", *argv, "--audio-device", "pulse"]
    elif device:
        argv += ["--audio-device", device]
    if settings.sendspin_delay_ms:
        argv += ["--output-delay-ms", str(int(settings.sendspin_delay_ms))]
    return argv


SENDSPIN_PATH = "/sendspin"
_HOST_NAME = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?$")


def sendspin_url(address: str | None, port: int) -> str | None:
    """Music Assistant's Sendspin server, from the Music Assistant address the app uses:
    ws://HOST:port/sendspin (wss:// when that address is https). None when there is no
    address, or no usable host or port in it."""
    if not isinstance(address, str) or not address.strip():
        return None
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        return None
    text = address.strip()
    if "://" not in text:
        text = f"http://{text}"
    try:
        parts = urlsplit(text)
        host = parts.hostname
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if not host or scheme not in ("http", "https", "ws", "wss"):
        return None
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        if not _HOST_NAME.match(host):
            return None
    else:
        host = f"[{ip}]" if ip.version == 6 else str(ip)
    ws = "wss" if scheme in ("https", "wss") else "ws"
    return f"{ws}://{host}:{port}{SENDSPIN_PATH}"


def dial_url(settings: AppSettings, bound: str | None) -> str | None:
    """Where the daemon should dial, or None to listen: the typed server address first,
    else `bound` (the address the token belongs to). Never with sendspin_connection
    "listen"; any other value counts as "auto"."""
    if settings.sendspin_connection == "listen":
        return None
    return sendspin_url(settings.server_url or bound, settings.sendspin_server_port)


AUDIO_DEVICES_ARGV = [sys.executable, "-c", DAEMON_ENTRY, "audio-devices", "list"]
_DEVICE_LINE = re.compile(r"^\s*\[\d+\]\s+(.+?)\s*$")


def parse_audio_devices(text: str) -> list[str]:
    """Device names from `sendspin audio-devices list` (the default entry is left out:
    "Default" in Settings means no --audio-device at all)."""
    names = []
    for line in text.splitlines():
        m = _DEVICE_LINE.match(line)
        if m:
            name = m.group(1)
            if name == "default" or name.endswith("(default)"):
                continue
            names.append(name)
    return names


def control_path() -> Path:
    return state_dir() / "sendspin.control"


def request_exit(path: Path | None = None) -> None:
    """Ask the running supervisor (any sandbox instance) to stop its daemon and exit."""
    path = path or control_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("exit")


def _exit_requested(path: Path | None) -> bool:
    if path is None:
        return False
    try:
        wanted = path.read_text().strip() == "exit"
    except OSError:
        return False
    if wanted:
        path.unlink(missing_ok=True)
    return wanted


def log_path() -> Path:
    return state_dir() / "sendspin.log"


def lock_path() -> Path:
    return state_dir() / "sendspin.lock"


def status_path() -> Path:
    return state_dir() / "sendspin.status"


def hold_path() -> Path:
    return state_dir() / "sendspin.hold"


MAX_HOLD_AHEAD = 120.0   # seconds: a hold further ahead than this is not believed
_HOLD_KEYS = {"until", "reason"}


def read_hold(path: Path | None = None, now: float | None = None) -> str | None:
    """The reason the speaker is held off, or None when it is not. Held means the file
    is a JSON object with exactly `until` (Unix time, a number) and `reason` (1 to 64
    printable characters), and `until` is in the future but at most MAX_HOLD_AHEAD
    seconds away. Anything else is not held: a bad or stale file never keeps it off."""
    try:
        data = json.loads((path or hold_path()).read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or set(data) != _HOLD_KEYS:
        return None
    until, reason = data["until"], data["reason"]
    if isinstance(until, bool) or not isinstance(until, (int, float)):
        return None
    if not isinstance(reason, str) or not 1 <= len(reason) <= 64 or not reason.isprintable():
        return None
    now = time.time() if now is None else now
    return reason if now < until <= now + MAX_HOLD_AHEAD else None


def established_on_port(table: str, port: int) -> bool:
    """Whether a /proc/net/tcp(6) table has an ESTABLISHED socket on local `port`."""
    for line in table.splitlines()[1:]:
        fields = line.split()
        if len(fields) < 4 or fields[3] != "01":
            continue
        try:
            local = int(fields[1].rpartition(":")[2], 16)
        except ValueError:
            continue
        if local == port:
            return True
    return False


def _ip(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """An address as written for people; an IPv4-mapped IPv6 address as its IPv4 one."""
    try:
        ip = ipaddress.ip_address(text.partition("%")[0])
    except ValueError:
        return None
    return (ip.ipv4_mapped or ip) if ip.version == 6 else ip


def kernel_address(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """An address as /proc/net/tcp(6) writes it: hex 32-bit words in the machine's byte
    order (8 digits for IPv4, 32 for IPv6). An IPv4-mapped IPv6 address comes back as its
    IPv4 one. None when it is not one."""
    if len(text) not in (8, 32):
        return None
    try:
        raw = b"".join(struct.pack("=I", int(text[i:i + 8], 16)) for i in range(0, len(text), 8))
    except ValueError:
        return None
    if len(raw) == 4:
        return ipaddress.IPv4Address(raw)
    ip = ipaddress.IPv6Address(raw)
    return ip.ipv4_mapped or ip


def established_to(table: str, port: int, host: str | None = None) -> bool:
    """Whether a /proc/net/tcp(6) table has an ESTABLISHED socket to remote `port`; when
    `host` is an IP address, to that address too (a host name matches any address)."""
    want = _ip(host) if host else None
    for line in table.splitlines()[1:]:
        fields = line.split()
        if len(fields) < 4 or fields[3] != "01":
            continue
        address, _, remote_port = fields[2].rpartition(":")
        try:
            if int(remote_port, 16) != port:
                continue
        except ValueError:
            continue
        if want is None or kernel_address(address) == want:
            return True
    return False


PROC_TCP = (Path("/proc/net/tcp"), Path("/proc/net/tcp6"))


def _in_tables(tables: tuple[Path, ...], found: Callable[[str], bool]) -> bool | None:
    seen = False
    for table in tables:
        try:
            text = table.read_text()
        except OSError:
            continue
        seen = True
        if found(text):
            return True
    return False if seen else None


def server_connected(port: int, tables: tuple[Path, ...] = PROC_TCP) -> bool | None:
    """True when something (Music Assistant) is connected to the daemon's port, False
    when nothing is, None when the tables can't be read (not Linux)."""
    return _in_tables(tables, lambda text: established_on_port(text, port))


def server_dialled(url: str, tables: tuple[Path, ...] = PROC_TCP) -> bool | None:
    """True when this machine has a connection to the Sendspin server at `url` (the
    dialling daemon is connected), False when it has none, None when that can't be told
    (the tables can't be read, or `url` names no port)."""
    try:
        parts = urlsplit(url)
        port = parts.port or {"ws": 80, "wss": 443}.get(parts.scheme)
    except ValueError:
        return None
    if not port:
        return None
    return _in_tables(tables, lambda text: established_to(text, port, parts.hostname))


@functools.lru_cache(maxsize=1)
def build_id() -> str:
    """Which build of Couchside this is: a hash of its Python files. The app compares it
    with the running supervisor's, so one left running from an older install (it lives on
    across app updates and restarts) is replaced instead of running old code."""
    root = Path(__file__).resolve().parents[1]
    h = hashlib.sha1()
    for p in sorted(root.rglob("*.py")):
        h.update(str(p.relative_to(root)).encode())
        h.update(p.read_bytes())
    return h.hexdigest()[:12]


def write_status(path: Path, state: str, exit_code: int | None = None, build: str | None = None,
                 pid: int | None = None, now: float | None = None, reason: str | None = None,
                 mode: str | None = None, server: str | None = None,
                 connected: bool | None = None) -> None:
    """What the supervisor is doing, for the app (and bigscreen-bridge): "running",
    "restarting" (the daemon exited with `exit_code` and starts again after a delay),
    "held" (kept off for `reason`) or "stopped". While running, `mode` says how the daemon
    reaches Music Assistant ("dial": it connects to `server`; "listen": it waits to be
    found) and `connected` whether a server is connected now (None: can't tell)."""
    data = {"state": state, "exit_code": exit_code, "build": build, "pid": pid,
            "updated": time.time() if now is None else now, "reason": reason,
            "mode": mode, "server": server, "connected": connected}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data))
        tmp.replace(path)
    except OSError as e:
        log.warning("can't write the Sendspin status: %s", e)


def read_status(path: Path | None = None) -> dict | None:
    try:
        data = json.loads((path or status_path()).read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def supervisor_running(path: Path | None = None) -> bool:
    """Whether a supervisor holds the lock (any sandbox instance of this app)."""
    fh = acquire_lock(path or lock_path())
    if fh is None:
        return True
    fh.close()
    return False


def acquire_lock(path: Path) -> IO | None:
    """Return an open, exclusively locked file, or None if another instance holds it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "a+")  # noqa: SIM115 - held open (and locked) for as long as we run
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    return fh


def prepare_log(path: Path, max_bytes: int = MAX_LOG_BYTES) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if path.stat().st_size > max_bytes:
            path.write_text("")
    except FileNotFoundError:
        pass


def _die_with_parent() -> None:
    """In the child: get SIGTERM if the supervisor dies, so no orphan keeps the port."""
    try:
        import ctypes

        PR_SET_PDEATHSIG = 1
        ctypes.CDLL(None, use_errno=True).prctl(PR_SET_PDEATHSIG, signal.SIGTERM)
    except Exception:
        pass  # not Linux, or no libc prctl: best effort


def supervise(argv: list[str] | Callable[..., list[str]], log_file: Path, restart_delay: float = 3.0,
              max_delay: float = 60.0, max_log_bytes: int = MAX_LOG_BYTES,
              sleep: Callable[[float], None] = time.sleep,
              healthy_after: float = 60.0, poll: float = 2.0,
              control_file: Path | None = None,
              on_state: Callable[[str, int | None], None] | None = None,
              stop_timeout: float = 10.0,
              hold: Callable[[], str | None] | None = None,
              connected: Callable[..., bool | None] | None = None,
              reconnect_after: float = 60.0, reconnect_max: float = 300.0,
              reconnect_after_hold: float = 25.0,
              clock: Callable[[], float] = time.monotonic,
              dial: Callable[[], str | None] | None = None,
              dial_timeout: float = 20.0, dial_retry: float = 300.0, dial_retry_max: float = 3600.0,
              on_link: Callable[[str, str | None, bool | None], None] | None = None) -> int:
    """Run the daemon, restarting it after a non-zero exit with a growing delay (reset
    after a run of `healthy_after` seconds). `argv` may be a function: it is called every
    `poll` seconds and the daemon restarts at once when the command changes. Returns on
    clean exit, SIGTERM/SIGINT, or an exit request in `control_file`. `on_state` hears
    ("running", None) whenever the daemon starts, ("restarting", exit code) after it
    fails and ("held", None) while it is kept off. A daemon that ignores SIGTERM is
    killed after `stop_timeout` seconds.

    `hold` gives the reason the speaker is held off, or None: while it has one the daemon
    is stopped and not started; it starts at once when the hold ends.

    `dial` gives the Sendspin server the daemon should dial, or None for it to listen;
    with it, `argv` is called with that address (None: the listening command). A dialling
    daemon reconnects by itself. When it has had no server for `dial_timeout` seconds
    (from its start, or from losing its server) it is restarted listening, so a server
    that can't be dialled still finds it. Dialling is tried again after `dial_retry`
    seconds (each fall back doubles that, up to `dial_retry_max`, until a dial connects),
    but not while a server is connected to the listening daemon: then the next start
    (after a hold, say) dials. A new address or command dials again at once.

    `connected` says whether a server is connected (None: can't tell): called with the
    address while dialling, with nothing while listening. Listening, once a server has
    been connected, `reconnect_after` seconds with none restart the daemon (so it is
    announced again); each such restart doubles the next wait, up to `reconnect_max`,
    until one connects. A daemon started after a hold gets `reconnect_after_hold` seconds
    first instead: it said goodbye when it was stopped, so the server comes back only if
    it notices the new announcement, and when it has not by then it never will.
    `on_link` hears (mode, address, connected) when a daemon starts and whenever one of
    them changes: mode "dial" (address: the server dialled) or "listen" (address None)."""
    report = on_state or (lambda _state, _rc: None)
    tell_link = on_link or (lambda _mode, _url, _linked: None)
    held = hold or (lambda: None)
    stopping = False
    child: subprocess.Popen | None = None
    make = argv if callable(argv) else (lambda *_url: argv)
    fell_back: list[str] | None = None     # the dialling command no server answered
    retry_at = 0.0                         # when to dial again after falling back
    retry_wait = dial_retry

    def on_term(signum, _frame):
        nonlocal stopping
        stopping = True
        if child is not None and child.poll() is None:
            child.send_signal(signum)

    def stop_child():
        child.terminate()
        try:
            child.wait(timeout=stop_timeout)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()

    def note(line: str) -> None:
        with open(log_file, "a") as out:
            out.write(f"couchside-sendspin: {line}\n")

    def plan(busy: bool) -> tuple[list[str], str | None]:
        """The command to run and the server it dials (None: it listens). `busy`: a server
        is connected to the listening daemon, so a retry that is due waits."""
        if dial is None:
            return make(), None
        url = dial()
        if url is None:
            return make(None), None
        dialling = make(url)
        if fell_back is None or dialling != fell_back or (clock() >= retry_at and not busy):
            return dialling, url
        return make(None), None

    def rebuild(current: tuple[list[str], str | None], busy: bool = False) -> tuple[list[str], str | None]:
        try:
            return plan(busy)
        except Exception as e:  # unreadable settings: keep what runs
            log.warning("can't rebuild the Sendspin command: %s", e)
            return current

    def wait_out_hold(reason: str, what: str) -> bool:
        """Keep the daemon off while held. False: the supervisor should exit."""
        nonlocal current
        report("held", None)
        note(f"speaker held ({reason}), daemon {what}")
        while True:
            sleep(poll)
            if stopping or _exit_requested(control_file):
                return False
            current = rebuild(current)  # a settings change waits for the start
            if held() is None:
                note("hold ended, starting the daemon")
                return True

    old_term = signal.signal(signal.SIGTERM, on_term)
    old_int = signal.signal(signal.SIGINT, on_term)
    if control_file is not None:
        control_file.unlink(missing_ok=True)  # an old request is not for this run
    delay = restart_delay
    current = plan(False)
    started_as: tuple[str, str | None] | None = None   # how the last daemon reached the server
    armed = False                  # a server has been connected at least once
    quiet_since: float | None = None
    reconnect_wait = reconnect_after
    pending: tuple[str, str] | None = None   # held: (reason, what happened to the daemon)
    try:
        while not stopping:
            if pending is None:
                reason = held()
                pending = (reason, "not started") if reason is not None else None
            if pending is not None:
                if not wait_out_hold(*pending):
                    return 0
                pending = None
                delay = restart_delay
                reconnect_wait = min(reconnect_after, reconnect_after_hold)
            prepare_log(log_file, max_log_bytes)
            command, url = current
            mode = "dial" if url else "listen"
            if dial is not None and (mode, url) != started_as:
                note(f"dialling {url}" if url else "listening for a server to connect")
                started_as = (mode, url)
            if url:
                fell_back = None
            started = time.monotonic()
            again = False
            # time held or stopped doesn't count; a dialling daemon counts from its start
            quiet_since = clock() if url else None
            link: tuple[str, str | None, bool | None] = (mode, url, None)
            tell_link(*link)
            linked: bool | None = None
            with open(log_file, "a", buffering=1) as out:
                child = subprocess.Popen(command, stdout=out, stderr=subprocess.STDOUT,
                                         stdin=subprocess.DEVNULL,
                                         # one-thread supervisor: preexec_fn is safe here
                                         preexec_fn=_die_with_parent)  # noqa: PLW1509
                report("running", None)
                if stopping:  # signal landed while starting: pass it on
                    child.terminate()
                while True:
                    try:
                        rc = child.wait(timeout=poll)
                        break
                    except subprocess.TimeoutExpired:
                        pass
                    if _exit_requested(control_file):
                        stopping = True
                        stop_child()
                        return 0
                    wanted = rebuild(current, busy=url is None and linked is True)
                    if wanted != current:
                        if wanted[1] and url is None and wanted[0] == fell_back:
                            out.write("couchside-sendspin: time to dial again, restarting the daemon\n")
                        else:
                            out.write("couchside-sendspin: settings changed, restarting the daemon\n")
                        current, again = wanted, True
                        stop_child()
                        break
                    reason = held()
                    if reason is not None:
                        stop_child()
                        pending = (reason, "stopped")
                        break
                    linked = None if connected is None else connected(url) if url else connected()
                    if (mode, url, linked) != link:
                        link = (mode, url, linked)
                        tell_link(*link)
                    if linked is None:
                        quiet_since = None
                    elif linked:
                        armed, quiet_since, reconnect_wait = True, None, reconnect_after
                        if url:
                            retry_wait = dial_retry
                    elif url:
                        now = clock()
                        if quiet_since is None:
                            quiet_since = now
                        elif now - quiet_since >= dial_timeout:
                            out.write(f"couchside-sendspin: no server at {url} for {dial_timeout:g}s, "
                                      f"listening instead (dialling again in {retry_wait:g}s)\n")
                            fell_back, retry_at = command, now + retry_wait
                            retry_wait = min(retry_wait * 2, dial_retry_max)
                            current, again = rebuild(current), True
                            stop_child()
                            break
                    elif armed:
                        now = clock()
                        if quiet_since is None:
                            quiet_since = now
                        elif now - quiet_since >= reconnect_wait:
                            out.write(f"couchside-sendspin: no server for {reconnect_wait:g}s, "
                                      "restarting the daemon\n")
                            reconnect_wait = min(reconnect_wait * 2, reconnect_max)
                            again = True
                            stop_child()
                            break
            if pending is not None:
                continue
            if again:
                delay = restart_delay
                continue
            if rc == 0 or stopping or _exit_requested(control_file):
                return 0
            if time.monotonic() - started >= healthy_after:
                delay = restart_delay
            report("restarting", rc)
            note(f"daemon exited with {rc}, restarting in {delay:g}s")
            # wait out the delay in short steps: an exit request, a signal, new settings
            # (e.g. an unplugged device switched back to Default) or a hold act at once
            remaining = delay
            while remaining > 0 and not stopping:
                step = min(poll, remaining)
                sleep(step)
                remaining -= step
                if _exit_requested(control_file):
                    return 0
                wanted = rebuild(current)
                if wanted != current:
                    current = wanted
                    delay = restart_delay
                    break
                reason = held()
                if reason is not None:
                    pending = (reason, "not started")
                    break
            else:
                delay = min(delay * 2, max_delay) if delay else 0
        return 0
    finally:
        signal.signal(signal.SIGTERM, old_term)
        signal.signal(signal.SIGINT, old_int)


class StatusFile:
    """Keeps `sendspin.status` up to date: the supervisor's state, and while the daemon
    runs, how it reaches Music Assistant. Written only when something in it changes."""

    def __init__(self, path: Path, build: str, pid: int, hold_reason: Callable[[], str | None]) -> None:
        self.path, self.build, self.pid, self.hold_reason = path, build, pid, hold_reason
        self.state: str | None = None
        self.exit_code: int | None = None
        self.reason: str | None = None
        self.link: tuple[str | None, str | None, bool | None] = (None, None, None)
        self.written: tuple | None = None

    def on_state(self, state: str, rc: int | None) -> None:
        self.state, self.exit_code = state, rc
        self.reason = self.hold_reason() if state == "held" else None
        self.write()

    def on_link(self, mode: str, url: str | None, linked: bool | None) -> None:
        self.link = (mode, url, linked)
        if self.state == "running":
            self.write()

    def write(self) -> None:
        mode, server, linked = self.link if self.state == "running" else (None, None, None)
        what = (self.state, self.exit_code, self.reason, mode, server, linked)
        if what == self.written:
            return
        self.written = what
        write_status(self.path, self.state, self.exit_code, build=self.build, pid=self.pid,
                     reason=self.reason, mode=mode, server=server, connected=linked)


def main() -> int:
    logging.basicConfig(level=logging.INFO)
    lock = acquire_lock(lock_path())
    if lock is None:
        log.info("couchside-sendspin already running")
        return 0
    status = None
    try:
        sendspin_dir = sendspin_settings_dir()
        sendspin_dir.mkdir(parents=True, exist_ok=True)
        path = log_path()
        prepare_log(path)
        last_hold: dict[str, str | None] = {"reason": None}

        def argv(url: str | None = None) -> list[str]:
            return build_daemon_argv(load_settings(), sendspin_dir, url)

        def dial() -> str | None:
            from couchside.core.server_binding import load_binding
            binding = load_binding()
            return dial_url(load_settings(), binding.base_url if binding else None)

        def hold() -> str | None:
            last_hold["reason"] = read_hold(hold_path())
            return last_hold["reason"]

        def connected(url: str | None = None) -> bool | None:
            if url:
                return server_dialled(url)
            return server_connected(load_settings().sendspin_port)

        status = StatusFile(status_path(), build_id(), os.getpid(), lambda: last_hold["reason"])
        return supervise(argv, path, control_file=control_path(), on_state=status.on_state,
                         hold=hold, connected=connected, dial=dial, on_link=status.on_link)
    finally:
        if status is None:
            write_status(status_path(), "stopped", build=build_id(), pid=os.getpid())
        else:
            status.on_state("stopped", None)
        lock.close()


if __name__ == "__main__":
    sys.exit(main())
