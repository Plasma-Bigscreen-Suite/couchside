import asyncio

import pytest

QtCore = pytest.importorskip("PySide6.QtCore")

from couchside.core.playback import NowPlaying  # noqa: E402
from couchside.core.settings import AppSettings  # noqa: E402

PROXY = "http://ma:8095/imageproxy/abc?size=512&fmt=jpg"


@pytest.fixture
def ctl(tmp_path, monkeypatch, qt_app):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    from couchside.ui.controller import AppController
    c = AppController(AppSettings())
    c.playback.now_playing = NowPlaying(
        "T", "A", "B", PROXY, "playing", duration=261, elapsed=12.5, elapsed_at=1000.0,
        shuffle=True, repeat="all", volume=40, palette_dark=(25, 28, 41), queue_id="q")
    yield c
    # Stop its timers here, on the main thread: a controller left with a running timer can be
    # garbage-collected later on another thread, and Qt then crashes in a later test.
    from PySide6.QtCore import QTimer
    for timer in c.findChildren(QTimer):
        timer.stop()


def test_progress_and_modes(ctl):
    assert ctl.hasDuration and ctl.duration == 261
    assert (ctl.positionBase, ctl.positionAt) == (12.5, 1000.0)
    assert ctl.shuffle and ctl.repeatMode == "all"
    assert ctl.volume == 40 and ctl.hasVolume
    assert ctl.backgroundColour == "#191c29"


def test_artwork_sizes(ctl):
    assert "size=1024" in ctl.artUrlLarge
    assert "size=1024" in ctl.artUrl  # 600 requested, proxy only serves 256/512/1024


def test_no_volume_control(ctl):
    from dataclasses import replace
    ctl.playback.now_playing = replace(ctl.playback.now_playing, volume=None, duration=None)
    assert ctl.volume == -1 and not ctl.hasVolume
    assert not ctl.hasDuration and ctl.duration == 0


def test_nothing_playing_defaults(ctl):
    ctl.playback.now_playing = None
    assert ctl.artUrl == "" and ctl.artUrlLarge == ""
    assert ctl.repeatMode == "off" and not ctl.shuffle and not ctl.hasVolume
    assert ctl.backgroundColour == "#0d0b1a"


def test_format_time_slot(ctl):
    assert ctl.formatTime(261) == "4:21"


async def test_slots_schedule_playback_commands(ctl, monkeypatch):
    calls = []

    def stub(name):
        async def f(*args):
            calls.append((name, *args))
        return f

    for name in ("cycle_repeat", "toggle_shuffle", "set_volume", "step_volume"):
        monkeypatch.setattr(ctl.playback, name, stub(name))
    ctl.cycleRepeat()
    ctl.toggleShuffle()
    ctl.setVolume(55)
    ctl.volumeUp()
    ctl.volumeDown()
    await asyncio.sleep(0)
    assert calls == [("cycle_repeat",), ("toggle_shuffle",), ("set_volume", 55),
                     ("step_volume", 5), ("step_volume", -5)]


# --- Phase 3: library, queue, speakers -------------------------------------------

from types import SimpleNamespace as NS  # noqa: E402

from couchside.core.connection import ConnState  # noqa: E402
from couchside.core.library import MediaCard, SearchOutcome  # noqa: E402
from couchside.core.queue import QueueRow  # noqa: E402

CARD = MediaCard("x://t/1", "track", "Song", "Artist", PROXY, "x://t/1")


def wire(ctl, players=()):
    by_id = {p.player_id: p for p in players}
    ctl.conn.client = NS(players=NS(get=by_id.get, __iter__=None), player_queues=NS(get=lambda q: None))
    ctl.conn.client.players = type("P", (), {"get": staticmethod(by_id.get),
                                             "__iter__": lambda self: iter(by_id.values())})()
    ctl.conn.state = ConnState.CONNECTED
    ctl.playback.active_player_id = "tv"


async def settle():
    for _ in range(5):
        await asyncio.sleep(0)


async def test_search_rows_shape(ctl, monkeypatch):
    wire(ctl)

    async def fake_search(client, q, limit=12, library_only=False):
        return SearchOutcome(rows=[("Tracks", [CARD])])
    monkeypatch.setattr("couchside.ui.controller.library.search", fake_search)
    ctl.search("love")
    await settle()
    assert ctl.libraryRows == [{"title": "Tracks", "items": [
        {"key": "x://t/1", "kind": "track", "title": "Song", "subtitle": "Artist",
         "imageUrl": PROXY.replace("size=512", "size=256"), "uri": "x://t/1"}]}]
    assert ctl.libraryError == "" and not ctl.libraryBusy


async def test_search_error_text(ctl, monkeypatch):
    wire(ctl)

    async def fake_search(client, q, limit=12, library_only=False):
        return SearchOutcome(error="Search failed — check the connection")
    monkeypatch.setattr("couchside.ui.controller.library.search", fake_search)
    ctl.search("love")
    await settle()
    assert ctl.libraryRows == [] and ctl.libraryError.startswith("Search failed")


async def test_play_uri_uses_controlled_player(ctl, monkeypatch):
    wire(ctl)
    calls = []

    async def fake_play(client, queue_id, uri, mode):
        calls.append((queue_id, uri, mode))
        return True
    monkeypatch.setattr("couchside.ui.controller.library.play", fake_play)
    ctl.playUri("x://t/1", "next")
    await settle()
    assert calls == [("tv", "x://t/1", "next")]


async def test_failed_action_sets_toast(ctl, monkeypatch):
    wire(ctl)

    async def fake_play(client, queue_id, uri, mode):
        return False
    monkeypatch.setattr("couchside.ui.controller.library.play", fake_play)
    ctl.playUri("x://t/1", "add")
    await settle()
    assert ctl.toast == "Couldn't add to the queue"
    ctl.clearToast()
    assert ctl.toast == ""


async def test_queue_rows_shape(ctl, monkeypatch):
    wire(ctl)

    async def fake_load(client, queue_id, current):
        return [QueueRow("a", "Song", "Artist", None, 200, True)]
    monkeypatch.setattr("couchside.ui.controller.queue.load_queue", fake_load)
    ctl.loadQueue()
    await settle()
    assert ctl.queueRows == [{"itemId": "a", "title": "Song", "subtitle": "Artist", "imageUrl": "",
                              "duration": 200, "current": True, "addedBy": ""}]


def test_speaker_rows_shape(ctl):
    tv = NS(player_id="tv", name="Living Room TV", available=True, enabled=True, type=NS(value="player"),
            group_members=[], can_group_with=["mac"], synced_to=None, current_media=None)
    mac = NS(player_id="mac", name="Mac mini", available=True, enabled=True, type=NS(value="player"),
             group_members=[], can_group_with=["tv"], synced_to=None, current_media=None)
    wire(ctl, [tv, mac])
    ctl.playback.local_player_found = True
    ctl._local_id = lambda: "tv"
    rows = ctl.speakerRows
    assert rows[0] == {"playerId": "tv", "name": "Living Room TV", "isGroup": False, "available": True,
                       "controlled": True, "local": True, "syncedTo": "", "members": [],
                       "canSync": False, "playing": ""}
    assert rows[1]["canSync"]


async def test_control_speaker_switches_playback(ctl):
    wire(ctl)
    refreshed = []
    ctl.playback.refresh = lambda: refreshed.append(1)
    ctl.controlSpeaker("mac")
    assert ctl.playback.user_player_id == "mac" and refreshed


def test_speakers_signal_only_when_rows_change(ctl):
    tv = NS(player_id="tv", name="TV", available=True, enabled=True, type=NS(value="player"),
            group_members=[], can_group_with=[], synced_to=None, current_media=None)
    wire(ctl, [tv])
    fired = []
    ctl.speakersChanged.connect(lambda: fired.append(1))
    evt = NS(event=NS(value="player_updated"), object_id="tv")
    ctl._on_event(evt)
    ctl._on_event(evt)           # nothing changed: no second signal
    tv.name = "Den TV"
    ctl._on_event(evt)
    assert len(fired) == 2


def test_queue_reload_only_on_item_or_current_change(ctl, monkeypatch):
    wire(ctl)
    loads = []
    monkeypatch.setattr(ctl, "loadQueue", lambda: loads.append(1))
    ctl._queue_visible = True
    current = ["a"]
    monkeypatch.setattr(ctl, "_current_item_id", lambda qid: current[0])
    upd = NS(event=NS(value="queue_updated"), object_id="tv")
    ctl._on_event(upd)
    ctl._on_event(upd)           # same current item: no reload
    current[0] = "b"
    ctl._on_event(upd)           # track changed
    ctl._on_event(NS(event=NS(value="queue_items_updated"), object_id="tv"))
    assert len(loads) == 3


async def test_queue_reloads_when_controlled_speaker_changes(ctl, monkeypatch):
    wire(ctl)
    loads = []
    monkeypatch.setattr(ctl, "loadQueue", lambda: loads.append(1))
    ctl._queue_visible = True
    ctl._on_update()                     # remembers the current queue (tv)
    loads.clear()
    ctl._on_update()                     # nothing changed
    assert loads == []
    ctl.playback.active_player_id = "mac"   # e.g. fell back / switched speaker
    ctl._on_update()
    assert loads == [1]


# --- Phase 4: lyrics -------------------------------------------------------------

from dataclasses import replace  # noqa: E402

from couchside.core.lyrics import LyricLine  # noqa: E402


class FakeLyrics:
    def __init__(self, result=None, gate=None):
        self.result, self.gate, self.asked = result, gate, []

    async def get(self, info):
        self.asked.append(info)
        if self.gate is not None:
            await self.gate.wait()
        return self.result


def song(ctl, uri, title="T"):
    ctl.playback.now_playing = replace(ctl.playback.now_playing, uri=uri, title=title)
    ctl._on_update()


async def test_lyrics_fetched_on_track_change(ctl):
    ctl._lyrics_fetcher = FakeLyrics([LyricLine(1.0, "hello")])
    song(ctl, "x://1")
    await settle()
    assert ctl.hasLyrics and ctl.lyricLines == [{"t": 1.0, "text": "hello", "sub": ""}]
    info = ctl._lyrics_fetcher.asked[0]
    assert (info.title, info.artist, info.album, info.duration, info.uri) == ("T", "A", "B", 261, "x://1")


async def test_stale_lyrics_dropped(ctl):
    gate = asyncio.Event()
    slow = FakeLyrics([LyricLine(1.0, "old song")], gate=gate)
    ctl._lyrics_fetcher = slow
    song(ctl, "x://1")
    await settle()
    ctl._lyrics_fetcher = FakeLyrics(None)
    song(ctl, "x://2")            # skipped before the first lookup finished
    gate.set()
    await settle()
    assert not ctl.hasLyrics and ctl.lyricLines == []


async def test_lyrics_disabled_skips_fetch(ctl):
    f = FakeLyrics([LyricLine(1.0, "x")])
    ctl._lyrics_fetcher = f
    ctl.lyricsEnabled = False
    song(ctl, "x://1")
    await settle()
    assert f.asked == [] and not ctl.hasLyrics
    ctl.lyricsEnabled = True           # turning it back on fetches for the current song
    await settle()
    assert ctl.hasLyrics


async def test_same_track_does_not_refetch(ctl):
    f = FakeLyrics([LyricLine(1.0, "x")])
    ctl._lyrics_fetcher = f
    song(ctl, "x://1")
    song(ctl, "x://1")
    await settle()
    assert len(f.asked) == 1


async def test_lyrics_pending_while_looking(ctl):
    gate = asyncio.Event()
    ctl._lyrics_fetcher = FakeLyrics([LyricLine(1.0, "x")], gate=gate)
    song(ctl, "x://1")
    await settle()
    assert ctl.lyricsPending and not ctl.hasLyrics
    gate.set()
    await settle()
    assert not ctl.lyricsPending and ctl.hasLyrics


async def test_metadata_change_on_same_uri_refetches(ctl):
    # A radio-style stream keeps its uri while the title changes.
    f = FakeLyrics(None)
    ctl._lyrics_fetcher = f
    song(ctl, "x://station", title="Song A")
    song(ctl, "x://station", title="Song B")
    await settle()
    assert [i.title for i in f.asked] == ["Song A", "Song B"]


def test_lyrics_size_cycles_and_saves(ctl, tmp_path):
    from couchside.core.settings import load_settings
    assert ctl.lyricsSize == "medium"
    ctl.cycleLyricsSize()
    assert ctl.lyricsSize == "large"
    ctl.cycleLyricsSize()
    assert ctl.lyricsSize == "small"
    assert load_settings().lyrics_size == "small"


def test_unknown_lyrics_size_reads_as_medium(ctl):
    ctl._settings.lyrics_size = "huge"
    assert ctl.lyricsSize == "medium"


# --- lyrics language / translation ---------------------------------------------------

PUNJABI = [LyricLine(1.0, "ਹਾਏ, ਨੀ old film ਵਰਗੀ ਏ"), LyricLine(2.0, ""), LyricLine(3.0, "ਮਿੱਠੀਆਂ ਗੱਲਾਂ")]
ENGLISH = [LyricLine(1.0, "Alas, my love, you do me wrong"), LyricLine(2.0, "To cast me off discourteously")]


