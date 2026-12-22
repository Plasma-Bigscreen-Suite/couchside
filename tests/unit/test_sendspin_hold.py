import json

import pytest

from couchside.sendspin.runner import (
    MAX_HOLD_AHEAD,
    established_on_port,
    read_hold,
    server_connected,
)

NOW = 1_000_000.0


def hold_file(tmp_path, data):
    path = tmp_path / "sendspin.hold"
    path.write_text(data if isinstance(data, str) else json.dumps(data))
    return path


def test_a_hold_in_the_near_future_holds_the_speaker(tmp_path):
    assert read_hold(hold_file(tmp_path, {"until": NOW + 30, "reason": "stremio"}), now=NOW) == "stremio"
    assert read_hold(hold_file(tmp_path, {"until": int(NOW) + 1, "reason": "x"}), now=NOW) == "x"
    at_limit = {"until": NOW + MAX_HOLD_AHEAD, "reason": "r" * 64}
    assert read_hold(hold_file(tmp_path, at_limit), now=NOW) == "r" * 64


def test_no_hold_file_means_not_held(tmp_path):
    assert read_hold(tmp_path / "sendspin.hold", now=NOW) is None


def test_the_default_hold_file_and_clock(tmp_path, monkeypatch):
    import time
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert read_hold() is None
    (tmp_path / "couchside").mkdir()
    (tmp_path / "couchside" / "sendspin.hold").write_text(
        json.dumps({"until": time.time() + 60, "reason": "filmmer"}))
    assert read_hold() == "filmmer"


@pytest.mark.parametrize("content", [
    "",                                                         # empty
    "not json",                                                 # unparsable
    "[1, 2]",                                                   # not an object
    '"stremio"',
    {"until": NOW + 30},                                        # a key missing
    {"reason": "stremio"},
    {"until": NOW + 30, "reason": "stremio", "by": "bridge"},   # an extra key
    {"until": str(NOW + 30), "reason": "stremio"},              # until not a number
    {"until": True, "reason": "stremio"},                       # a bool is not a number
    {"until": None, "reason": "stremio"},
    {"until": NOW + 30, "reason": ""},                          # empty reason
    {"until": NOW + 30, "reason": "r" * 65},                    # over-long reason
    {"until": NOW + 30, "reason": "video\napp"},                # non-printable reason
    {"until": NOW + 30, "reason": 7},                           # reason not a string
    {"until": NOW, "reason": "stremio"},                        # expired (now is not the future)
    {"until": NOW - 5, "reason": "stremio"},                    # expired
    {"until": NOW + MAX_HOLD_AHEAD + 1, "reason": "stremio"},   # too far ahead
    "NaN",
    '{"until": NaN, "reason": "stremio"}',                      # NaN is never in the future
    '{"until": Infinity, "reason": "stremio"}',                 # too far ahead
])
def test_a_bad_or_stale_hold_file_is_not_a_hold(tmp_path, content):
    assert read_hold(hold_file(tmp_path, content), now=NOW) is None


def test_an_unreadable_hold_file_is_not_a_hold(tmp_path):
    path = tmp_path / "sendspin.hold"
    path.mkdir()                                                # a directory: reading fails
    assert read_hold(path, now=NOW) is None
    path.rmdir()
    path.write_bytes(b"\xff\xfe not utf-8")
    assert read_hold(path, now=NOW) is None


def test_a_hold_runs_out_by_itself(tmp_path):
    path = hold_file(tmp_path, {"until": NOW + 10, "reason": "vacuumtube"})
    assert read_hold(path, now=NOW + 9.9) == "vacuumtube"
    assert read_hold(path, now=NOW + 10) is None


# --- is a server connected to the daemon: /proc/net/tcp ----------------------------------

# real tables, cut after the tx/rx queue column to fit the page
TCP = """\
  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode
   0: 00000000:22E9 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 1
   1: 0100007F:1F90 0100007F:D2A4 01 00000000:00000000 00:00000000 00000000  1000        0 2
"""
TCP_CONNECTED = TCP + "   2: 0A00000F:22E9 1400000A:C350 01 00000000:00000000 00:00000000 00000000  1000\n"
TCP6_CONNECTED = """\
  sl  local_address                         remote_address                        st tx_queue
   0: 00000000000000000000000000000000:22E9 00000000000000000000000000000000:0000 0A 00000000:0
   1: 0000000000000000FFFF00000F00000A:22E9 0000000000000000FFFF00001400000A:C350 01 00000000:0
"""


def test_an_established_socket_on_the_port_counts():
    assert established_on_port(TCP_CONNECTED, 8937) is True       # 0x22E9
    assert established_on_port(TCP6_CONNECTED, 8937) is True


def test_listening_or_other_ports_do_not_count():
    assert established_on_port(TCP, 8937) is False                # listening (0A) only
    assert established_on_port(TCP, 8080) is True                 # 0x1F90, established
    assert established_on_port(TCP_CONNECTED, 9000) is False
    assert established_on_port("", 8937) is False


def test_odd_lines_are_skipped():
    table = TCP.splitlines()[0] + "\n   short line\n   3: 0100007F:ZZZZ 0100007F:D2A4 01 x\n"
    assert established_on_port(table, 8937) is False


def test_server_connected_reads_both_tables(tmp_path):
    tcp, tcp6, missing = tmp_path / "tcp", tmp_path / "tcp6", tmp_path / "missing"
    tcp.write_text(TCP)
    tcp6.write_text(TCP6_CONNECTED)
    assert server_connected(8937, (tcp, tcp6)) is True             # found in tcp6
    tcp6.write_text(TCP)
    assert server_connected(8937, (tcp, tcp6)) is False            # read, nothing connected
    assert server_connected(8937, (missing, tcp6)) is False        # one table is enough
    assert server_connected(8937, (missing, tmp_path / "gone")) is None   # can't tell

