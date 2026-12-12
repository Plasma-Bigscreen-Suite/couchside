import json
import stat
from pathlib import Path

from couchside.core.paths import config_dir, sendspin_settings_dir, state_dir
from couchside.core.settings import (
    AppSettings,
    load_settings,
    load_token,
    save_settings,
    save_token,
)


def test_defaults_when_missing(tmp_path):
    s = load_settings(tmp_path / "settings.json")
    assert s.server_url is None
    assert s.player_name == "Living Room TV"
    assert s.qr_caption == "Scan to add songs"
    assert s.guest_public_url is None
    assert s.guest_port == 8780          # not Bigscreen Bridge's 8765
    assert s.autostart_requested is False
    assert s.sendspin_port == 8937


def test_roundtrip(tmp_path):
    p = tmp_path / "settings.json"
    s = AppSettings(server_url="http://h:8095", player_name="Den", qr_caption="Hi",
                    guest_public_url="https://party.example.com", autostart_requested=True)
    save_settings(s, p)
    assert load_settings(p) == s


def test_unknown_keys_ignored(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text(json.dumps({"server_url": "http://x:8095", "bogus": 1}))
    assert load_settings(p).server_url == "http://x:8095"


def test_corrupt_settings_uses_defaults(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text("{not json")
    assert load_settings(p) == AppSettings()


def test_wrong_types_use_defaults(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text(json.dumps({"player_name": 5, "server_url": "http://x:8095"}))
    s = load_settings(p)
    assert s.player_name == "Living Room TV"
    assert s.server_url == "http://x:8095"


def test_save_creates_parent_dir(tmp_path):
    p = tmp_path / "a" / "b" / "settings.json"
    save_settings(AppSettings(), p)
    assert p.exists()


def test_token_file_is_0600(tmp_path):
    p = tmp_path / "token"
    save_token("secret", p)
    assert stat.S_IMODE(p.stat().st_mode) == 0o600


def test_token_stripped(tmp_path):
    p = tmp_path / "token"
    save_token("  abc\n", p)
    assert load_token(p) == "abc"


def test_missing_or_empty_token_is_none(tmp_path):
    p = tmp_path / "token"
    assert load_token(p) is None
    p.write_text("  \n")
    assert load_token(p) is None


def test_xdg_paths(monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", "/tmp/x")
    monkeypatch.setenv("XDG_STATE_HOME", "/tmp/s")
    assert config_dir() == Path("/tmp/x/couchside")
    assert sendspin_settings_dir() == Path("/tmp/x/sendspin")
    assert state_dir() == Path("/tmp/s/couchside")


def test_xdg_fallbacks(monkeypatch, tmp_path):
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    assert config_dir() == tmp_path / ".config" / "couchside"
    assert state_dir() == tmp_path / ".local" / "state" / "couchside"


from couchside.core.settings import normalize_server_url  # noqa: E402


def test_normalize_server_url():
    assert normalize_server_url("") is None
    assert normalize_server_url("  ") is None
    assert normalize_server_url("192.0.2.3") == "http://192.0.2.3:8095"
    assert normalize_server_url("http://mass.local/") == "http://mass.local:8095"
    assert normalize_server_url("http://h:9000") == "http://h:9000"
    assert normalize_server_url("https://ma.example.com") == "https://ma.example.com"


def test_lyrics_enabled_round_trip(tmp_path):
    from couchside.core.settings import AppSettings, load_settings, save_settings
    p = tmp_path / "settings.json"
    assert load_settings(p).lyrics_enabled is True
    save_settings(AppSettings(lyrics_enabled=False), p)
    assert load_settings(p).lyrics_enabled is False


def test_lyrics_size_round_trip(tmp_path):
    from couchside.core.settings import AppSettings, load_settings, save_settings
    p = tmp_path / "settings.json"
    assert load_settings(p).lyrics_size == "medium"
    save_settings(AppSettings(lyrics_size="small"), p)
    assert load_settings(p).lyrics_size == "small"


def test_lyrics_language_settings_round_trip(tmp_path):
    from couchside.core.settings import AppSettings, load_settings, save_settings
    p = tmp_path / "settings.json"
    s = load_settings(p)
    assert (s.lyrics_language, s.lyrics_translate, s.translate_service, s.libretranslate_url) == \
        ("romanized", False, "google", None)
    save_settings(AppSettings(lyrics_language="original", lyrics_translate=True,
                              translate_service="libretranslate", libretranslate_url="http://pi:5000"), p)
    s = load_settings(p)
    assert (s.lyrics_language, s.lyrics_translate, s.translate_service, s.libretranslate_url) == \
        ("original", True, "libretranslate", "http://pi:5000")


def test_secret_file_is_private(tmp_path, monkeypatch):
    import stat

    from couchside.core.settings import load_secret, save_secret
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert load_secret("deepl_key") is None
    save_secret("deepl_key", "  abc:fx \n")
    assert load_secret("deepl_key") == "abc:fx"
    mode = (tmp_path / "couchside" / "deepl_key").stat().st_mode
    assert stat.S_IMODE(mode) == 0o600


def test_visualizer_and_look_settings(tmp_path):
    from couchside.core.settings import AppSettings, load_settings
    s = AppSettings()
    assert (s.visualizer_source, s.visualizer_intensity, s.visualizer_mode, s.accent) == (
        None, 1.0, "radial", "teal-pink")
    p = tmp_path / "settings.json"
    p.write_text('{"visualizer_intensity": 2}')
    got = load_settings(p).visualizer_intensity
    assert got == 2.0 and isinstance(got, float)
    p.write_text('{"visualizer_intensity": "x", "visualizer_mode": 3}')
    assert load_settings(p).visualizer_intensity == 1.0 and load_settings(p).visualizer_mode == "radial"
    p.write_text('{"visualizer_intensity": true}')
    assert load_settings(p).visualizer_intensity == 1.0


def test_settings_that_are_not_an_object_use_defaults(tmp_path):
    from couchside.core.settings import AppSettings, load_settings
    path = tmp_path / "settings.json"
    path.write_text('["not", "an", "object"]')
    assert load_settings(path) == AppSettings()


def test_a_failed_write_keeps_the_old_file_and_leaves_no_temporary_one(tmp_path, monkeypatch):
    import os

    import pytest

    from couchside.core import settings
    path = tmp_path / "settings.json"
    path.write_text("old")

    def no_space(src, dst):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(os, "replace", no_space)
    with pytest.raises(OSError, match="No space"):
        settings._atomic_write(path, "new")
    assert path.read_text() == "old" and [f.name for f in tmp_path.iterdir()] == ["settings.json"]


def test_the_removed_portal_check_level_is_ignored_in_a_hand_edited_file(tmp_path):
    import json

    from couchside.core.settings import AppSettings, load_settings, save_settings
    p = tmp_path / "settings.json"
    p.write_text(json.dumps({"guest_portal_enabled": True, "guest_portal_access": "elevated",
                             "guest_portal_timeout": 5}))
    s = load_settings(p)
    assert (s.guest_portal_enabled, s.guest_portal_timeout) == (True, 5)
    assert not hasattr(s, "guest_portal_access") and not hasattr(AppSettings(), "guest_portal_access")
    save_settings(s, p)
    assert "guest_portal_access" not in json.loads(p.read_text())


def test_the_portal_lookup_token_has_its_own_private_file(tmp_path, monkeypatch):
    import json
    import stat

    from couchside.core.guest_portal import TOKEN_FILE
    from couchside.core.settings import AppSettings, load_secret, save_secret, save_settings
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert TOKEN_FILE == "portal_token" and load_secret(TOKEN_FILE) is None
    save_secret(TOKEN_FILE, " lookup-token-0123456789abcdefghijklmnop\n")
    assert load_secret(TOKEN_FILE) == "lookup-token-0123456789abcdefghijklmnop"
    path = tmp_path / "couchside" / "portal_token"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    save_settings(AppSettings(guest_portal_enabled=True))
    saved = (tmp_path / "couchside" / "settings.json").read_text()
    assert "lookup-token" not in saved and not any("token" in k for k in json.loads(saved))


def test_autoplay_playlists_round_trip(tmp_path):
    p = tmp_path / "settings.json"
    entry = {"uri": "spotify://playlist/abc", "name": "Friday Night", "source": "Spotify"}
    assert AppSettings().autoplay_playlists == []
    save_settings(AppSettings(autoplay_playlists=[entry]), p)
    assert json.loads(p.read_text())["autoplay_playlists"] == [entry]
    assert load_settings(p).autoplay_playlists == [entry]


def test_malformed_autoplay_playlists_are_dropped_on_load(tmp_path):
    p = tmp_path / "settings.json"
    good = {"uri": "spotify://playlist/abc", "name": "Friday Night", "source": "Spotify"}
    p.write_text(json.dumps({"autoplay_playlists": [
        good, "junk", {"uri": "x://playlist/1"}, {"uri": "", "name": "a", "source": "b"},
        {"uri": 5, "name": "a", "source": "b"}, {"uri": "x" * 501, "name": "a", "source": "b"},
        dict(good), {**good, "uri": "ytmusic://playlist/x", "extra": 1}]}))
    assert load_settings(p).autoplay_playlists == [
        good, {"uri": "ytmusic://playlist/x", "name": "Friday Night", "source": "Spotify"}]
    p.write_text(json.dumps({"autoplay_playlists": "nope"}))
    assert load_settings(p).autoplay_playlists == []
    many = [{"uri": f"x://playlist/{n}", "name": "a", "source": "b"} for n in range(15)]
    p.write_text(json.dumps({"autoplay_playlists": many}))
    assert load_settings(p).autoplay_playlists == many[:10]


def test_an_auto_play_list_that_is_not_a_list_is_empty():
    from couchside.core.settings import clean_playlists
    for bad in (None, "spotify://playlist/x", {"uri": "spotify://playlist/x"}, 7):
        assert clean_playlists(bad) == []