class FakeTranslator:
    def __init__(self, result=None, gate=None):
        self.result, self.gate, self.asked = result, gate, []

    async def translate(self, lines):
        self.asked.append(lines)
        if self.gate is not None:
            await self.gate.wait()
        return self.result


async def lyrics_for(ctl, lines, uri="x://1"):
    ctl._lyrics_fetcher = FakeLyrics(lines)
    song(ctl, uri)
    await settle()


async def test_romanized_by_default(ctl):
    await lyrics_for(ctl, PUNJABI)
    assert [ln["text"] for ln in ctl.lyricLines] == ["hae, ni old film vargi e", "", "mitthian gallan"]
    assert all(ln["sub"] == "" for ln in ctl.lyricLines)


async def test_original_keeps_script(ctl):
    await lyrics_for(ctl, PUNJABI)
    ctl.cycleLyricsLanguage()                     # romanized -> original
    assert ctl.lyricsLanguage == "original"
    assert ctl.lyricLines[0]["text"] == "ਹਾਏ, ਨੀ old film ਵਰਗੀ ਏ"


async def test_english_only_hides_other_languages(ctl):
    await lyrics_for(ctl, PUNJABI)
    ctl.cycleLyricsLanguage()
    ctl.cycleLyricsLanguage()                     # -> english_only
    assert ctl.lyricsLanguage == "english_only" and not ctl.hasLyrics
    await lyrics_for(ctl, ENGLISH, uri="x://2")
    assert ctl.hasLyrics and ctl.lyricLines[0]["text"] == "Alas, my love, you do me wrong"
    ctl.cycleLyricsLanguage()                     # back to romanized
    assert ctl.lyricsLanguage == "romanized"


async def test_translation_fills_lines_underneath(ctl, monkeypatch):
    t = FakeTranslator(["Oh, like an old film", "", "sweet talk"])
    monkeypatch.setattr(ctl, "_translator", lambda: t)
    ctl.toggleLyricsTranslate()
    await lyrics_for(ctl, PUNJABI)
    await settle()
    assert [ln["sub"] for ln in ctl.lyricLines] == ["Oh, like an old film", "", "sweet talk"]
    assert t.asked == [[ln.text for ln in PUNJABI]]  # the original text is translated


async def test_translation_off_or_english_sends_nothing(ctl, monkeypatch):
    t = FakeTranslator(["x"])
    monkeypatch.setattr(ctl, "_translator", lambda: t)
    await lyrics_for(ctl, PUNJABI)                # switch is off by default
    await lyrics_for(ctl, ENGLISH, uri="x://2")
    ctl.toggleLyricsTranslate()                   # on, but this song is already English
    await settle()
    assert t.asked == []


async def test_stale_translation_dropped(ctl, monkeypatch):
    gate = asyncio.Event()
    slow = FakeTranslator(["old", "", "old"], gate=gate)
    monkeypatch.setattr(ctl, "_translator", lambda: slow)
    ctl.toggleLyricsTranslate()
    await lyrics_for(ctl, PUNJABI)
    await lyrics_for(ctl, ENGLISH, uri="x://2")   # next song before the translation came back
    gate.set()
    await settle()
    assert all(ln["sub"] == "" for ln in ctl.lyricLines)


def test_translate_service_cycles_and_saves(ctl):
    from couchside.core.settings import load_settings
    assert ctl.translateService == "google"
    ctl.cycleTranslateService()
    assert ctl.translateService == "deepl"
    ctl.cycleTranslateService()
    assert ctl.translateService == "libretranslate"
    assert load_settings().translate_service == "libretranslate"
    ctl.setLibretranslateUrl(" http://pi:5000 ")
    assert ctl.libretranslateUrl == "http://pi:5000"


def test_deepl_key_saved_privately(ctl):
    from couchside.core.settings import load_secret
    assert not ctl.hasDeeplKey
    ctl.saveDeeplKey("abc:fx")
    assert ctl.hasDeeplKey and load_secret("deepl_key") == "abc:fx"


# --- Phase 5: guest mode ---------------------------------------------------------------

class FakeGuestServer:
    def __init__(self, *a, **k):
        self.started = self.stopped = 0
        self.notified = 0

    async def start(self):
        self.started += 1

    async def stop(self):
        self.stopped += 1

    def notify_changed(self):
        self.notified += 1


@pytest.fixture
def guest_ctl(ctl, monkeypatch):
    fake = FakeGuestServer()
    monkeypatch.setattr(ctl, "_make_guest_server", lambda: fake)
    calls = []

    def fake_lan_ip(probe=""):
        calls.append(probe)
        return "192.0.2.153"
    monkeypatch.setattr("couchside.ui.controller.lan_ip", fake_lan_ip)
    ctl._fake_server = fake
    ctl._lan_calls = calls
    return ctl


async def settle_long():
    """Let background work finish: the guest link and QR are built on a worker thread,
    which can take well over 0.2 s on a busy CI runner. Waits for pending tasks (max 5 s)."""
    for _ in range(100):
        await asyncio.sleep(0.002)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 5
    me = asyncio.current_task()
    while loop.time() < deadline and any(t is not me and not t.done() for t in asyncio.all_tasks()):
        await asyncio.sleep(0.01)


async def test_guest_mode_starts_server_and_rotates_link(guest_ctl):
    ctl = guest_ctl
    assert not ctl.guestMode and ctl.guestUrl == ""
    ctl.toggleGuestMode()
    await settle_long()
    assert ctl.guestMode and ctl._fake_server.started == 1
    first = ctl.guestUrl
    assert first.startswith("http://192.0.2.153:8780/g/") and first.endswith("/")
    ctl.toggleGuestMode()
    await settle_long()
    assert not ctl.guestMode and ctl._fake_server.stopped == 1 and ctl.guestUrl == ""
    ctl.toggleGuestMode()
    await settle_long()
    assert ctl.guestUrl != first  # new link every time


async def test_guest_port_is_a_setting_and_moves_a_running_server(guest_ctl):
    """8765 is Bigscreen Bridge's port: the guest page has its own (8780), and it can be
    changed in Settings; changing it while guests are in moves the server and the QR."""
    ctl = guest_ctl
    assert ctl.guestPort == 8780 and ctl._settings.guest_port == 8780
    ctl.toggleGuestMode()
    await settle_long()
    ctl.setGuestPort("8790")
    await settle_long()
    assert ctl.guestPort == 8790 and ctl._settings.guest_port == 8790
    assert ctl._fake_server.stopped == 1 and ctl._fake_server.started == 2   # moved
    assert ctl.guestUrl.startswith("http://192.0.2.153:8790/g/") and ctl.guestMode


@pytest.mark.parametrize("bad", ["80", "70000", "abc", "", "8937"])
def test_guest_port_rejects_ports_it_cant_use(ctl, bad):
    ctl.setGuestPort(bad)      # 8937 is this TV's Sendspin
    assert ctl.guestPort == 8780 and ctl.toast != ""


async def test_guest_url_uses_public_url(guest_ctl):
    ctl = guest_ctl
    ctl.setGuestPublicUrl(" https://party.example.com/ ")
    ctl.toggleGuestMode()
    await settle_long()
    assert ctl.guestUrl.startswith("https://party.example.com/g/")


async def test_qr_rows_encode_the_link(guest_ctl):
    ctl = guest_ctl
    ctl.toggleGuestMode()
    await settle_long()
    rows = ctl.qrRows
    assert len(rows) >= 21 and all(len(r) == len(rows) for r in rows)
    assert rows[0].startswith("1111111")  # finder pattern
    assert set("".join(rows)) <= {"0", "1"}


async def test_guest_rules_cycle_save_and_apply_live(guest_ctl):
    from couchside.core.settings import load_settings
    ctl = guest_ctl
    ctl.toggleGuestMode()
    await settle_long()
    before = ctl.guestSkips
    ctl.cycleGuestSkips()
    assert ctl.guestSkips != before
    assert load_settings().guest_skips == ctl.guestSkips
    assert ctl._guest_session.rules.skips == ctl.guestSkips
    for slot, prop in (("cycleGuestBoosts", "guestBoosts"), ("cycleGuestMaxWaiting", "guestMaxWaiting"),
                       ("cycleGuestCooldown", "guestCooldown")):
        old = getattr(ctl, prop)
        getattr(ctl, slot)()
        assert getattr(ctl, prop) != old


async def test_credits_on_queue_rows_and_now_playing(guest_ctl, monkeypatch):
    ctl = guest_ctl
    wire(ctl)
    ctl.toggleGuestMode()
    await settle_long()
    g = ctl._guest_session.join("device-abcdef12", "Sam")
    ctl._guest_session.note_added(g, "a", now=0)

    async def fake_load(client, queue_id, current):
        return [QueueRow("a", "Song", "Artist", None, 200, True),
                QueueRow("b", "Other", "X", None, 100, False)]
    monkeypatch.setattr("couchside.ui.controller.queue.load_queue", fake_load)
    monkeypatch.setattr(ctl, "_current_item_id", lambda qid: "a")
    ctl.loadQueue()
    await settle()
    assert [r["addedBy"] for r in ctl.queueRows] == ["Sam", ""]
    assert ctl.nowPlayingCredit == "Sam"


async def test_guests_notified_on_queue_changes(guest_ctl, monkeypatch):
    ctl = guest_ctl
    wire(ctl)
    ctl.toggleGuestMode()
    await settle_long()
    ctl._on_event(NS(event=NS(value="queue_items_updated"), object_id="tv"))
    assert ctl._fake_server.notified >= 1


async def test_qr_link_worked_out_once_per_session(guest_ctl):
    ctl = guest_ctl
    ctl.toggleGuestMode()
    await settle_long()
    for _ in range(5):
        _ = (ctl.guestUrl, ctl.qrRows)   # the screen reads both
        ctl.guestChanged.emit()          # joins, adds, song changes
    assert len(ctl._lan_calls) == 1
    ctl.toggleGuestMode()
    await settle_long()
    ctl.toggleGuestMode()                # new session: worked out again
    await settle_long()
    assert len(ctl._lan_calls) == 2


# --- Phase 6: admin access ---------------------------------------------------------------

async def guests_on(ctl):
    ctl.toggleGuestMode()
    await settle_long()
    s = ctl._guest_session
    return s, s.join("device-aaaaaaaa", "Ana"), s.join("device-bbbbbbbb", "Ben")


async def test_guest_rows_for_the_tv(guest_ctl):
    ctl = guest_ctl
    assert ctl.guestRows == []
    s, ana, ben = await guests_on(ctl)
    ben.skips_used = 1
    rows = ctl.guestRows
    got = [(r["id"], r["name"], r["admin"]) for r in rows]
    assert got == [(ana.public_id, "Ana", False), (ben.public_id, "Ben", False)]
    assert rows[1]["skipsLeft"] == s.rules.skips - 1
    assert "device" not in repr(rows)


async def test_guest_actions_from_the_tv(guest_ctl):
    ctl = guest_ctl
    s, ana, ben = await guests_on(ctl)
    seen = []
    ctl.guestChanged.connect(lambda: seen.append(1))
    ctl.guestAction(ana.public_id, "promote")
    assert ana.admin and "Ana" in ctl.toast
    ctl.guestAction(ana.public_id, "revoke")
    assert not ana.admin
    ben.skips_used = 2
    ctl.guestAction(ben.public_id, "reset")
    assert ben.skips_used == 0
    ctl.guestAction(ben.public_id, "remove")
    assert "device-bbbbbbbb" not in s.guests
    ctl.guestAction("gone", "promote")  # a guest who left: no crash
    assert seen and ctl._fake_server.notified >= 4


async def test_admin_code_shown_and_cancelled(guest_ctl):
    ctl = guest_ctl
    assert ctl.adminCode == ""
    ctl.showAdminCode()  # guest mode off: nothing
    assert ctl.adminCode == ""
    s, _ana, _ = await guests_on(ctl)
    ctl.showAdminCode()
    code = ctl.adminCode
    assert len(code) == 6 and s.admin_code == code
    ctl.closeAdminCode()
    assert ctl.adminCode == "" and s.admin_code is None


async def test_admin_code_used_closes_it_with_a_toast(guest_ctl):
    ctl = guest_ctl
    s, ana, _ = await guests_on(ctl)
    ctl.showAdminCode()
    s.redeem_code(ana, ctl.adminCode, now=__import__("time").time())
    ctl._on_admin_event("admin", "Ana")
    assert ctl.adminCode == "" and "Ana is now an admin" in ctl.toast
    ctl.showAdminCode()
    ctl._on_admin_event("code_cancelled", "")
    assert "cancelled" in ctl.toast


async def test_admin_code_expires(guest_ctl, monkeypatch):
    ctl = guest_ctl
    await guests_on(ctl)
    ctl.showAdminCode()
    s = ctl._guest_session
    s.code_expires = 0  # long gone
    assert ctl.adminCode == ""


async def test_admin_host_reflects_the_tv(guest_ctl, monkeypatch):
    ctl = guest_ctl
    wire(ctl)
    host = ctl._admin_host()
    assert host.volume() == 40 and host.shuffle() is True
    calls = []

    async def fake_cmd(name, value):
        calls.append((name, value))
    monkeypatch.setattr(ctl.playback, "_queue_command", fake_cmd)
    await host.set_shuffle(True)   # already on: nothing to do
    await host.set_shuffle(False)
    assert calls == [("shuffle", False)]
    ctl.conn.client = None
    assert ctl._admin_host() is None


