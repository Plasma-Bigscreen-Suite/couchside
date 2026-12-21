"""Where the speaker dials (Music Assistant's Sendspin server, from the address the app uses)
and how the supervisor tells that the dialling daemon is connected (/proc/net/tcp)."""

import ipaddress

import pytest

from couchside.core.settings import AppSettings
from couchside.sendspin.runner import (
    dial_url,
    established_to,
    kernel_address,
    sendspin_url,
    server_dialled,
)

# --- the address to dial ---------------------------------------------------------------------

@pytest.mark.parametrize(("address", "url"), [
    ("http://192.0.2.10:8095", "ws://192.0.2.10:8927/sendspin"),      # as the app stores it
    ("192.0.2.10", "ws://192.0.2.10:8927/sendspin"),                  # typed without http://
    ("http://music.example:8095/", "ws://music.example:8927/sendspin"),
    ("https://music.example", "wss://music.example:8927/sendspin"),   # https: wss
    ("HTTPS://Music.Example:443/ma", "wss://music.example:8927/sendspin"),
    ("http://[fd00::10]:8095", "ws://[fd00::10]:8927/sendspin"),      # IPv6 keeps its brackets
    ("http://[FD00:0:0::10]:8095", "ws://[fd00::10]:8927/sendspin"),
    ("  http://192.0.2.10:8095  ", "ws://192.0.2.10:8927/sendspin"),
    ("ws://192.0.2.10:8095", "ws://192.0.2.10:8927/sendspin"),
])
def test_the_sendspin_server_is_on_the_music_assistant_host(address, url):
    assert sendspin_url(address, 8927) == url


def test_the_sendspin_port_comes_from_the_setting():
    assert sendspin_url("http://192.0.2.10:8095", 9000) == "ws://192.0.2.10:9000/sendspin"


@pytest.mark.parametrize("address", [
    None, "", "   ", "http://", "http://:8095", "ftp://192.0.2.10", "http://[fd00::10",
    "http://bad host:8095", "http://-music.example", "http://music_.example!",
    "http://..:8095", 42,
])
def test_no_usable_address_means_no_dialling(address):
    assert sendspin_url(address, 8927) is None


@pytest.mark.parametrize("port", [0, -1, 65536, True, "8927", None])
def test_a_bad_port_means_no_dialling(port):
    assert sendspin_url("http://192.0.2.10:8095", port) is None


def test_the_typed_address_wins_over_the_one_the_token_belongs_to():
    typed = AppSettings(server_url="http://192.0.2.20:8095")
    assert dial_url(typed, "http://192.0.2.10:8095") == "ws://192.0.2.20:8927/sendspin"
    assert dial_url(AppSettings(), "http://192.0.2.10:8095") == "ws://192.0.2.10:8927/sendspin"
    assert dial_url(AppSettings(), None) is None                          # discovery, nothing bound


def test_listen_never_dials_and_anything_else_is_auto():
    bound = "http://192.0.2.10:8095"
    assert dial_url(AppSettings(sendspin_connection="listen"), bound) is None
    assert dial_url(AppSettings(sendspin_connection="listen", server_url=bound), None) is None
    assert dial_url(AppSettings(sendspin_connection="auto"), bound) is not None
    assert dial_url(AppSettings(sendspin_connection="sometimes"), bound) is not None


def test_the_server_port_setting_is_used():
    s = AppSettings(sendspin_server_port=9100)
    assert dial_url(s, "http://192.0.2.10:8095") == "ws://192.0.2.10:9100/sendspin"
    assert dial_url(AppSettings(sendspin_server_port=0), "http://192.0.2.10:8095") is None


def test_the_new_settings_load_from_the_file(tmp_path):
    import json

    from couchside.core.settings import load_settings
    path = tmp_path / "settings.json"

    def loaded():
        s = load_settings(path)
        return s.sendspin_connection, s.sendspin_server_port
    assert loaded() == ("auto", 8927)
    path.write_text(json.dumps({"sendspin_connection": "listen", "sendspin_server_port": 9100}))
    assert loaded() == ("listen", 9100)
    path.write_text(json.dumps({"sendspin_connection": 1, "sendspin_server_port": "9100"}))
    assert loaded() == ("auto", 8927)


# --- the kernel's addresses ------------------------------------------------------------------

def _word(raw: bytes) -> str:
    """One 32-bit word as /proc/net/tcp writes it on this machine."""
    import struct
    return f"{struct.unpack('=I', raw)[0]:08X}"


def _kernel(ip: str) -> str:
    raw = ipaddress.ip_address(ip).packed
    return "".join(_word(raw[i:i + 4]) for i in range(0, len(raw), 4))


def test_kernel_addresses_are_read_in_the_machines_byte_order():
    assert kernel_address(_kernel("192.0.2.10")) == ipaddress.ip_address("192.0.2.10")
    assert kernel_address(_kernel("fd00::10")) == ipaddress.ip_address("fd00::10")
    # IPv4 seen through an IPv6 socket: the IPv4 address
    assert kernel_address(_kernel("::ffff:192.0.2.10")) == ipaddress.ip_address("192.0.2.10")


