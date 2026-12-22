from couchside.core.connection import ConnState
from couchside.core.status import needs_setup, status_text


def test_connecting():
    assert status_text(ConnState.CONNECTING, False) == "Connecting to Music Assistant…"
    assert status_text(ConnState.DISCOVERING, False) == "Connecting to Music Assistant…"
    assert status_text(ConnState.IDLE, False) == "Connecting to Music Assistant…"


def test_reconnecting():
    assert status_text(ConnState.RECONNECTING, True) == "Reconnecting…"


def test_auth_failed():
    assert status_text(ConnState.AUTH_FAILED, False) == "Login failed — check token in Settings"


def test_no_server():
    assert status_text(ConnState.NO_SERVER, False) == "No Music Assistant server found"


def test_waiting_for_local_player():
    assert status_text(ConnState.CONNECTED, False) == "Waiting for this TV's speaker…"


def test_connected_with_player_is_empty():
    assert status_text(ConnState.CONNECTED, True) == ""


def test_missing_token_wording():
    assert status_text(ConnState.AUTH_FAILED, False, has_token=False) == \
        "Enter your Music Assistant token in Settings"


def test_needs_setup():
    assert needs_setup(ConnState.CONNECTING, has_token=False)
    assert needs_setup(ConnState.AUTH_FAILED, has_token=True)
    assert needs_setup(ConnState.NO_SERVER, has_token=True)
    assert not needs_setup(ConnState.CONNECTED, has_token=True)
    assert not needs_setup(ConnState.RECONNECTING, has_token=True)


def test_a_held_speaker_says_why_it_is_off():
    held = "This TV's speaker is off while a video app is in front"
    assert status_text(ConnState.CONNECTED, False, speaker_held=True) == held
    assert status_text(ConnState.CONNECTED, True, speaker_held=True) == held
    assert status_text(ConnState.RECONNECTING, False, speaker_held=True) == "Reconnecting…"