# --- Phase 7: Sendspin settings, versions and updates ------------------------------------

def test_sendspin_settings_cycle_and_save(ctl, tmp_path):
    from couchside.core.settings import load_settings
    assert ctl.sendspinDelay == 0
    ctl.cycleSendspinDelay()
    assert ctl.sendspinDelay == 25
    ctl.setPlayerName("  Den TV  ")
    ctl.setPlayerName("   ")  # ignored
    saved = load_settings()
    assert saved.player_name == "Den TV" and ctl.playerName == "Den TV"
    assert saved.sendspin_delay_ms == 25 and saved.sendspin_audio_device is None


SINKS_JSON = '[{"name":"hdmi","description":"HDMI Surround"}]'
SOURCES_JSON = ('[{"name":"mic","description":"USB Mic"},'
                '{"name":"hdmi.monitor","description":"Monitor of HDMI Surround"}]')


async def load_devices(ctl, monkeypatch, sinks=SINKS_JSON, sources=SOURCES_JSON, direct=("HDMI 1 (hw:0,7)",)):
    async def fake_list():
        return list(direct)

    async def fake_pactl(kind):
        return {"sinks": sinks, "sources": sources}[kind]
    monkeypatch.setattr(ctl, "_list_audio_devices", fake_list)
    monkeypatch.setattr(ctl, "_pactl", fake_pactl)
    ctl.loadAudioDevices()
    await settle()


async def test_audio_outputs_listed_and_chosen(ctl, monkeypatch):
    from couchside.core.settings import load_settings
    ctl._pulse = FakePulse()
    assert ctl.audioOutputs == [{"id": "", "label": "Default", "section": "", "current": True}]
    assert ctl.audioOutputLabel == "Default"
    await load_devices(ctl, monkeypatch)
    assert [(o["id"], o["label"], o["section"]) for o in ctl.audioOutputs] == [
        ("", "Default", ""), ("sink:hdmi", "HDMI Surround", "Outputs"),
        ("HDMI 1 (hw:0,7)", "HDMI 1 (hw:0,7)", "Direct (visualizer can't listen)")]
    ctl.setAudioOutput("sink:hdmi")
    assert load_settings().sendspin_audio_device == "sink:hdmi"
    assert ctl.audioOutputLabel == "HDMI Surround"
    assert [o["current"] for o in ctl.audioOutputs] == [False, True, False]
    assert ctl._pulse.sources[-1] == "hdmi.monitor"     # the visualizer follows the output
    ctl.setAudioOutput("")
    assert load_settings().sendspin_audio_device is None and ctl._pulse.sources[-1] == "@DEFAULT_MONITOR@"


async def test_beat_source_listed_and_chosen(ctl, monkeypatch):
    from couchside.core.settings import load_settings
    ctl._pulse = FakePulse()
    assert ctl.beatSources == [{"id": "", "label": "What this TV is playing", "section": "", "current": True}]
    assert ctl.beatSourceLabel == "What this TV is playing"
    await load_devices(ctl, monkeypatch)
    assert [(o["id"], o["section"]) for o in ctl.beatSources] == [
        ("", ""), ("hdmi.monitor", "Outputs"), ("mic", "Inputs")]
    ctl.setBeatSource("mic")
    assert load_settings().visualizer_source == "mic" and ctl._pulse.sources[-1] == "mic"
    assert ctl.beatSourceLabel == "USB Mic"
    ctl.setBeatSource("")
    assert load_settings().visualizer_source is None and ctl._pulse.sources[-1] == "@DEFAULT_MONITOR@"


async def test_a_beat_source_that_is_gone_falls_back_and_says_so(ctl, monkeypatch):
    ctl._pulse = FakePulse()
    ctl._settings.visualizer_source = "old-mic"
    ctl._settings.sendspin_audio_device = "sink:hdmi"
    await load_devices(ctl, monkeypatch)
    assert ctl._pulse.sources[-1] == "hdmi.monitor"
    assert "isn't connected" in ctl.toast
    assert ctl.beatSources[-1] == {"id": "old-mic", "label": "old-mic (not connected)",
                                   "section": "", "current": True}


async def test_no_pactl_still_gives_both_lists(ctl, monkeypatch):
    ctl._pulse = FakePulse()
    ctl._settings.visualizer_source = "mic"
    await load_devices(ctl, monkeypatch, sinks="", sources="")
    assert [o["id"] for o in ctl.audioOutputs] == ["", "HDMI 1 (hw:0,7)"]
    assert [o["id"] for o in ctl.beatSources] == ["", "mic"]
    assert ctl._pulse.sources[-1] == "mic" and ctl.toast == ""   # unknown list: trust the setting


def test_accent_colours(ctl):
    from couchside.core.settings import load_settings
    assert (ctl.accent1, ctl.accent2) == ("#00e0c6", "#ff3da6")
    assert [a["id"] for a in ctl.accents] == ["teal-pink", "sky-coral", "violet", "gold-green"]
    ctl.setAccent("violet")
    assert (ctl.accent1, ctl.accent2) == ("#7c5cff", "#b14dff") and load_settings().accent == "violet"
    assert [a["current"] for a in ctl.accents] == [False, False, True, False]
    ctl.setAccent("x")
    assert ctl.accent1 == "#7c5cff"


def test_an_unknown_saved_accent_shows_the_default(ctl):
    ctl._settings.accent = "nope"
    assert (ctl.accent1, ctl.accent2) == ("#00e0c6", "#ff3da6")


async def test_sendspin_version_text(ctl, monkeypatch):
    import couchside.ui.controller as c
    monkeypatch.setattr(c.updates, "bundled_sendspin_version", lambda: "9.1.0")

    async def latest(_http):
        return "9.2.0"
    monkeypatch.setattr(c.updates, "latest_sendspin_version", latest)
    assert "9.1.0" in ctl.sendspinVersionText
    await ctl.check_sendspin_version()
    assert ctl.sendspinVersionText == "9.1.0 · 9.2.0 available"

    async def none(_http):
        return None
    monkeypatch.setattr(c.updates, "latest_sendspin_version", none)
    await ctl.check_sendspin_version()
    assert ctl.sendspinVersionText == "9.1.0 · couldn't check for a newer one"

    async def same(_http):
        return "9.1.0"
    monkeypatch.setattr(c.updates, "latest_sendspin_version", same)
    await ctl.check_sendspin_version()
    assert ctl.sendspinVersionText == "9.1.0 · up to date"


class FakeUpdater:
    """Stands in for PortalUpdater (core/flatpak_portal.py).

    `replies` are what the portal's update monitor signals after an Update call, in order and
    after the call has returned, as PortalUpdater hands them on: a Progress for its Progress
    signal, a dict for UpdateAvailable. With nothing newer in the repo the portal answers with
    a single Progress whose status is 1, which PortalUpdater reads as Progress("empty", 0, "")
    (NOTHING_NEW). No replies at all is a portal that never answers. `fail` makes the Update
    call itself fail, as an error reply does (PortalUpdater raises RuntimeError)."""

    def __init__(self, ok=True, replies=(), fail=""):
        self.ok, self.spawned, self.updates = ok, [], 0
        self.replies, self.fail = list(replies), fail

    async def start(self, on_available, on_progress):
        self.on_available, self.on_progress = on_available, on_progress
        return self.ok

    def _signal(self, reply):
        if isinstance(reply, dict):
            self.on_available(reply)
        else:
            self.on_progress(reply)

    async def update(self):
        self.updates += 1
        if self.fail:
            raise RuntimeError(f"Update: {self.fail}")
        loop = asyncio.get_running_loop()
        for reply in self.replies:
            loop.call_soon(self._signal, reply)
        return True

    async def spawn_latest(self, argv, env=None):
        self.spawned.append(argv)
        return 1


async def test_update_unavailable_outside_a_published_install(ctl):
    up = FakeUpdater(ok=False)
    await ctl.start_update_monitor(up)
    assert ctl.updateState == "unavailable" and "published" in ctl.updateText
    ctl.installUpdate()  # nothing to install: no crash
    await settle()
    assert up.updates == 0


async def test_update_flow_restarts_sendspin_and_the_app(ctl, monkeypatch):
    import couchside.ui.controller as c
    from couchside.core.flatpak_portal import Progress
    up = FakeUpdater()
    await ctl.start_update_monitor(up)
    assert ctl.updateState == "current"
    up.on_available({"remote-commit": "new"})
    assert ctl.updateState == "available" and "Update available" in ctl.updateText
    exits, quits = [], []
    monkeypatch.setattr(c, "request_exit", lambda: exits.append(1))

    async def freed(timeout):
        return True
    monkeypatch.setattr(ctl, "_wait_sendspin_stopped", freed)
    monkeypatch.setattr(ctl, "_quit_app", lambda: quits.append(1))
    ctl.installUpdate()
    await settle()
    assert up.updates == 1 and ctl.updateState == "updating"
    up.on_progress(Progress("running", 40, ""))
    assert "40" in ctl.updateText
    up.on_progress(Progress("done", 100, ""))
    for _ in range(20):
        await settle()
    assert exits == [1]
    assert up.spawned == [["couchside-sendspin"], ["couchside"]]
    assert quits == [1] and ctl.updateState == "restarting"


async def test_failed_update_keeps_running_and_says_why(ctl):
    from couchside.core.flatpak_portal import Progress
    up = FakeUpdater()
    await ctl.start_update_monitor(up)
    up.on_available({})
    ctl.installUpdate()
    await settle()
    up.on_progress(Progress("failed", 0, "No space left"))
    assert ctl.updateState == "available" and "No space left" in ctl.toast


async def test_published_release_offers_the_update_at_once(ctl, monkeypatch):
    import couchside.ui.controller as c
    monkeypatch.setattr(c.updates, "build_info", lambda: {"version": "0.7.2", "commit": "", "feed": "https://f/latest.json"})

    async def newer(_http, feed):
        return "0.7.3"
    monkeypatch.setattr(c.updates, "latest_app_version", newer)
    up = FakeUpdater()
    await ctl.start_update_monitor(up)
    await ctl.check_app_version()
    assert ctl.updateState == "available"


async def test_feed_ignored_without_the_portal_or_when_current(ctl, monkeypatch):
    import couchside.ui.controller as c
    monkeypatch.setattr(c.updates, "build_info", lambda: {"version": "0.7.3", "commit": "", "feed": "https://f/latest.json"})

    async def same(_http, feed):
        return "0.7.3"
    monkeypatch.setattr(c.updates, "latest_app_version", same)
    await ctl.start_update_monitor(FakeUpdater())
    await ctl.check_app_version()
    assert ctl.updateState == "current"
    await ctl.start_update_monitor(FakeUpdater(ok=False))
    await ctl.check_app_version()
    assert ctl.updateState == "unavailable"


async def test_failed_relaunch_starts_the_speaker_again(ctl, monkeypatch):
    import couchside.ui.controller as c
    from couchside.core.flatpak_portal import Progress
    up = FakeUpdater()

    async def broken(argv, env=None):
        raise RuntimeError("portal said no")
    up.spawn_latest = broken
    await ctl.start_update_monitor(up)
    up.on_available({})
    monkeypatch.setattr(c, "request_exit", lambda: None)

    async def freed(timeout):
        return True
    monkeypatch.setattr(ctl, "_wait_sendspin_stopped", freed)
    started, quits = [], []
    monkeypatch.setattr(ctl, "_start_local_sendspin", lambda: started.append(1))
    monkeypatch.setattr(ctl, "_quit_app", lambda: quits.append(1))
    ctl.installUpdate()
    await settle()
    up.on_progress(Progress("done", 100, ""))
    for _ in range(20):
        await settle()
    assert started == [1] and quits == [] and "restart Couchside" in ctl.toast


async def test_nothing_to_install_does_not_restart(ctl, monkeypatch):
    from couchside.core.flatpak_portal import Progress
    up = FakeUpdater()
    await ctl.start_update_monitor(up)
    ctl._update_state = "available"  # offered by the release feed; the repo isn't there yet
    restarts = []

    async def restart():
        restarts.append(1)
    monkeypatch.setattr(ctl, "_restart_into_update", restart)
    ctl.installUpdate()
    await settle()
    up.on_progress(Progress("empty", 0, ""))
    await settle()
    assert restarts == [] and ctl.updateState == "current" and "few minutes" in ctl.toast


async def test_already_installed_update_restarts_into_it(ctl, monkeypatch):
    from couchside.core.flatpak_portal import Progress
    up = FakeUpdater()
    await ctl.start_update_monitor(up)
    up.on_available({"running-commit": "old", "local-commit": "new", "remote-commit": "new"})
    restarts = []

    async def restart():
        restarts.append(1)
    monkeypatch.setattr(ctl, "_restart_into_update", restart)
    ctl.installUpdate()
    await settle()
    up.on_progress(Progress("empty", 0, ""))
    await settle()
    assert restarts == [1]


# --- forcing an update from Settings ----------------------------------------------------------
def _nothing_new():
    from couchside.core.flatpak_portal import Progress
    return Progress("empty", 0, "")