def test_kernel_addresses_on_a_little_endian_machine():
    import sys
    if sys.byteorder != "little":
        pytest.skip("the literal tables below are from a little-endian machine")
    assert kernel_address("0A0200C0") == ipaddress.ip_address("192.0.2.10")
    assert kernel_address("0000000000000000FFFF00000A0200C0") == ipaddress.ip_address("192.0.2.10")
    assert kernel_address("000000FD000000000000000010000000") == ipaddress.ip_address("fd00::10")


@pytest.mark.parametrize("text", ["", "0A0200", "ZZZZZZZZ", "0A0200C00", "x" * 32])
def test_odd_kernel_addresses_are_none(text):
    assert kernel_address(text) is None


# --- is the dialling daemon connected ----------------------------------------------------------

HEAD = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"


def _row(n, local, remote, state="01"):
    return f"   {n}: {local} {remote} {state} 00000000:00000000 00:00000000 00000000  1000        0 {n}\n"


ME = _kernel("192.0.2.50")
MA = _kernel("192.0.2.10")
OTHER = _kernel("192.0.2.99")
TCP_DIALLED = HEAD + _row(0, f"{ME}:C350", f"{MA}:22DF")            # to 192.0.2.10:8927
TCP_INCOMING = HEAD + _row(0, f"{ME}:22DF", f"{MA}:C350")           # to local port 8927
TCP_ELSEWHERE = HEAD + _row(0, f"{ME}:C350", f"{OTHER}:22DF")
TCP_WAITING = HEAD + _row(0, f"{ME}:C350", f"{MA}:22DF", "06")       # TIME_WAIT
TCP6_DIALLED = HEAD + _row(0, f"{_kernel('fd00::50')}:C350", f"{_kernel('fd00::10')}:22DF")
TCP6_MAPPED = HEAD + _row(0, f"{_kernel('::ffff:192.0.2.50')}:C350", f"{_kernel('::ffff:192.0.2.10')}:22DF")


def test_a_connection_to_the_servers_port_counts():
    assert established_to(TCP_DIALLED, 8927) is True
    assert established_to(TCP_DIALLED, 8927, "192.0.2.10") is True
    assert established_to(TCP_DIALLED, 8927, "music.example") is True   # a name: any address


def test_other_hosts_ports_and_states_do_not_count():
    assert established_to(TCP_DIALLED, 8928) is False
    assert established_to(TCP_ELSEWHERE, 8927, "192.0.2.10") is False
    assert established_to(TCP_INCOMING, 8927) is False      # the local port is not the remote one
    assert established_to(TCP_WAITING, 8927) is False
    assert established_to("", 8927) is False


def test_ipv6_and_ipv4_mapped_connections_count():
    assert established_to(TCP6_DIALLED, 8927, "fd00::10") is True
    assert established_to(TCP6_DIALLED, 8927, "fd00::11") is False
    assert established_to(TCP6_MAPPED, 8927, "192.0.2.10") is True
    assert established_to(TCP6_MAPPED, 8927, "::ffff:192.0.2.10") is True


def test_odd_lines_are_skipped_when_looking_for_the_server():
    table = (HEAD + "   short line\n" + _row(1, f"{ME}:C350", f"{MA}:ZZZZ")
             + _row(2, f"{ME}:C350", "nonsense:22DF"))
    assert established_to(table, 8927) is True             # the port matched, the address is unknown
    assert established_to(table, 8927, "192.0.2.10") is False


def test_server_dialled_reads_both_tables(tmp_path):
    tcp, tcp6, missing = tmp_path / "tcp", tmp_path / "tcp6", tmp_path / "missing"
    tcp.write_text(TCP_ELSEWHERE)
    tcp6.write_text(TCP6_MAPPED)
    url = "ws://192.0.2.10:8927/sendspin"
    assert server_dialled(url, (tcp, tcp6)) is True
    tcp6.write_text(HEAD)
    assert server_dialled(url, (tcp, tcp6)) is False
    assert server_dialled(url, (missing, tmp_path / "gone")) is None        # can't tell
    tcp.write_text(TCP6_DIALLED)
    assert server_dialled("ws://[fd00::10]:8927/sendspin", (tcp,)) is True
    assert server_dialled("ws://music.example:8927/sendspin", (tcp,)) is True


def test_server_dialled_with_default_or_odd_ports(tmp_path):
    tcp = tmp_path / "tcp"
    tcp.write_text(HEAD + _row(0, f"{ME}:C350", f"{MA}:01BB"))           # to port 443
    assert server_dialled("wss://192.0.2.10/sendspin", (tcp,)) is True
    assert server_dialled("ws://192.0.2.10/sendspin", (tcp,)) is False    # port 80
    assert server_dialled("ws://192.0.2.10:notaport/sendspin", (tcp,)) is None
    assert server_dialled("nonsense", (tcp,)) is None