@pytest.fixture
def forced(ctl, monkeypatch):
    """The controller with a feed that says this build is the newest (change `feed["latest"]`)
    and a Sendspin check that counts its calls; restarts are recorded, not done."""
    import couchside.ui.controller as c
    feed = {"latest": "0.7.3", "reads": 0, "sendspin": 0, "restarts": 0}
    monkeypatch.setattr(c.updates, "build_info", lambda: {"version": "0.7.3", "commit": "", "feed": "https://f/latest.json"})

    async def latest(_http, url):
        feed["reads"] += 1
        return feed["latest"]
    monkeypatch.setattr(c.updates, "latest_app_version", latest)

    async def sendspin():
        feed["sendspin"] += 1
    monkeypatch.setattr(ctl, "check_sendspin_version", sendspin)

    async def restart():
        feed["restarts"] += 1
    monkeypatch.setattr(ctl, "_restart_into_update", restart)
    return feed


async def test_up_to_date_offers_a_check(ctl):
    await ctl.start_update_monitor(FakeUpdater())
    assert ctl.updateState == "current"
    assert ctl.updateText == "Up to date — OK to check again and install"


async def test_forced_check_with_nothing_newer_says_so(ctl, forced):
    up = FakeUpdater(replies=[_nothing_new()])
    await ctl.start_update_monitor(up)
    seen = []
    ctl.updateChanged.connect(lambda: seen.append(ctl.updateState))
    ctl.forceUpdate()
    assert ctl.updateState == "checking" and ctl.updateText == "Checking…"
    await settle()
    assert up.updates == 1 and forced["reads"] == 1 and forced["sendspin"] == 1
    assert ctl.updateState == "current" and ctl.toast == "Couchside is already up to date"
    assert forced["restarts"] == 0 and seen[0] == "checking"


async def test_forced_check_asks_flatpak_even_when_nothing_says_there_is_an_update(ctl, forced):
    up = FakeUpdater(replies=[])
    await ctl.start_update_monitor(up)
    ctl.forceUpdate()
    await settle()
    assert up.updates == 1 and ctl.updateState == "checking"


async def test_forced_check_says_the_server_is_behind_when_the_feed_is_ahead(ctl, forced):
    forced["latest"] = "0.7.4"
    up = FakeUpdater(replies=[_nothing_new()])
    await ctl.start_update_monitor(up)
    ctl.forceUpdate()
    await settle()
    assert up.updates == 1 and ctl.updateState == "current"
    assert ctl.toast == "The update isn't on the server yet — try again in a few minutes"


async def test_forced_check_installs_and_restarts(ctl, forced):
    from couchside.core.flatpak_portal import Progress
    up = FakeUpdater(replies=[Progress("running", 30, "")])
    await ctl.start_update_monitor(up)
    ctl.forceUpdate()
    await settle()
    assert ctl.updateState == "updating" and ctl.updateText == "Updating… 30%"
    up.on_progress(Progress("running", 70, ""))
    assert ctl.updateText == "Updating… 70%"
    up.on_progress(Progress("done", 100, ""))
    await settle()
    assert ctl.updateState == "restarting" and forced["restarts"] == 1


async def test_forced_check_restarts_into_a_newer_build_already_installed(ctl, forced):
    # the monitor's own check reports the build on disk while ours runs, then Update finds
    # nothing to pull
    up = FakeUpdater(replies=[{"running-commit": "old", "local-commit": "new", "remote-commit": "new"},
                              _nothing_new()])
    await ctl.start_update_monitor(up)
    ctl.forceUpdate()
    await settle()
    assert ctl.updateState == "restarting" and forced["restarts"] == 1


async def test_forced_check_that_fails_goes_back_to_up_to_date(ctl, forced):
    from couchside.core.flatpak_portal import Progress
    up = FakeUpdater(replies=[Progress("running", 10, ""), Progress("failed", 0, "No space left")])
    await ctl.start_update_monitor(up)
    ctl.forceUpdate()
    await settle()
    assert ctl.updateState == "current" and ctl.toast == "The update didn't install: No space left"
    assert forced["restarts"] == 0


async def test_forced_check_that_cannot_start_goes_back_to_up_to_date(ctl, forced):
    up = FakeUpdater(fail="org.freedesktop.DBus.Error.Failed")
    await ctl.start_update_monitor(up)
    ctl.forceUpdate()
    await settle()
    assert up.updates == 1 and ctl.updateState == "current"
    assert ctl.toast == "The update didn't start — try again later"


async def test_forced_check_that_never_answers_gives_up(ctl, forced, monkeypatch):
    import couchside.ui.controller as c
    monkeypatch.setattr(c, "FORCE_CHECK_TIMEOUT", 0.2)
    up = FakeUpdater(replies=[])
    await ctl.start_update_monitor(up)
    ctl.forceUpdate()
    await asyncio.sleep(0.1)
    assert ctl.updateState == "checking"
    await asyncio.sleep(0.3)
    assert ctl.updateState == "current"
    assert ctl.toast == "The update check didn't answer — try again later"
    up.on_progress(_nothing_new())          # a late answer changes nothing
    await settle()
    assert ctl.updateState == "current" and ctl.toast == "The update check didn't answer — try again later"


async def test_forced_check_given_up_on_while_reading_the_feed_does_not_ask_flatpak(ctl, forced, monkeypatch):
    import couchside.ui.controller as c
    monkeypatch.setattr(c, "FORCE_CHECK_TIMEOUT", 0.1)

    async def slow(_http, url):
        await asyncio.sleep(0.3)
        return "0.7.3"
    monkeypatch.setattr(c.updates, "latest_app_version", slow)
    up = FakeUpdater(replies=[_nothing_new()])
    await ctl.start_update_monitor(up)
    ctl.forceUpdate()
    await asyncio.sleep(0.2)
    assert ctl.updateState == "current"
    assert ctl.toast == "The update check didn't answer — try again later"
    await asyncio.sleep(0.3)                 # the feed answers after the check was given up on
    assert up.updates == 0
    assert ctl.updateState == "current" and ctl.toast == "The update check didn't answer — try again later"


async def test_forced_check_that_answers_is_not_timed_out(ctl, forced, monkeypatch):
    import couchside.ui.controller as c
    from couchside.core.flatpak_portal import Progress
    monkeypatch.setattr(c, "FORCE_CHECK_TIMEOUT", 0.2)
    up = FakeUpdater(replies=[Progress("running", 5, "")])
    await ctl.start_update_monitor(up)
    ctl.forceUpdate()
    await asyncio.sleep(0.4)                 # a slow download is still an update
    assert ctl.updateState == "updating" and ctl.toast == ""


async def test_ok_while_checking_or_updating_starts_nothing(ctl, forced):
    from couchside.core.flatpak_portal import Progress
    up = FakeUpdater(replies=[])
    await ctl.start_update_monitor(up)
    ctl.forceUpdate()
    ctl.forceUpdate()
    ctl.installUpdate()
    await settle()
    assert up.updates == 1 and ctl.updateState == "checking"
    up.on_progress(Progress("running", 20, ""))
    ctl.forceUpdate()
    ctl.installUpdate()
    await settle()
    assert up.updates == 1 and ctl.updateState == "updating"
    assert forced["reads"] == 1 and forced["sendspin"] == 1


async def test_the_monitor_and_the_feed_do_not_interrupt_a_forced_check(ctl, forced):
    forced["latest"] = "0.7.4"
    up = FakeUpdater(replies=[])
    await ctl.start_update_monitor(up)
    ctl.forceUpdate()
    await settle()
    up.on_available({"remote-commit": "new"})
    await ctl.check_app_version()
    assert ctl.updateState == "checking"


async def test_force_only_when_up_to_date(ctl, forced):
    up = FakeUpdater(ok=False)
    await ctl.start_update_monitor(up)
    ctl.forceUpdate()                       # not from the published repo: nothing to ask
    await settle()
    assert up.updates == 0 and ctl.updateState == "unavailable" and "published" in ctl.updateText
    up = FakeUpdater()
    await ctl.start_update_monitor(up)
    up.on_available({"remote-commit": "new"})
    ctl.forceUpdate()                       # available: OK installs, through installUpdate
    await settle()
    assert up.updates == 0 and ctl.updateState == "available"
    assert ctl.updateText == "Update available — OK to install and restart"


async def test_a_forced_check_can_run_again_after_it_ends(ctl, forced):
    up = FakeUpdater(replies=[_nothing_new()])
    await ctl.start_update_monitor(up)
    ctl.forceUpdate()
    await settle()
    ctl.forceUpdate()
    await settle()
    assert up.updates == 2 and ctl.updateState == "current"


async def test_an_ordinary_update_still_goes_back_to_available_on_failure(ctl, forced):
    from couchside.core.flatpak_portal import Progress
    up = FakeUpdater(replies=[Progress("failed", 0, "boom")])
    await ctl.start_update_monitor(up)
    up.on_available({"remote-commit": "new"})
    ctl.installUpdate()
    await settle()
    assert ctl.updateState == "available" and forced["reads"] == 0 and forced["sendspin"] == 0


# --- Phase 8: visualizer and party mode ---------------------------------------------------

class FakePulse:
    def __init__(self):
        self.running, self.starts, self.stops = False, 0, 0
        self.level, self.beats = 0.0, 0
        self.bars = [0.0] * 64
        self.sources = []

    def set_source(self, source):
        self.sources.append(source)

    def start(self):
        self.starts += 1
        self.running = True
        return True

    def stop(self):
        self.stops += 1
        self.running = False
        self.level = 0.0

    def healthy(self):
        return True


@pytest.fixture
def pulse_ctl(ctl):
    ctl._pulse = FakePulse()
    return ctl


async def test_listens_only_while_shown_and_playing(pulse_ctl):
    from dataclasses import replace
    ctl = pulse_ctl
    assert ctl.visualizerEnabled is True and not ctl._pulse.running
    ctl.pulseVisible = True                 # Now Playing on screen, music playing
    assert ctl._pulse.running
    ctl.playback.now_playing = replace(ctl.playback.now_playing, state="paused")
    ctl._on_update()
    assert not ctl._pulse.running           # paused: nothing to hear
    ctl.playback.now_playing = replace(ctl.playback.now_playing, state="playing")
    ctl._on_update()
    assert ctl._pulse.running
    ctl.pulseVisible = False                # another page or app in front
    assert not ctl._pulse.running


def test_visualizer_off_stops_the_pulse_but_the_visualizer_screen_still_listens(pulse_ctl, tmp_path):
    from couchside.core.settings import load_settings
    ctl = pulse_ctl
    ctl.pulseVisible = True
    ctl.visualizerEnabled = False
    assert not ctl._pulse.running and load_settings().visualizer_enabled is False
    ctl.vizVisible = True
    assert ctl._pulse.running and ctl._pulse_timer.interval() == 33
    ctl.vizVisible = False
    assert not ctl._pulse.running and ctl._pulse_timer.interval() == 50


def test_spectrum_rests_at_zero_and_follows_the_audio(pulse_ctl):
    ctl = pulse_ctl
    ctl.playback.now_playing = None
    ctl.vizVisible = True
    assert ctl.spectrum == [0.0] * 64 and not ctl._pulse.running   # nothing playing
    assert ctl.vizBeat == 0.0 and ctl.vizEnergy == 0.0


def test_spectrum_updates_only_on_the_visualizer_screen(pulse_ctl):
    ctl = pulse_ctl
    seen = []
    ctl.spectrumChanged.connect(lambda: seen.append(1))
    ctl.pulseVisible = True
    ctl._pulse.bars = [0.5] * 64
    ctl._pulse.level, ctl._pulse.beats = 0.4, 1
    ctl._poll_pulse()
    assert seen == []                       # Now Playing: only the stepped pulse
    ctl.vizVisible = True
    ctl._pulse.beats = 2
    ctl._poll_pulse()
    assert seen and ctl.spectrum == [0.5] * 64
    assert ctl.vizBeat == 1.0 and ctl.vizEnergy == 0.4
    ctl._poll_pulse()
    assert ctl.vizBeat == 0.75              # falls between beats


def test_visualizer_intensity_and_mode(ctl):
    from couchside.core.settings import load_settings
    assert ctl.visualizerIntensity == 1.0 and ctl.visualizerMode == "radial"
    ctl.visualizerIntensity = 9
    assert ctl.visualizerIntensity == 2.4
    ctl.visualizerIntensity = 0.52
    assert ctl.visualizerIntensity == 0.5 and load_settings().visualizer_intensity == 0.5
    ctl.visualizerIntensity = -1
    assert ctl.visualizerIntensity == 0.0
    ctl.visualizerMode = "edge"
    assert ctl.visualizerMode == "edge" and load_settings().visualizer_mode == "edge"
    ctl.visualizerMode = "party"                 # Party is on Now Playing now, not a picture
    assert ctl.visualizerMode == "edge"
    ctl.visualizerMode = "nope"
    assert ctl.visualizerMode == "edge"
    ctl.visualizerMode = "off"                   # no picture: nothing behind the words
    assert ctl.visualizerMode == "off" and load_settings().visualizer_mode == "off"


def test_a_saved_party_mode_shows_edge_lights(ctl):
    ctl._settings.visualizer_mode = "party"      # saved before Party moved to Now Playing
    assert ctl.visualizerMode == "edge"


def test_an_unknown_saved_mode_shows_radial(ctl):
    ctl._settings.visualizer_mode = "nope"
    assert ctl.visualizerMode == "radial"


def test_pulse_swells_on_beats_and_settles(pulse_ctl):
    ctl = pulse_ctl
    ctl.pulseVisible = True
    seen, other = [], []
    ctl.levelChanged.connect(lambda: seen.append(ctl.audioPulse))
    ctl.pulseChanged.connect(lambda: other.append(1))
    ctl._pulse.level = 0.5
    ctl._poll_pulse()
    assert ctl.audioPulse == 0.3            # level alone, scaled
    ctl._pulse.beats = 1
    ctl._poll_pulse()
    assert ctl.audioPulse == 1.0            # a beat: full swell
    for _ in range(8):
        ctl._poll_pulse()
    assert ctl.audioPulse == 0.3            # decayed back to the level
    n = len(seen)
    ctl._pulse.level = 0.51                 # same 0.05 step: no signal, no redraw
    ctl._poll_pulse()
    assert len(seen) == n and other == []


def test_glow_settles_to_rest_when_listening_stops(pulse_ctl):
    ctl = pulse_ctl
    ctl.pulseVisible = True
    ctl._pulse.level, ctl._pulse.beats = 0.8, 1
    ctl._poll_pulse()
    assert ctl.audioPulse == 1.0
    ctl.pulseVisible = False      # e.g. paused right after a kick
    assert ctl.audioPulse == 0.0


def test_a_stream_that_died_is_reopened(pulse_ctl):
    ctl = pulse_ctl
    ctl.pulseVisible = True
    assert ctl._pulse.starts == 1
    ctl._pulse.healthy = lambda: False   # PipeWire restarted: no more callbacks
    ctl._poll_pulse()
    assert ctl._pulse.stops == 1 and ctl.audioPulse == 0.0
    ctl._pulse.healthy = lambda: True
    ctl._poll_pulse()                    # still wanted: listen again
    assert ctl._pulse.starts == 2 and ctl._pulse.running


def test_every_beat_turns_the_party_colour(pulse_ctl):
    ctl = pulse_ctl
    ctl.pulseVisible = True
    seen = []
    ctl.beatChanged.connect(lambda: seen.append(ctl.beatHue))
    start = ctl.beatHue
    ctl._poll_pulse()
    assert seen == []                       # no beat: the colour stays
    ctl._pulse.beats = 1
    ctl._poll_pulse()
    ctl._pulse.beats = 2
    ctl._poll_pulse()
    assert len(seen) == 2 and seen[0] != start and seen[1] != seen[0]
    assert all(0.0 <= h < 1.0 for h in seen)


def test_up_next_comes_from_the_queue(ctl):
    from dataclasses import replace
    assert ctl.nextTitle == "" and ctl.nextArtist == "" and ctl.nextArtUrl == ""
    ctl.playback.now_playing = replace(
        ctl.playback.now_playing, next_title="Maple Leaf Rag", next_artist="Scott Joplin",
        next_image_url="http://ma:8095/imageproxy/abc?size=512")
    assert ctl.nextTitle == "Maple Leaf Rag" and ctl.nextArtist == "Scott Joplin"
    assert ctl.nextArtUrl == "http://ma:8095/imageproxy/abc?size=256"


def test_party_lights_hold_each_beat_longer_than_the_glow(pulse_ctl):
    """Lights behind the TV smooth what they see: a flash that is gone in a tenth of a
    second never reaches them. The edge lights fall slowly after each beat."""
    ctl = pulse_ctl
    ctl.pulseVisible = True
    ctl._pulse.beats = 1
    ctl._poll_pulse()
    assert ctl.lightPulse == 1.0 and ctl.audioPulse == 1.0
    for _ in range(4):                      # 0.2 s later
        ctl._poll_pulse()
    assert ctl.audioPulse <= 0.1 and ctl.lightPulse >= 0.4
    for _ in range(40):
        ctl._poll_pulse()
    assert ctl.lightPulse == 0.0
    ctl._pulse.level, ctl._pulse.beats = 0.8, 2
    ctl._poll_pulse()
    ctl.pulseVisible = False                # listening stops: lights go dark at once
    assert ctl.lightPulse == 0.0


# --- faster search: the library answers first, repeats come from memory ----------------------

async def test_library_results_show_first_then_everything(ctl, monkeypatch):
    import asyncio
    wire(ctl)
    full = asyncio.Event()
    other = MediaCard(key="x://t/2", kind="track", title="Other", subtitle="", image_url=None, uri="x://t/2")

    async def fake_search(client, q, limit=12, library_only=False):
        if library_only:
            return SearchOutcome(rows=[("Tracks", [CARD])])
        await full.wait()                       # streaming services take seconds
        return SearchOutcome(rows=[("Tracks", [CARD, other])])
    monkeypatch.setattr("couchside.ui.controller.library.search", fake_search)
    ctl.search("love")
    await settle()
    assert len(ctl.libraryRows[0]["items"]) == 1 and ctl.libraryBusy   # library hits, still searching
    full.set()
    await settle()
    assert len(ctl.libraryRows[0]["items"]) == 2 and not ctl.libraryBusy


async def test_a_slow_or_failed_library_answer_never_replaces_the_full_one(ctl, monkeypatch):
    import asyncio
    wire(ctl)
    quick = asyncio.Event()

    async def fake_search(client, q, limit=12, library_only=False):
        if library_only:
            await quick.wait()
            return SearchOutcome(error="Search failed — check the connection")
        return SearchOutcome(rows=[("Tracks", [CARD])])
    monkeypatch.setattr("couchside.ui.controller.library.search", fake_search)
    ctl.search("love")
    await settle()
    quick.set()
    await settle()
    assert len(ctl.libraryRows) == 1 and ctl.libraryError == "" and not ctl.libraryBusy


async def test_the_same_search_again_is_answered_from_memory(ctl, monkeypatch):
    wire(ctl)
    calls = []

    async def fake_search(client, q, limit=12, library_only=False):
        calls.append((q, library_only))
        return SearchOutcome(rows=[("Tracks", [CARD])]) if q.strip().lower() == "love" else SearchOutcome()
    monkeypatch.setattr("couchside.ui.controller.library.search", fake_search)
    ctl.search("love")
    await settle()
    ctl.search("lovex")
    await settle()
    n = len(calls)
    ctl.search(" Love ")                        # back to the earlier words (e.g. after deleting a letter)
    assert len(ctl.libraryRows) == 1 and not ctl.libraryBusy   # at once, no waiting
    await settle()
    assert len(calls) == n


async def test_failed_searches_are_not_remembered(ctl, monkeypatch):
    wire(ctl)
    answers = [SearchOutcome(error="Search failed — check the connection"),
               SearchOutcome(rows=[("Tracks", [CARD])])]

    async def fake_search(client, q, limit=12, library_only=False):
        if library_only:
            return SearchOutcome()
        return answers.pop(0)
    monkeypatch.setattr("couchside.ui.controller.library.search", fake_search)
    ctl.search("love")
    await settle()
    assert ctl.libraryError != ""
    ctl.search("love")
    await settle()
    assert ctl.libraryError == "" and len(ctl.libraryRows) == 1


async def test_guest_link_waits_for_a_slow_worker_thread(guest_ctl, monkeypatch):
    """CI runners can take longer than a fixed wait to build the link (flaky before)."""
    import time

    def slow_lan_ip(probe=""):
        time.sleep(0.6)
        return "192.0.2.153"
    monkeypatch.setattr("couchside.ui.controller.lan_ip", slow_lan_ip)
    guest_ctl.toggleGuestMode()
    await settle_long()
    assert guest_ctl.guestUrl.startswith("http://192.0.2.153:8780/g/")


def test_edge_mode_and_visualizer_colours(ctl):
    from couchside.core.settings import load_settings
    ctl.visualizerMode = "edge"
    assert ctl.visualizerMode == "edge" and load_settings().visualizer_mode == "edge"
    assert ctl.visualizerColours == "accent"
    assert [c["id"] for c in ctl.visualizerColourChoices] == ["accent", "rainbow", "beat"]
    assert [c["current"] for c in ctl.visualizerColourChoices] == [True, False, False]
    seen = []
    ctl.pulseChanged.connect(lambda: seen.append(1))
    ctl.setVisualizerColours("rainbow")
    assert ctl.visualizerColours == "rainbow" and load_settings().visualizer_colours == "rainbow" and seen
    assert ctl.visualizerColoursLabel == "Rainbow"
    ctl.setVisualizerColours("nope")
    assert ctl.visualizerColours == "rainbow"
    ctl._settings.visualizer_colours = "junk"
    assert ctl.visualizerColours == "accent"


def test_lyrics_on_now_playing_are_remembered(ctl):
    from couchside.core.settings import load_settings
    seen = []
    ctl.lyricsChanged.connect(lambda: seen.append(1))
    assert ctl.lyricsShown is False and ctl.lyricsVisualizer is True
    ctl.lyricsShown = True
    assert ctl.lyricsShown is True and load_settings().lyrics_shown is True and seen
    ctl.lyricsVisualizer = False
    assert ctl.lyricsVisualizer is False and load_settings().lyrics_visualizer is False


def test_tempo_follows_the_beats(pulse_ctl):
    from couchside.core.beat import TempoTracker
    ctl = pulse_ctl
    clock = [100.0]
    ctl._clock = lambda: clock[0]
    ctl.vizVisible = True
    assert ctl.vizTempo == TempoTracker.RESTING
    for i in range(1, 7):                    # a beat every 0.4 s: 150 BPM
        clock[0] += 0.4
        ctl._pulse.beats = i
        ctl._poll_pulse()
    assert ctl.vizTempo == 150.0
    ctl.vizVisible = False                   # listening stops: the tempo starts again
    ctl.vizVisible = True
    assert ctl.vizTempo == TempoTracker.RESTING
    ctl.vizVisible = False                   # leave nothing ticking for the next test


def test_edge_lights_on_every_picture_is_remembered(ctl):
    from couchside.core.settings import load_settings
    seen = []
    ctl.pulseChanged.connect(lambda: seen.append(1))
    assert ctl.visualizerEdges is False
    ctl.visualizerEdges = True
    assert ctl.visualizerEdges is True and load_settings().visualizer_edges is True and seen


async def test_close_stops_the_visualizer_timer(pulse_ctl):
    ctl = pulse_ctl
    ctl.vizVisible = True
    assert ctl._pulse_timer.isActive()
    await ctl.close()
    assert not ctl._pulse_timer.isActive()


# --- something broke: the warning button and the Logs screen ----------------------------------

@pytest.fixture
def health_ctl(ctl, tmp_path):
    from couchside.core.connection import ConnState
    from couchside.sendspin.runner import build_id
    state = {"status": {"state": "running", "build": build_id()}, "running": True, "now": 1000.0,
             "starts": 0, "restarts": 0}
    ctl._sendspin_status = lambda: state["status"]
    ctl._sendspin_running = lambda: state["running"]
    ctl._clock = lambda: state["now"]
    ctl._start_local_sendspin = lambda: state.__setitem__("starts", state["starts"] + 1)

    async def restart():
        state["restarts"] += 1
    ctl._restart_sendspin = restart
    ctl.conn.state = ConnState.CONNECTED
    ctl.playback.local_player_found = True
    return ctl, state


async def test_a_crashing_speaker_shows_a_problem_at_once(health_ctl):
    ctl, state = health_ctl
    seen = []
    ctl.healthChanged.connect(lambda: seen.append(ctl.problem))
    ctl._check_health()
    assert ctl.problem == "" and ctl.problems == []
    state["status"] = {**state["status"], "state": "restarting", "exit_code": 1}
    ctl._check_health()
    assert ctl.problem == "This TV's speaker keeps stopping (exit code 1)" and seen
    state["status"] = {**state["status"], "state": "running"}
    ctl._check_health()
    assert ctl.problem == ""


async def test_an_outdated_supervisor_is_restarted_once(health_ctl):
    import asyncio
    ctl, state = health_ctl
    state["status"] = {"state": "running", "build": "old"}
    ctl._check_health()
    ctl._check_health()                       # still the old one: not asked twice in a row
    await asyncio.sleep(0)
    assert state["restarts"] == 1


async def test_a_stopped_speaker_is_started_and_reported_if_it_stays_down(health_ctl):
    ctl, state = health_ctl
    state["running"] = False
    ctl._check_health()
    assert state["starts"] == 1 and ctl.problem == ""     # give it a moment
    state["now"] += 10
    ctl._check_health()
    assert state["starts"] == 1                            # not again within 30 s
    state["now"] += 25
    ctl._check_health()
    assert state["starts"] == 2 and ctl.problem == "This TV's speaker isn't running"


async def test_a_held_speaker_is_described_and_never_lights_the_warning(health_ctl):
    ctl, state = health_ctl
    seen = []
    ctl.changed.connect(lambda: seen.append(ctl.speakerHeld))
    state["status"] = {**state["status"], "state": "held", "reason": "stremio"}
    ctl.playback.local_player_found = False             # MA lost the player: it's off
    ctl._check_health()
    assert ctl.speakerHeld is True and seen == [True]
    assert ctl.statusText == "This TV's speaker is off while a video app is in front"
    state["now"] += 60                                   # long after a problem would show
    ctl._check_health()
    assert ctl.problem == "" and ctl.problems == [] and state["starts"] == 0
    assert seen == [True]                                # told once
    state["status"] = {**state["status"], "state": "running", "reason": None}
    ctl.playback.local_player_found = True
    ctl._check_health()
    assert ctl.speakerHeld is False and seen == [True, False] and ctl.statusText == ""


async def test_no_warning_while_the_speaker_comes_back_after_a_video_app(health_ctl):
    ctl, state = health_ctl
    state["status"] = {**state["status"], "state": "held", "reason": "stremio"}
    ctl.playback.local_player_found = False
    ctl._check_health()
    state["status"] = {**state["status"], "state": "running", "reason": None}
    for _ in range(11):                                  # the video app closed: 55 s without it
        state["now"] += 5
        ctl._check_health()
        assert ctl.problem == "" and ctl.problems == []
    ctl.playback.local_player_found = True               # Music Assistant found it again
    state["now"] += 5
    ctl._check_health()
    assert ctl.problem == ""


async def test_a_speaker_still_missing_a_minute_after_a_video_app_is_a_problem(health_ctl):
    ctl, state = health_ctl
    state["status"] = {**state["status"], "state": "held", "reason": "stremio"}
    ctl.playback.local_player_found = False
    ctl._check_health()
    state["status"] = {**state["status"], "state": "running", "reason": None}
    ctl._check_health()
    state["now"] += 59
    ctl._check_health()
    assert ctl.problem == ""
    state["now"] += 2
    ctl._check_health()
    assert ctl.problem == "This TV's speaker isn't in Music Assistant"


async def test_a_speaker_missing_without_a_video_app_still_warns_after_15_seconds(health_ctl):
    ctl, state = health_ctl
    ctl.playback.local_player_found = False
    ctl._check_health()
    state["now"] += 16
    ctl._check_health()
    assert ctl.problem == "This TV's speaker isn't in Music Assistant"


async def test_restarting_a_held_speaker_keeps_it_held(health_ctl):
    import asyncio
    ctl, state = health_ctl
    state["status"] = {**state["status"], "state": "held", "reason": "stremio"}
    ctl._check_health()
    ctl.restartSpeaker()                                 # Logs → Restart this TV's speaker
    await asyncio.sleep(0)
    assert state["restarts"] == 1
    ctl._check_health()                                  # the new supervisor found the hold
    assert ctl.speakerHeld is True and ctl.problem == ""


def test_logs_show_the_sendspin_log_tail_and_the_apps_lines(ctl, tmp_path, monkeypatch):
    import logging

    from couchside.core import logbuffer
    path = tmp_path / "sendspin.log"
    path.write_text("".join(f"line {i}\n" for i in range(1000)))
    monkeypatch.setattr("couchside.ui.controller.log_path", lambda: path)
    logbuffer.install()
    logging.getLogger("couchside.test").warning("hello from the app")
    ctl.loadLogs()
    lines = ctl.sendspinLog.splitlines()
    assert lines[-1] == "line 999" and len(lines) == 300
    assert "hello from the app" in ctl.appLog
    path.unlink()
    ctl.loadLogs()
    assert ctl.sendspinLog == "(no Sendspin log yet)"


# --- crossfade (Music Assistant's settings, from Settings → This speaker) ---------------
async def test_crossfade_loads_and_changes_through_music_assistant(ctl, monkeypatch):
    from couchside.core.crossfade import Crossfade
    wire(ctl)
    monkeypatch.setattr(ctl, "_queue_id", lambda: "q")
    state = {"now": Crossfade(enabled=True, mode="global", server_mode="smart_crossfade", seconds=8)}
    calls = []

    async def fake_load(client, qid):
        return state["now"]

    async def fake_enabled(client, qid, on):
        calls.append(("enabled", qid, on))
        state["now"] = Crossfade(on, state["now"].mode, state["now"].server_mode, state["now"].seconds)
        return True

    async def fake_mode(client, qid, mode):
        calls.append(("mode", qid, mode))
        state["now"] = Crossfade(state["now"].enabled, mode, state["now"].server_mode, state["now"].seconds)
        return True

    async def fake_seconds(client, seconds):
        calls.append(("seconds", seconds))
        state["now"] = Crossfade(state["now"].enabled, state["now"].mode, state["now"].server_mode, seconds)
        return True
    monkeypatch.setattr("couchside.ui.controller.crossfade.load", fake_load)
    monkeypatch.setattr("couchside.ui.controller.crossfade.set_enabled", fake_enabled)
    monkeypatch.setattr("couchside.ui.controller.crossfade.set_mode", fake_mode)
    monkeypatch.setattr("couchside.ui.controller.crossfade.set_seconds", fake_seconds)

    assert ctl.crossfadeKnown is False
    ctl.loadCrossfade()
    await settle()
    assert ctl.crossfadeKnown is True and ctl.crossfadeEnabled is True
    assert ctl.crossfadeModeLabel == "Music Assistant's default (Smart (beat-matched))"
    assert ctl.crossfadeSeconds == 8 and ctl.crossfadeLengthApplies is False
    assert [c["id"] for c in ctl.crossfadeModes] == ["global", "standard_crossfade", "smart_crossfade"]
    assert [c["current"] for c in ctl.crossfadeModes] == [True, False, False]

    ctl.toggleCrossfade()
    await settle()
    assert calls[-1] == ("enabled", "q", False) and ctl.crossfadeEnabled is False

    ctl.setCrossfadeMode("standard_crossfade")
    await settle()
    assert calls[-1] == ("mode", "q", "standard_crossfade")
    assert ctl.crossfadeModeLabel == "Standard" and ctl.crossfadeLengthApplies is True

    ctl.stepCrossfadeSeconds(1)
    await settle()
    assert calls[-1] == ("seconds", 9) and ctl.crossfadeSeconds == 9
    state["now"] = Crossfade(False, "standard_crossfade", "smart_crossfade", 15)
    ctl.loadCrossfade()
    await settle()
    ctl.stepCrossfadeSeconds(1)                # already the longest
    await settle()
    assert calls[-1] == ("seconds", 9)


async def test_crossfade_change_that_fails_says_so(ctl, monkeypatch):
    from couchside.core.crossfade import Crossfade
    wire(ctl)
    monkeypatch.setattr(ctl, "_queue_id", lambda: "q")

    async def fake_load(client, qid):
        return Crossfade(True, "global", "smart_crossfade", 8)

    async def nope(*_a):
        return False
    monkeypatch.setattr("couchside.ui.controller.crossfade.load", fake_load)
    monkeypatch.setattr("couchside.ui.controller.crossfade.set_enabled", nope)
    ctl.loadCrossfade()
    await settle()
    ctl.toggleCrossfade()
    await settle()
    assert ctl.toast == "Couldn't change the crossfade" and ctl.crossfadeEnabled is True


async def test_no_crossfade_rows_without_a_server(ctl):
    ctl.loadCrossfade()
    await settle()
    assert ctl.crossfadeKnown is False


# --- the controller's own edges: discovery, pairing, Music Assistant failures ---------------

async def test_a_discovered_server_is_kept_once_connected(ctl, monkeypatch):
    import couchside.ui.controller as c
    from couchside.core.discovery import MassServer
    found = [MassServer("other", "Other", "http://10.0.0.9:8095", "2.6"),
             MassServer("home", "Home", "http://10.0.0.2:8095", "2.6")]

    async def discover():
        return found
    monkeypatch.setattr(c, "discover_mass", discover)
    assert await ctl._get_url() == "http://10.0.0.9:8095"      # the first one found
    wire(ctl)
    ctl._on_update()                                           # connected: that one is kept
    assert ctl._preferred_server_id == "other"
    found.reverse()
    assert await ctl._get_url() == "http://10.0.0.9:8095"      # not whichever answers first
    found.clear()
    assert await ctl._get_url() is None and ctl._pending_server_id is None
    ctl._settings.server_url = "http://ma.test:8095"
    assert await ctl._get_url() == "http://ma.test:8095"       # a typed address wins


async def test_pairing_events_reach_the_status_line(ctl):
    from couchside.sendspin.pairing import PairingEvent
    refreshed = []
    ctl.playback.refresh = lambda: refreshed.append(1)
    ctl.on_pairing_event(PairingEvent.CODE, "123456")
    assert ctl._pairing_code == "123456"
    ctl.on_pairing_event(PairingEvent.FAILED, "timeout")
    assert ctl.statusText == "Pairing failed: timeout" and ctl._pairing_code == ""
    ctl.on_pairing_event(PairingEvent.CODE, "654321")          # a new code clears the error
    assert ctl.statusText != "Pairing failed: timeout"
    ctl.on_pairing_event(PairingEvent.STARTED, "sendspin-tv")
    assert ctl._client_id == "sendspin-tv" and refreshed == [1]
    ctl.playback.local_player_found = True                     # paired: the code goes away
    ctl._on_update()
    assert ctl._pairing_code == ""


async def test_lyrics_stored_in_music_assistant(ctl):
    assert await ctl._ma_lrc("x://t/1") is None                # not connected
    wire(ctl)
    asked = []

    async def get_item_by_uri(uri):
        asked.append(uri)
        return NS(metadata=NS(lrc_lyrics="[00:01.00]hello"))
    ctl.conn.client.music = NS(get_item_by_uri=get_item_by_uri)
    assert await ctl._ma_lrc("x://t/1") == "[00:01.00]hello" and asked == ["x://t/1"]


async def test_close_closes_the_update_monitor(ctl):
    closed = []

    class Updater:
        async def close(self):
            closed.append(1)
    ctl._updater = Updater()
    await ctl.close()
    assert closed == [1]


def test_the_translator_follows_the_setting(ctl):
    from couchside.core.settings import save_secret
    from couchside.core.translate import DeepLTranslator, GoogleTranslator, LibreTranslator
    assert isinstance(ctl._translator(), GoogleTranslator)
    save_secret("deepl_key", "abc:fx")
    ctl._settings.translate_service = "deepl"
    t = ctl._translator()
    assert isinstance(t, DeepLTranslator) and t._key == "abc:fx"
    ctl._settings.translate_service = "libretranslate"
    ctl._settings.libretranslate_url = "http://pi:5000/"
    t = ctl._translator()
    assert isinstance(t, LibreTranslator) and t._url == "http://pi:5000"


async def test_translations_are_remembered_per_song_and_bounded(ctl, monkeypatch):
    t = FakeTranslator(["one", "", "three"])
    monkeypatch.setattr(ctl, "_translator", lambda: t)
    ctl.toggleLyricsTranslate()
    await lyrics_for(ctl, PUNJABI)
    await settle()
    await lyrics_for(ctl, PUNJABI, uri="x://2")
    await settle()
    await lyrics_for(ctl, PUNJABI)                             # back to the first song
    await settle()
    assert len(t.asked) == 2                                   # from memory, not asked again
    assert [ln["sub"] for ln in ctl.lyricLines] == ["one", "", "three"]
    for n in range(101):
        ctl._translations[(f"old|{n}", "google")] = ["x"]
    await lyrics_for(ctl, PUNJABI, uri="x://3")
    await settle()
    assert len(ctl._translations) == 100 and ("old|0", "google") not in ctl._translations


def test_queue_events_for_another_queue_are_ignored(ctl, monkeypatch):
    wire(ctl)
    loads = []
    monkeypatch.setattr(ctl, "loadQueue", lambda: loads.append(1))
    ctl._queue_visible = True
    ctl._on_event(NS(event=NS(value="queue_items_updated"), object_id="kitchen"))
    assert loads == []


def test_queue_ids_when_music_assistant_misbehaves(ctl):
    wire(ctl)
    ctl.conn.client.players = NS(get=lambda pid: NS(active_source="radio"), __iter__=None)
    ctl.conn.client.player_queues = NS(get=lambda q: NS(current_item=NS(queue_item_id="i1")))
    assert ctl._queue_id() == "radio"                          # the source is a queue
    assert ctl._current_item_id("radio") == "i1"

    def broken(q):
        raise RuntimeError("MA went away")
    ctl.conn.client.player_queues = NS(get=broken)
    assert ctl._queue_id() == "tv"                             # falls back to the player
    assert ctl._current_item_id("tv") is None


async def test_old_searches_are_forgotten(ctl, monkeypatch):
    wire(ctl)

    async def fake_search(client, q, limit=12, library_only=False):
        return SearchOutcome(rows=[("Tracks", [CARD])])
    monkeypatch.setattr("couchside.ui.controller.library.search", fake_search)
    for n in range(31):
        ctl.search(f"song {n}")
        await settle()
    assert len(ctl._search_cache) == 30 and "song 0" not in ctl._search_cache
    assert "song 30" in ctl._search_cache


def test_switching_speakers_reloads_a_visible_queue(ctl, monkeypatch):
    wire(ctl)
    loads = []
    monkeypatch.setattr(ctl, "loadQueue", lambda: loads.append(1))
    ctl.playback.refresh = lambda: None
    ctl._queue_visible = True
    ctl.controlSpeaker("mac")
    assert loads == [1]


async def test_admins_move_the_queue_to_another_speaker(ctl, monkeypatch):
    import couchside.ui.controller as c
    wire(ctl)
    moves = []

    async def action(client, active, player_id, kind, members=()):
        moves.append((active, player_id, kind))
        return True
    monkeypatch.setattr(c.speakers, "speaker_action", action)
    host = ctl._admin_host()
    assert await host.transfer("mac") is True and moves == [("tv", "mac", "transfer")]
    ctl.conn.client = None                                     # lost the connection meanwhile
    assert await host.transfer("mac") is False and len(moves) == 1


async def test_guest_actions_need_a_party_and_a_known_action(guest_ctl):
    ctl = guest_ctl
    changed = []
    ctl.guestChanged.connect(lambda: changed.append(1))
    ctl.guestAction("g1", "promote")                           # guest mode is off
    assert changed == [] and ctl.toast == ""
    ctl.toggleGuestMode()
    await settle_long()
    changed.clear()
    ctl.guestAction("g1", "dance")
    assert changed == [] and ctl.toast == ""


async def test_an_admin_code_expires_on_its_own(guest_ctl, monkeypatch):
    import couchside.ui.controller as c
    from tests.conftest import until
    ctl = guest_ctl
    monkeypatch.setattr(c, "CODE_TTL", 0.0)                    # expires half a second after showing
    ctl.toggleGuestMode()
    await settle_long()
    ctl.showAdminCode()
    assert ctl._guest_session.admin_code
    await until(lambda: ctl._guest_session.admin_code is None, timeout=5, what="the code to expire")
    assert ctl.adminCode == ""


class BusyGuestServer(FakeGuestServer):
    async def start(self):
        self.started += 1
        raise OSError(98, "Address already in use")


async def test_guest_mode_that_cannot_listen_says_so(ctl, monkeypatch):
    busy = BusyGuestServer()
    monkeypatch.setattr(ctl, "_make_guest_server", lambda: busy)
    monkeypatch.setattr("couchside.ui.controller.lan_ip", lambda probe="": "192.168.1.20")
    ctl.toggleGuestMode()
    await settle_long()
    assert not ctl.guestMode and "port 8780 busy" in ctl.toast


async def test_moving_guest_mode_to_a_busy_port_says_so(guest_ctl, monkeypatch):
    ctl = guest_ctl
    ctl.toggleGuestMode()
    await settle_long()
    busy = BusyGuestServer()
    monkeypatch.setattr(ctl, "_make_guest_server", lambda: busy)
    ctl.setGuestPort("8791")
    await settle_long()
    assert ctl._fake_server.stopped == 1 and busy.started == 1 and "port 8791 busy" in ctl.toast


async def test_guest_port_changes_with_guest_mode_off(guest_ctl):
    ctl = guest_ctl
    ctl.toggleGuestMode()
    await settle_long()
    ctl.toggleGuestMode()                                      # off: the server is kept, stopped
    await settle_long()
    assert ctl._fake_server.stopped == 1
    changed = []
    ctl.guestChanged.connect(lambda: changed.append(1))
    ctl.setGuestPort("8780")                                   # the port it already has
    assert changed == []
    ctl.setGuestPort("8792")
    await settle_long()
    assert ctl._fake_server.stopped == 2 and ctl._guest_server is None and ctl.guestPort == 8792


def test_guest_public_url_is_made_a_link(ctl):
    ctl.setGuestPublicUrl("party.example.com")
    assert ctl.guestPublicUrl == "https://party.example.com"
    ctl.setGuestPublicUrl("ftp://party.example.com")
    assert ctl.guestPublicUrl == "https://party.example.com" and "must start with" in ctl.toast


def test_crossfade_controls_wait_for_music_assistant(ctl, monkeypatch):
    import couchside.ui.controller as c
    from couchside.core.crossfade import Crossfade
    changes = []
    monkeypatch.setattr(ctl, "_change_crossfade", lambda *a: changes.append(a))
    ctl.toggleCrossfade()                                      # not read yet
    ctl.setCrossfadeMode("smart_crossfade")
    ctl.stepCrossfadeSeconds(1)
    ctl._crossfade = Crossfade(enabled=True, mode="global", server_mode="smart_crossfade", seconds=8)
    ctl.toggleCrossfade()                                      # no speaker to apply it to
    ctl.setCrossfadeMode("smart_crossfade")
    wire(ctl)
    monkeypatch.setattr(ctl, "_queue_id", lambda: "q")
    ctl.setCrossfadeMode("global")                             # already so
    assert changes == []
    monkeypatch.setattr(c.crossfade, "set_mode", lambda client, qid, mode: ("mode", mode))
    ctl.setCrossfadeMode("standard_crossfade")
    assert changes[0][0] == ("mode", "standard_crossfade")


# --- the real seams behind the fakes above: processes, files, Qt, timers ---------------

def stub_command(tmp_path, monkeypatch, name, script):
    """An executable `name` on PATH that runs `script` (sh)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    exe = bin_dir / name
    exe.write_text("#!/bin/sh\n" + script + "\n")
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{__import__('os').environ['PATH']}")
    return bin_dir


async def test_pulseaudio_is_asked_through_pactl(ctl, tmp_path, monkeypatch):
    stub_command(tmp_path, monkeypatch, "pactl", 'echo "$@" > "${0%/*}/args"; echo \'[{"name":"hdmi"}]\'')
    assert await ctl._pactl("sinks") == '[{"name":"hdmi"}]\n'
    assert (tmp_path / "bin/args").read_text().split() == ["-f", "json", "list", "sinks"]


async def test_sendspins_own_audio_devices(ctl, monkeypatch):
    import sys

    import couchside.ui.controller as c
    monkeypatch.setattr(c, "AUDIO_DEVICES_ARGV", [
        sys.executable, "-c", "print('Audio devices:'); print('  [0] HDMI 0'); print('  [1] USB DAC')"])
    assert await ctl._list_audio_devices() == ["HDMI 0", "USB DAC"]
    monkeypatch.setattr(c, "AUDIO_DEVICES_ARGV", [sys.executable, "-c", "import time; time.sleep(30)"])
    assert await ctl._list_audio_devices(timeout=0.3) == []   # a hung listing gives up


async def test_a_failed_device_listing_keeps_the_known_devices(ctl, monkeypatch, caplog):
    ctl._audio_devices = ["HDMI 0"]

    async def broken():
        raise OSError("no such program")

    async def no_pactl(kind):
        return ""
    monkeypatch.setattr(ctl, "_list_audio_devices", broken)
    monkeypatch.setattr(ctl, "_pactl", no_pactl)
    ctl.loadAudioDevices()
    await settle()
    assert ctl._audio_devices == ["HDMI 0"] and "listing audio devices failed" in caplog.text


async def test_versions_are_checked_at_launch_then_daily(ctl, monkeypatch):
    import couchside.ui.controller as c
    real_sleep, slept, checks = asyncio.sleep, [], []

    class Stop(Exception):
        pass

    async def fake_sleep(seconds):
        slept.append(seconds)
        if seconds == c.updates.CHECK_EVERY and len(slept) > 2:
            raise Stop
        await real_sleep(0)

    async def sendspin():
        checks.append("sendspin")

    async def app():
        checks.append("app")
    monkeypatch.setattr(c.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(ctl, "check_sendspin_version", sendspin)
    monkeypatch.setattr(ctl, "check_app_version", app)
    with pytest.raises(Stop):
        await ctl.check_versions_forever()
    assert slept == [3, c.updates.CHECK_EVERY, c.updates.CHECK_EVERY]
    assert checks == ["sendspin", "app", "sendspin", "app"]


async def test_no_update_monitor_outside_flatpak(ctl, monkeypatch):
    import couchside.core.flatpak_portal as fp
    monkeypatch.setattr(fp, "in_flatpak", lambda: False)
    await ctl.start_update_monitor()
    assert ctl.updateState == "unavailable" and ctl._updater is None


async def test_update_progress_only_counts_while_updating(ctl):
    from couchside.core.flatpak_portal import Progress
    up = FakeUpdater()
    await ctl.start_update_monitor(up)
    up.on_progress(Progress("running", 40, ""))                # Flatpak updating on its own
    assert ctl.updateState == "current" and ctl._update_percent == 0


async def test_an_update_that_cannot_start_is_offered_again(ctl):
    up = FakeUpdater()

    async def refuse():
        raise RuntimeError("portal said no")
    up.update = refuse
    await ctl.start_update_monitor(up)
    up.on_available({})
    ctl.installUpdate()
    await settle()
    assert ctl.updateState == "available" and "didn't start" in ctl.toast


async def test_an_update_restarts_even_when_the_old_speaker_lingers(ctl, monkeypatch, caplog):
    import couchside.ui.controller as c
    up = FakeUpdater()
    await ctl.start_update_monitor(up)
    monkeypatch.setattr(c, "request_exit", lambda: None)

    async def stuck(timeout):
        return False
    monkeypatch.setattr(ctl, "_wait_sendspin_stopped", stuck)
    quits = []
    monkeypatch.setattr(ctl, "_quit_app", lambda: quits.append(1))
    await ctl._restart_into_update()
    assert "didn't stop in time" in caplog.text
    assert up.spawned == [["couchside-sendspin"], ["couchside"]] and quits == [1]


@pytest.fixture
def state_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    return tmp_path / "state" / "couchside"


async def test_waiting_for_the_speaker_supervisor_to_stop(ctl, state_dir):
    from couchside.sendspin.runner import acquire_lock, lock_path
    assert await ctl._wait_sendspin_stopped(1) is True         # nothing holds the lock
    held = acquire_lock(lock_path())
    try:
        assert ctl._sendspin_running() is True
        assert await ctl._wait_sendspin_stopped(0.4) is False
    finally:
        held.close()
    assert ctl._sendspin_running() is False


def test_the_speaker_status_is_read_from_the_state_directory(ctl, state_dir):
    from couchside.sendspin.runner import status_path, write_status
    assert ctl._sendspin_status() is None
    write_status(status_path(), "running", build="b1", pid=42)
    assert ctl._sendspin_status()["state"] == "running" and ctl._sendspin_status()["build"] == "b1"


async def test_the_speaker_supervisor_is_started_and_restarted(ctl, tmp_path, state_dir, monkeypatch, caplog):
    from tests.conftest import until
    marker = tmp_path / "started"
    stub_command(tmp_path, monkeypatch, "couchside-sendspin", f'echo started >> "{marker}"')
    ctl._start_local_sendspin()
    await until(marker.exists, timeout=5, what="couchside-sendspin to start")

    async def stuck(timeout):
        return False
    monkeypatch.setattr(ctl, "_wait_sendspin_stopped", stuck)
    ctl._clock = lambda: 500.0
    await ctl._restart_sendspin()
    assert (state_dir / "sendspin.control").read_text() == "exit"   # the old one is asked to go
    assert "didn't stop in time" in caplog.text and ctl._last_start == 500.0
    await until(lambda: marker.read_text().count("started") == 2, timeout=5, what="the restart")


def test_quitting_asks_qt_to_quit(ctl, monkeypatch):
    from PySide6.QtCore import QCoreApplication
    asked = []
    monkeypatch.setattr(QCoreApplication, "quit", lambda: asked.append(1))
    ctl._quit_app()
    assert asked == [1]


def test_health_checks_run_every_five_seconds(ctl):
    ctl.startHealthChecks()
    timer = ctl._health_timer
    assert timer.isActive() and timer.interval() == 5000
    ctl.startHealthChecks()                                    # once only
    assert ctl._health_timer is timer
    timer.stop()


# --- holding the screen saver off while music plays in front ------------------------

class FakeHold:
    """Stands in for core.idle_inhibit.IdleInhibitor: notes what it is asked."""

    def __init__(self):
        self.asked, self.held, self.closed = [], False, False

    def want(self, on):
        self.asked.append(on)
        self.held = on

    async def close(self):
        self.closed, self.held = True, False


@pytest.fixture
def hold_ctl(ctl):
    ctl._ambient_hold = FakeHold()
    return ctl


ACTIVE = QtCore.Qt.ApplicationState.ApplicationActive
INACTIVE = QtCore.Qt.ApplicationState.ApplicationInactive


def test_a_new_controller_holds_nothing_and_has_a_real_inhibitor(ctl):
    from couchside.core.idle_inhibit import IdleInhibitor
    assert isinstance(ctl._ambient_hold, IdleInhibitor) and not ctl._ambient_hold.held


async def test_held_while_in_front_and_playing(hold_ctl):
    hold = hold_ctl._ambient_hold
    hold_ctl._on_update()                   # playing, but not known to be in front yet
    assert not hold.held
    hold_ctl.on_application_state(ACTIVE)
    assert hold.held


async def test_released_on_pause_and_stop_and_held_again_on_play(hold_ctl):
    from dataclasses import replace
    hold = hold_ctl._ambient_hold
    hold_ctl.on_application_state(ACTIVE)
    for state, held in (("paused", False), ("playing", True), ("idle", False), ("playing", True)):
        hold_ctl.playback.now_playing = replace(hold_ctl.playback.now_playing, state=state)
        hold_ctl._on_update()
        assert hold.held is held, state
    hold_ctl.playback.now_playing = None    # nothing at all on the speaker
    hold_ctl._on_update()
    assert not hold.held


def test_released_when_another_app_comes_in_front_and_held_again_on_return(hold_ctl):
    hold = hold_ctl._ambient_hold
    hold_ctl.on_application_state(ACTIVE)
    hold_ctl.on_application_state(INACTIVE)
    assert not hold.held
    hold_ctl.on_application_state(QtCore.Qt.ApplicationState.ApplicationHidden)
    assert not hold.held
    hold_ctl.on_application_state(ACTIVE)
    assert hold.held and hold.asked == [True, False, False, True]


async def test_released_on_quit(hold_ctl):
    hold_ctl.on_application_state(ACTIVE)
    await hold_ctl.close()
    assert hold_ctl._ambient_hold.closed and not hold_ctl._ambient_hold.held


# --- the guest Wi-Fi portal check ---------------------------------------------------------------
def test_guest_portal_check_is_off_by_default(ctl):
    assert not ctl.guestPortalEnabled and ctl._portal_gate is None
    assert ctl.guestPortalUrl == "http://guest-wifi-portal:8080" and not ctl.hasGuestPortalToken
    assert ctl.guestPortalTimeout == 3 and ctl.guestTrustedProxies == ""
    meta = ctl.metaObject()
    names = {meta.property(i).name() for i in range(meta.propertyCount())} | \
            {bytes(meta.method(i).name()).decode() for i in range(meta.methodCount())}
    assert not {"guestPortalAccess", "cycleGuestPortalAccess"} & names     # the level setting is gone
    assert ctl.guestPortalCheckUrl == "http://guest-wifi-portal:8080/auth/lookup"
    # the server the controller makes is told "off"
    server = ctl._make_guest_server()
    assert server._portal() is None


async def test_guest_portal_settings_are_validated_saved_and_used(ctl):
    from couchside.core.settings import load_settings
    changed = []
    ctl.guestChanged.connect(lambda: changed.append(1))
    ctl.setGuestPortalToken("lookup-token-0123456789abcdefghijklmnop")
    assert ctl.hasGuestPortalToken and changed
    ctl.toggleGuestPortal()
    gate = ctl._portal_gate
    assert ctl.guestPortalEnabled and gate is not None and changed
    assert gate.config.url_for("10.0.20.5") == "http://guest-wifi-portal:8080/auth/lookup?ip=10.0.20.5"
    assert gate.config.token == "lookup-token-0123456789abcdefghijklmnop"
    assert ctl._make_guest_server()._portal() is gate
    seen = []
    for _ in range(5):
        ctl.cycleGuestPortalTimeout()
        seen.append(ctl.guestPortalTimeout)
    assert seen == [5, 10, 1, 2, 3] and ctl._portal_gate.config.timeout == 3.0
    ctl.setGuestPortalUrl("portal.example:8443")
    assert ctl.guestPortalUrl == "http://portal.example:8443"
    ctl.setGuestPortalUrl("http://u:p@evil.example")
    assert ctl.guestPortalUrl == "http://portal.example:8443" and "user name" in ctl.toast
    ctl.setGuestPortalUrl("")
    assert ctl.guestPortalUrl == "http://guest-wifi-portal:8080"
    ctl.setGuestTrustedProxies("192.0.2.10 10.9.0.0/16")
    assert ctl.guestTrustedProxies == "192.0.2.10, 10.9.0.0/16"
    assert len(ctl._portal_gate.config.trusted_proxies) == 2
    ctl.setGuestTrustedProxies("0.0.0.0/0")
    assert ctl.guestTrustedProxies == "192.0.2.10, 10.9.0.0/16" and "every address" in ctl.toast
    saved = load_settings()
    assert (saved.guest_portal_enabled, saved.guest_portal_url, saved.guest_trusted_proxies) == \
        (True, "http://guest-wifi-portal:8080", "192.0.2.10, 10.9.0.0/16")
    ctl.toggleGuestPortal()
    assert not ctl.guestPortalEnabled and ctl._portal_gate is None
    await asyncio.sleep(0.01)        # old gates closed in the background
    await ctl.close()


async def test_hand_edited_bad_portal_settings_let_nobody_in(tmp_path, monkeypatch, qt_app):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    from couchside.core.guest_portal import Verdict
    from couchside.ui.controller import AppController
    c = AppController(AppSettings(guest_portal_enabled=True, guest_portal_url="ftp://x"))
    assert c._portal_gate is not None and c._portal_gate.config is None
    assert (await c._portal_gate.check("10.0.20.5")).verdict is Verdict.UNAVAILABLE
    assert c.guestPortalCheckUrl == ""
    await c.close()


PORTAL_TOKEN = "lookup-token-0123456789abcdefghijklmnop"


async def test_the_portal_token_is_saved_privately_and_never_in_settings_or_the_log(ctl, tmp_path, caplog):
    import json
    import stat

    from couchside.core.guest_portal import Verdict
    caplog.set_level("DEBUG")
    ctl.toggleGuestPortal()                              # on, but no token yet
    gate = ctl._portal_gate
    assert gate is not None and gate.config is None     # every check unavailable, nothing asked
    assert (await gate.check("10.0.20.5")).verdict is Verdict.UNAVAILABLE
    assert "no portal lookup token" in caplog.text
    ctl.setGuestPortalToken(f"  {PORTAL_TOKEN}\n")
    assert ctl.hasGuestPortalToken and ctl._portal_gate.config.token == PORTAL_TOKEN
    path = tmp_path / "couchside" / "portal_token"
    assert path.read_text() == PORTAL_TOKEN and stat.S_IMODE(path.stat().st_mode) == 0o600
    ctl.setGuestPortalToken("")                         # empty keeps the saved one
    ctl.setGuestPortalToken("   ")
    assert path.read_text() == PORTAL_TOKEN and ctl._portal_gate.config.token == PORTAL_TOKEN
    ctl.cycleGuestPortalTimeout()
    ctl.setGuestPortalUrl("portal.example:8443")
    settings = (tmp_path / "couchside" / "settings.json").read_text()
    assert PORTAL_TOKEN not in settings and not any("token" in k for k in json.loads(settings))
    assert PORTAL_TOKEN not in caplog.text and PORTAL_TOKEN not in repr(ctl._portal_gate)
    # nothing the QML can read carries it
    meta = ctl.metaObject()
    for i in range(meta.propertyCount()):
        value = ctl.property(meta.property(i).name())
        assert PORTAL_TOKEN not in str(value), meta.property(i).name()
    ctl.setGuestPortalToken("second-token-0123456789abcdefghijklm")
    assert ctl._portal_gate.config.token == "second-token-0123456789abcdefghijklm"
    await asyncio.sleep(0.01)
    await ctl.close()


def test_the_portal_address_note_shows_the_lookup_path(ctl):
    ctl.setGuestPortalUrl("https://portal.example")
    assert ctl.guestPortalCheckUrl == "https://portal.example/auth/lookup"


async def test_a_leftover_portal_check_level_in_settings_is_ignored(tmp_path, monkeypatch, qt_app):
    import json

    from couchside.core.settings import load_settings, save_secret
    from couchside.ui.controller import AppController
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    (tmp_path / "couchside").mkdir()
    (tmp_path / "couchside" / "settings.json").write_text(json.dumps(
        {"guest_portal_enabled": True, "guest_portal_access": "elevated"}))
    save_secret("portal_token", PORTAL_TOKEN)
    c = AppController(load_settings())
    assert c.guestPortalEnabled and c._portal_gate.config is not None
    assert c._portal_gate.config.url_for("10.0.20.5").endswith("/auth/lookup?ip=10.0.20.5")
    await c.close()


# --- auto-play ------------------------------------------------------------------------------------
FRIDAY_URI = "spotify://playlist/37i9dQZF1DX4dyzvuaRJ0n"
FRIDAY_ENTRY = {"uri": FRIDAY_URI, "name": "Friday Night", "source": "Spotify"}


def autoplay_party(house):
    """Guest mode on (without its web server), Friday Night listed, the last song playing."""
    from couchside.core.guests import GuestSession
    from tests.fake_ma import TV
    ctl, ma = house.ctl, house.ma
    ctl._guest_session = GuestSession()
    ctl._autoplay.add(dict(FRIDAY_ENTRY))
    q = ma.player_queues.items[TV]
    q.current_id = q.items[-1].queue_item_id
    return ctl, ma


def queue_event(kind="queue_updated", object_id="tv-sendspin"):
    return NS(event=NS(value=kind), object_id=object_id, data=None)


def added(ma):
    return [c for c in ma.calls if c[0] == "play_media"]


async def test_controller_builds_auto_play_from_settings_and_lends_it_to_admins(house):
    from couchside.core.settings import load_settings
    ctl = house.ctl
    assert ctl._autoplay.playlists == []
    host = ctl._admin_host()
    assert host.autoplay() is ctl._autoplay
    ctl._autoplay.add(dict(FRIDAY_ENTRY))
    host.save_autoplay()
    assert load_settings().autoplay_playlists == [FRIDAY_ENTRY]
    from couchside.ui.controller import AppController
    again = AppController(load_settings())
    try:
        assert again._autoplay.playlists == [FRIDAY_ENTRY]
    finally:
        await again.close()


async def test_a_queue_event_tops_up_once_even_when_several_arrive_together(house):
    from tests.conftest import settle
    ctl, ma = autoplay_party(house)
    for kind in ("queue_updated", "queue_items_updated", "queue_updated"):
        ctl._on_event(queue_event(kind))
    await settle(0.2)
    assert len(added(ma)) == 1 and ma.titles()[-1] in ("Paper Moons", "Tidal Love")
    ctl._on_event(queue_event())                   # the added song waits: nothing more
    await settle(0.1)
    assert len(added(ma)) == 1


async def test_no_top_up_with_guest_mode_off_but_the_list_is_kept(house):
    from tests.conftest import settle
    ctl, ma = autoplay_party(house)
    ctl._guest_session = None
    ctl._on_event(queue_event())
    await settle(0.1)
    assert added(ma) == [] and ctl._autoplay.playlists == [FRIDAY_ENTRY]


async def test_no_top_up_while_the_speaker_is_paused(house):
    from tests.conftest import settle
    from tests.fake_ma import TV
    ctl, ma = autoplay_party(house)
    ma.players.items[TV].playback_state = "paused"
    ctl._on_event(queue_event())
    await settle(0.1)
    assert added(ma) == []


async def test_no_top_up_for_another_speakers_queue_or_other_events(house):
    from tests.conftest import settle
    from tests.fake_ma import KITCHEN
    ctl, ma = autoplay_party(house)
    ctl._on_event(queue_event(object_id=KITCHEN))
    ctl._on_event(queue_event(kind="player_updated"))
    await settle(0.1)
    assert added(ma) == []


async def test_no_top_up_while_music_assistant_is_not_connected(house):
    from couchside.core.connection import ConnState
    from tests.conftest import settle
    ctl, ma = autoplay_party(house)
    ctl.conn.state = ConnState.RECONNECTING
    ctl._on_event(queue_event())
    await settle(0.1)
    assert added(ma) == []


async def test_no_top_up_when_the_speaker_cannot_be_read(house, monkeypatch):
    from tests.conftest import settle
    ctl, ma = autoplay_party(house)

    real, calls = ma.players.get, []

    def broken(pid):                         # readable when the queue is looked up, then gone
        calls.append(pid)
        if len(calls) > 1:
            raise RuntimeError("gone")
        return real(pid)
    monkeypatch.setattr(ma.players, "get", broken)
    ctl._top_up("queue_updated", None)       # does not raise
    await settle(0.1)
    assert added(ma) == []


async def test_no_top_up_with_an_empty_list_or_songs_waiting(house):
    from tests.conftest import settle
    from tests.fake_ma import TV
    ctl, ma = autoplay_party(house)
    ctl._autoplay.remove(FRIDAY_URI)
    ctl._on_event(queue_event())
    await settle(0.1)
    ctl._autoplay.add(dict(FRIDAY_ENTRY))
    q = ma.player_queues.items[TV]
    q.current_id = q.items[0].queue_item_id
    ctl._on_event(queue_event())
    await settle(0.1)
    assert added(ma) == [] and not [c for c in ma.calls if c[0] == "get_playlist_tracks"]


async def test_a_failing_top_up_is_logged_never_raised_and_backs_off(house, caplog):
    from tests.conftest import settle
    ctl, ma = autoplay_party(house)
    ma.fail.add("play_media")
    ctl._on_event(queue_event())
    await settle(0.1)
    for _ in range(5):                              # no retry loop: the 60 s back-off holds
        ctl._on_event(queue_event())
    await settle(0.1)
    assert len(added(ma)) == 1 and not ctl._autoplay.ready()
    assert "auto-play" in caplog.text


async def test_an_unexpected_error_in_a_top_up_stays_in_the_log(house, caplog, monkeypatch):
    from tests.conftest import settle
    ctl, _ma = autoplay_party(house)

    async def boom(*_a):
        raise RuntimeError("boom")
    monkeypatch.setattr(ctl._autoplay, "top_up", boom)
    ctl._on_event(queue_event())
    await settle(0.1)
    assert "boom" in caplog.text and not ctl._topping_up
