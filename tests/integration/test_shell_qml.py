"""The whole UI (Shell.qml) with the real controller, offscreen: every screen loads
without QML errors, and the remote's rules hold (Up to the bar, Back, tabs that vanish)."""

import asyncio
import os
import re
import time
from pathlib import Path

import pytest

pytest.importorskip("PySide6.QtQuick")
from PySide6.QtCore import Q_ARG, QCoreApplication, QMetaObject, Qt, QUrl, qInstallMessageHandler
from PySide6.QtQuick import QQuickView
from PySide6.QtTest import QTest

from couchside.core.playback import NowPlaying
from couchside.core.settings import AppSettings

SHELL = Path(__file__).parents[2] / "src/couchside/ui/qml/Shell.qml"
SCREENS = ["now", "search", "queue", "visualizer", "speakers", "guests", "settings", "logs"]
BAD = re.compile(r"ReferenceError|TypeError|is not defined|Unable to assign|Cannot assign|"
                 r"non-existent property|is not a type|Binding loop|Cannot read property|Cannot call")
SHOTS = os.environ.get("COUCHSIDE_SHOTS")   # a directory: save a picture of every screen there


def pump(seconds=0.1):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        QCoreApplication.processEvents()
        time.sleep(0.005)


@pytest.fixture
async def ui(qt_app, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("QT_QUICK_CONTROLS_STYLE", "Basic")   # the Mac's native style can't be restyled
    from couchside.core.settings import save_token
    from couchside.ui.controller import AppController
    save_token("token")   # set up already: no jump to Settings
    ctl = AppController(AppSettings())
    async def no_devices(*_a):   # no real sendspin or pactl in tests
        return []

    async def no_pactl(_kind):
        return ""
    monkeypatch.setattr(ctl, "_list_audio_devices", no_devices)
    monkeypatch.setattr(ctl, "_pactl", no_pactl)
    ctl.playback.now_playing = NowPlaying(
        "Neon Tide", "Marisol Vega", "Afterglow", "", "playing", duration=224, elapsed=38.0,
        elapsed_at=time.time(), shuffle=True, repeat="all", volume=70, palette_dark=(25, 28, 41),
        queue_id="q")
    messages = []
    previous = qInstallMessageHandler(lambda _mode, _ctx, text: messages.append(text))
    view = QQuickView()
    view.setResizeMode(QQuickView.ResizeMode.SizeRootObjectToView)
    view.resize(1920, 1080)
    view.rootContext().setContextProperty("app", ctl)
    view.setSource(QUrl.fromLocalFile(str(SHELL)))
    assert view.status() == QQuickView.Status.Ready, view.errors()
    view.show()
    view.requestActivate()
    pump(0.3)
    yield view, ctl, messages
    view.close()
    qInstallMessageHandler(previous)
    await ctl.close()


def go(view, screen):
    QMetaObject.invokeMethod(view.rootObject(), "go", Q_ARG("QVariant", screen))
    pump(0.25)


def back(view):
    QMetaObject.invokeMethod(view.rootObject(), "goBack")
    pump(0.15)


def screen(view):
    return view.rootObject().property("screen")


def focus_path(view):
    names, item = [], view.activeFocusItem()
    while item is not None:
        if item.objectName():
            names.append(item.objectName())
        item = item.parentItem()
    return names


def press(view, key, times=1):
    for _ in range(times):
        QTest.keyClick(view, key)
    pump(0.1)


def problems(messages):
    return [m for m in messages if BAD.search(m)]


async def test_every_screen_loads_without_qml_errors(ui):
    view, ctl, messages = ui
    for name in SCREENS:
        go(view, name)
        assert screen(view) == name
        assert view.activeFocusItem() is not None, name
        if SHOTS:
            pump(0.4)
            view.grabWindow().save(str(Path(SHOTS) / f"{name}.png"))
    for mode in ("flow", "bars", "edge", "radial"):
        ctl.visualizerMode = mode
        go(view, "visualizer")
        pump(0.2)
        if SHOTS:
            view.grabWindow().save(str(Path(SHOTS) / f"visualizer-{mode}.png"))
    ctl.visualizerEdges = True                 # edge lights over the other pictures
    for mode in ("radial", "bars"):
        ctl.visualizerMode = mode
        pump(0.3)
        if SHOTS:
            view.grabWindow().save(str(Path(SHOTS) / f"visualizer-{mode}-edges.png"))
    assert problems(messages) == []


async def test_nothing_playing_and_guest_mode_still_load(ui):
    view, ctl, messages = ui
    ctl.playback.now_playing = None
    ctl.changed.emit()
    for name in ("now", "visualizer", "queue"):
        go(view, name)
        assert view.activeFocusItem() is not None, name
        if SHOTS:
            view.grabWindow().save(str(Path(SHOTS) / f"empty-{name}.png"))
    assert problems(messages) == []


async def test_up_reaches_the_bar_and_down_returns_to_where_focus_was(ui):
    view, _ctl, _messages = ui
    go(view, "now")
    press(view, Qt.Key.Key_Right)              # from play to next
    before = view.activeFocusItem()
    press(view, Qt.Key.Key_Up)
    assert "tab-now" in focus_path(view)
    press(view, Qt.Key.Key_Right)
    assert "tab-search" in focus_path(view)
    press(view, Qt.Key.Key_Down)
    assert view.activeFocusItem() is before
    press(view, Qt.Key.Key_Up)
    press(view, Qt.Key.Key_Right)
    press(view, Qt.Key.Key_Return)             # open Search from the bar
    assert screen(view) == "search" and "searchBox" in focus_path(view)
    press(view, Qt.Key.Key_Up)
    assert "tab-search" in focus_path(view)


async def test_back_goes_to_now_playing_then_asks_before_leaving(ui):
    view, _ctl, _messages = ui
    go(view, "queue")
    go(view, "speakers")
    back(view)
    assert screen(view) == "queue"             # back to the tab it was opened from
    back(view)
    assert screen(view) == "now"
    back(view)
    confirm = view.rootObject().findChild(object, "exitConfirm")
    assert confirm.property("visible") is True and "exitCancel" in focus_path(view)
    back(view)
    assert confirm.property("visible") is False and screen(view) == "now"
    assert view.activeFocusItem() is not None


async def test_guests_opened_from_settings_goes_back_to_settings(ui):
    view, _ctl, _messages = ui
    go(view, "search")
    go(view, "settings")
    go(view, "guests")
    back(view)
    assert screen(view) == "settings"
    back(view)
    assert screen(view) == "search"


def named(view, name):
    return view.rootObject().findChild(object, name)


async def test_the_lyrics_button_swaps_the_cover_for_the_words_over_the_visualizer(ui):
    view, ctl, messages = ui
    go(view, "now")
    words = named(view, "words")
    assert words.property("visible") is False and ctl.vizVisible is False
    press(view, Qt.Key.Key_Right, 3)           # play, next, volume, lyrics
    assert "lyricsButton" in focus_path(view)
    press(view, Qt.Key.Key_Return)
    pump(0.4)
    assert ctl.lyricsShown is True and words.property("visible") is True
    assert ctl.vizVisible is True              # the visualizer listens behind the words
    assert "lyricsButton" in focus_path(view)  # focus stays on the button
    if SHOTS:
        for mode in ("edge", "bars", "radial"):
            ctl.visualizerMode = mode
            pump(0.3)
            view.grabWindow().save(str(Path(SHOTS) / f"now-lyrics-{mode}.png"))
    ctl.lyricsVisualizer = False
    pump(0.2)
    assert ctl.vizVisible is False and words.property("visible") is True
    ctl.lyricsVisualizer = True
    go(view, "queue")
    assert ctl.vizVisible is False             # only while Now Playing is in front
    go(view, "now")
    press(view, Qt.Key.Key_Right, 3)
    press(view, Qt.Key.Key_Return)
    pump(0.2)
    assert ctl.lyricsShown is False and words.property("visible") is False
    assert problems(messages) == []


def give_words_and_a_queue(ctl):
    from couchside.core.lyrics import LyricLine
    ctl._raw_lyrics = [LyricLine(float(t), f"Line number {t}") for t in range(0, 200, 4)]
    ctl._rebuild_lyrics()
    ctl._queue_rows = [{"itemId": str(i), "title": f"Song {i}", "subtitle": "Someone", "imageUrl": "",
                        "duration": 200, "current": i == 0, "addedBy": "Priya" if i == 1 else ""}
                       for i in range(5)]
    ctl.queueChanged.emit()
    pump(0.2)


def box(item):
    from PySide6.QtCore import QPointF
    top_left = item.mapToScene(QPointF(0, 0))
    return top_left.x(), top_left.y(), top_left.x() + item.width(), top_left.y() + item.height()


def credit_in(card):
    """The "Added by" line under Up Next's first song ("" if none shows)."""
    def walk(item):
        for child in item.childItems():
            if child.objectName() == "upNextCredit" and child.property("visible"):
                yield child.property("text")
            yield from walk(child)
    return next(walk(card), "")


def apart(a, b):
    """The two items' boxes on screen don't overlap."""
    ax0, ay0, ax1, ay1 = box(a)
    bx0, by0, bx1, by1 = box(b)
    return ax1 <= bx0 or bx1 <= ax0 or ay1 <= by0 or by1 <= ay0


async def test_with_lyrics_the_song_floats_top_left_and_up_next_stays_right(ui):
    view, ctl, messages = ui
    give_words_and_a_queue(ctl)
    ctl.lyricsShown = True
    go(view, "now")
    pump(0.4)
    card, words = named(view, "songCard"), named(view, "words")
    up_next = named(view, "upNext")
    assert card.property("visible") is True and up_next.property("visible") is True
    x0, y0, _x1, _y1 = box(card)
    assert x0 < 200 and y0 < 200                       # the top-left corner
    assert apart(card, words) and apart(words, up_next) and apart(card, up_next)
    assert up_next.property("shown") == 1              # just the next song while the words show
    assert credit_in(up_next) == "Added by Priya"      # and who asked for it
    left, _t, right, _b = box(words)
    assert abs((left + right) / 2 - 960) < 2           # centred on the screen
    assert right - left > 1500                         # the words get the width Up Next gave up
    assert words.height() > 350                        # and the room between the top and the controls
    assert ctl.vizVisible is True
    press(view, Qt.Key.Key_Right, 2)                   # the volume button is still there
    assert "lyricsButton" not in focus_path(view) and view.activeFocusItem() is not None
    if SHOTS:
        for mode in ("edge", "radial"):
            ctl.visualizerMode = mode
            pump(0.3)
            view.grabWindow().save(str(Path(SHOTS) / f"now-lyrics-layout-{mode}.png"))
    ctl.lyricsShown = False
    pump(0.4)
    assert card.property("visible") is False
    assert problems(messages) == []


def guest_mode_on(view):
    bar = named(view, "topBar")
    bar.setProperty("guestMode", True)
    bar.setProperty("qrRows", ["1010101", "0101010"] * 10)
    pump(0.3)


def shown(item):
    """On screen: visible, and neither it nor anything it sits in is faded out."""
    while item is not None:
        if not item.isVisible() or item.opacity() < 0.99:
            return False
        item = item.parentItem()
    return True


async def test_party_on_now_playing_hides_the_controls_and_keeps_the_music(ui):
    """Party is a switch on Now Playing: the top bar and the buttons go, the song, the
    words, Up Next, the progress bar and the guest QR stay; a key brings the controls back."""
    view, ctl, messages = ui
    give_words_and_a_queue(ctl)
    ctl.lyricsShown = True
    go(view, "now")
    guest_mode_on(view)
    party = named(view, "partyButton")
    party.forceActiveFocus()
    press(view, Qt.Key.Key_Return)
    pump(0.6)
    now = named(view, "now")
    assert now.property("partyMode") is True
    assert not shown(named(view, "playButton")) and not shown(named(view, "volumeButton"))
    assert not shown(named(view, "tabRow"))                     # the top bar is away
    for name in ("songCard", "words", "upNext", "progress", "qrCard"):
        assert shown(named(view, name)), name                   # the music and the QR stay
    assert ctl.vizVisible is True                               # the chosen picture behind
    left, _t, right, _b = box(named(view, "words"))
    assert right - left > 1500 and abs((left + right) / 2 - 960) < 2
    if SHOTS:
        view.grabWindow().save(str(Path(SHOTS) / "now-party.png"))
    press(view, Qt.Key.Key_Down)                                # any key: the controls come back
    pump(0.6)
    assert now.property("partyMode") is False and "partyButton" in focus_path(view)
    assert shown(named(view, "playButton")) and shown(named(view, "tabRow"))
    press(view, Qt.Key.Key_Return)                              # party again, then Back
    pump(0.6)
    back(view)
    assert now.property("partyMode") is False and screen(view) == "now"
    assert named(view, "exitConfirm") is None or not named(view, "exitConfirm").property("visible")
    assert problems(messages) == []


async def test_in_the_background_nothing_moves_and_it_all_comes_back(ui):
    """Another app in front: no animation, no visualizer, no beat listening, no ticking
    (only the connection and Sendspin keep going); back in front, everything moves again."""
    view, ctl, messages = ui
    give_words_and_a_queue(ctl)
    ctl.lyricsShown = True
    go(view, "now")
    shell, card, viz = view.rootObject(), named(view, "songCard"), named(view, "lyricsViz")
    assert card.property("drifting") is True and viz.property("running") is True
    assert ctl.vizVisible is True and ctl.pulseVisible is True
    shell.setProperty("appActive", False)
    pump(0.2)
    assert card.property("drifting") is False and viz.property("running") is False
    assert ctl.vizVisible is False and ctl.pulseVisible is False
    assert named(view, "positionTimer").property("running") is False
    shell.setProperty("appActive", True)
    pump(0.2)
    assert card.property("drifting") is True and viz.property("running") is True
    assert ctl.vizVisible is True and ctl.pulseVisible is True
    go(view, "visualizer")
    shell.setProperty("appActive", False)
    pump(0.2)
    assert named(view, "visualizerScene").property("running") is False
    assert named(view, "idleTimer").property("running") is False
    assert problems(messages) == []


async def test_the_visualizer_can_be_switched_off(ui):
    """Off: the blurred cover behind the lyrics and Party, nothing listening for the beat."""
    view, ctl, messages = ui
    give_words_and_a_queue(ctl)
    ctl.visualizerMode = "off"
    assert ctl.visualizerMode == "off"
    ctl.lyricsShown = True
    go(view, "now")
    assert named(view, "lyricsViz") is None and ctl.vizVisible is False
    named(view, "partyButton").forceActiveFocus()
    press(view, Qt.Key.Key_Return)
    assert named(view, "now").property("partyMode") is True and ctl.vizVisible is False
    press(view, Qt.Key.Key_Down)
    go(view, "visualizer")
    assert "mode-off" in focus_path(view)              # the last choice on its screen
    assert named(view, "visualizerScene").property("visible") is False
    assert named(view, "vizOffNote").property("visible") is True
    assert ctl.vizVisible is False
    press(view, Qt.Key.Key_Left)
    assert ctl.visualizerMode == "edge" and ctl.vizVisible is True
    assert problems(messages) == []


async def test_the_guest_button_is_on_now_playings_bottom_row(ui, monkeypatch):
    """Off: OK turns guest mode on. On: OK opens the guest list (turned off there)."""
    view, ctl, messages = ui
    toggles = []
    monkeypatch.setattr(ctl, "toggleGuestMode", lambda: toggles.append(1))
    go(view, "now")
    assert named(view, "guestChip") is None                   # not in the top bar any more
    press(view, Qt.Key.Key_Left, 2)                           # from play: previous, then Guest
    assert "guestButton" in focus_path(view)
    _x, y, _r, _b = box(named(view, "guestButton"))
    assert abs(y - box(named(view, "playButton"))[1]) < 60    # on the row with play
    press(view, Qt.Key.Key_Return)
    assert toggles == [1] and screen(view) == "now"
    named(view, "now").setProperty("guestOn", True)           # as if guest mode were on
    pump(0.1)
    named(view, "guestButton").forceActiveFocus()
    press(view, Qt.Key.Key_Return)
    assert screen(view) == "guests" and toggles == [1]
    assert problems(messages) == []


async def test_the_guest_qr_sits_bottom_right_on_now_playing_and_up_next_stays_up_top(ui):
    view, ctl, messages = ui
    give_words_and_a_queue(ctl)
    ctl.lyricsShown = True
    go(view, "now")
    guest_mode_on(view)
    qr, up_next, words = named(view, "qrCard"), named(view, "upNext"), named(view, "words")
    _x0, _y0, x1, y1 = box(qr)
    assert x1 > 1800 and y1 > 1000                    # the bottom-right corner
    assert box(up_next)[1] < 200                      # Up Next stays at the top
    assert apart(qr, words) and apart(qr, named(view, "volumeButton"))
    assert apart(qr, named(view, "partyButton"))
    left, _t, right, _b = box(words)
    assert right - left > 1500                        # the words keep their width
    go(view, "queue")                                 # elsewhere it stays top-right
    assert box(named(view, "qrCard"))[1] < 100
    x0, y0, _x1, _y1 = box(named(view, "qrCard"))     # drawn soft white, not glaring white
    paper = view.grabWindow().pixelColor(int(x0) + 40, int(y0) + 8)
    assert paper.name() == "#dcd9d2"
    if SHOTS:
        go(view, "now")
        view.grabWindow().save(str(Path(SHOTS) / "now-qr-corner.png"))
    assert problems(messages) == []


async def test_switching_lyrics_off_hides_the_button_and_the_words(ui):
    view, ctl, messages = ui
    ctl.lyricsShown = True
    go(view, "now")
    press(view, Qt.Key.Key_Right, 3)
    assert "lyricsButton" in focus_path(view)
    ctl.lyricsEnabled = False
    pump(0.3)
    assert named(view, "words").property("visible") is False
    assert view.activeFocusItem() is not None and "lyricsButton" not in focus_path(view)
    go(view, "lyrics")                         # no such screen any more: stays put
    assert screen(view) == "now"
    assert problems(messages) == []


async def test_search_shows_rows_of_cards(ui):
    view, ctl, messages = ui
    from couchside.core.library import MediaCard
    cards = [MediaCard(key=f"x://t/{i}", kind="track", title=f"Song {i}", subtitle="Someone",
                       image_url=None, uri=f"x://t/{i}") for i in range(4)]
    go(view, "search")
    ctl._set_library([("Tracks", cards), ("Albums", cards[:2])])
    pump(0.3)
    results = named(view, "results")
    assert results.property("count") == 2      # one row per kind
    press(view, Qt.Key.Key_Down)               # from the box to the first card
    first = view.activeFocusItem()
    assert "results" in focus_path(view)
    press(view, Qt.Key.Key_Right)
    assert view.activeFocusItem() is not first and "results" in focus_path(view)
    press(view, Qt.Key.Key_Down)
    assert results.property("currentIndex") == 1
    press(view, Qt.Key.Key_Up, 2)
    assert "searchBox" in focus_path(view)
    if SHOTS:
        view.grabWindow().save(str(Path(SHOTS) / "search-cards.png"))
    assert problems(messages) == []


async def test_visualizer_modes_follow_left_and_right(ui):
    view, ctl, _messages = ui
    ctl.visualizerMode = "radial"
    go(view, "visualizer")
    assert "mode-radial" in focus_path(view)
    press(view, Qt.Key.Key_Right)
    assert ctl.visualizerMode == "flow"
    press(view, Qt.Key.Key_Right, 2)
    assert ctl.visualizerMode == "edge"
    press(view, Qt.Key.Key_Right, 5)
    assert ctl.visualizerMode == "off"         # stops at the last choice (Party is on Now Playing)
    press(view, Qt.Key.Key_Left)
    assert ctl.visualizerMode == "edge"
    press(view, Qt.Key.Key_Up)
    assert "edgesChip" in focus_path(view)
    press(view, Qt.Key.Key_Return)
    assert ctl.visualizerEdges is True         # edge lights over every picture
    press(view, Qt.Key.Key_Return)
    assert ctl.visualizerEdges is False
    press(view, Qt.Key.Key_Up)
    assert "coloursChip" in focus_path(view)
    press(view, Qt.Key.Key_Up)
    assert "beatChip" in focus_path(view)
    before = ctl.visualizerIntensity
    press(view, Qt.Key.Key_Right, 2)
    assert ctl.visualizerIntensity == pytest.approx(before + 0.1)
    press(view, Qt.Key.Key_Up)
    assert "sourceChip" in focus_path(view)
    press(view, Qt.Key.Key_Up)
    assert "tab-now" in focus_path(view)       # no tab of its own: the bar opens on the first
    back(view)
    back(view)
    assert screen(view) == "now"               # Back returns to where it was opened


async def test_the_visualizer_button_opens_the_visualizer(ui):
    view, ctl, _messages = ui
    ctl.visualizerMode = "bars"
    go(view, "now")
    press(view, Qt.Key.Key_Right, 4)           # play, next, volume, lyrics, visualizer
    assert "visualizerButton" in focus_path(view)
    press(view, Qt.Key.Key_Return)
    assert screen(view) == "visualizer" and ctl.visualizerMode == "bars"


async def test_typing_on_now_playing_opens_search_with_the_letters(ui):
    view, _ctl, _messages = ui
    go(view, "now")
    QTest.keyClick(view, Qt.Key.Key_A)
    pump(0.2)
    assert screen(view) == "search" and problems(_messages) == []


async def test_the_warning_button_opens_the_logs(ui):
    from couchside.core.health import Problem
    view, ctl, messages = ui
    chip = named(view, "problemChip")
    assert chip.property("visible") is False
    ctl._problems = [Problem("speaker-crashing", "This TV's speaker keeps stopping (exit code 1)")]
    ctl.healthChanged.emit()
    pump(0.2)
    assert chip.property("visible") is True
    go(view, "now")
    press(view, Qt.Key.Key_Up)                 # the bar: Left to the warning, first in line
    press(view, Qt.Key.Key_Left, 3)
    assert "problemChip" in focus_path(view)
    press(view, Qt.Key.Key_Return)
    pump(0.3)
    assert screen(view) == "logs" and "restartSpeaker" in focus_path(view)
    press(view, Qt.Key.Key_Down)
    assert "logPanel" in focus_path(view)
    press(view, Qt.Key.Key_Up)
    assert "restartSpeaker" in focus_path(view)
    if SHOTS:
        view.grabWindow().save(str(Path(SHOTS) / "logs.png"))
    back(view)
    assert screen(view) == "now"
    assert problems(messages) == []


def texts_on_screen(view):
    from PySide6.QtQuick import QQuickItem
    return {item.property("text") for item in view.rootObject().findChildren(QQuickItem)
            if item.isVisible() and isinstance(item.property("text"), str)}


async def test_a_speaker_held_for_a_video_app_is_off_not_wrong(ui, monkeypatch):
    from couchside.core.connection import ConnState
    from couchside.sendspin.runner import build_id
    view, ctl, messages = ui
    now = {"t": 1000.0}
    monkeypatch.setattr(ctl, "_sendspin_status",
                        lambda: {"state": "held", "reason": "stremio", "build": build_id()})
    monkeypatch.setattr(ctl, "_sendspin_running", lambda: True)
    monkeypatch.setattr(ctl, "_clock", lambda: now["t"])
    monkeypatch.setattr(ctl, "_start_local_sendspin", lambda: pytest.fail("started a second supervisor"))
    ctl.conn.state = ConnState.CONNECTED
    ctl.playback.local_player_found = False      # Music Assistant lost the player while it's off
    go(view, "now")
    for _ in range(3):                           # well past the 15 s a missing player waits
        ctl._check_health()
        now["t"] += 30
    pump(0.2)
    assert named(view, "problemChip").property("visible") is False
    assert "This TV's speaker is off while a video app is in front" in texts_on_screen(view)
    go(view, "logs")
    pump(0.2)
    on_screen = texts_on_screen(view)
    assert "This TV's speaker is off while a video app is in front" in on_screen
    assert "Something's wrong" not in on_screen
    if SHOTS:
        view.grabWindow().save(str(Path(SHOTS) / "logs-held.png"))
    assert problems(messages) == []


async def test_the_tabs_sit_in_the_middle_of_the_screen(ui):
    view, ctl, _messages = ui
    row = named(view, "tabRow")
    from PySide6.QtCore import QPointF
    centre = row.mapToScene(QPointF(row.property("width") / 2, 0)).x()
    assert abs(centre - view.width() / 2) < 2
    ctl.toggleGuestMode()                      # the QR card doesn't push them aside
    pump(0.3)
    centre = row.mapToScene(QPointF(row.property("width") / 2, 0)).x()
    assert abs(centre - view.width() / 2) < 2


async def test_settings_change_music_assistants_crossfade(ui, monkeypatch):
    view, ctl, messages = ui
    from couchside.core.crossfade import Crossfade
    sent = []

    async def fake_load(client, qid):
        return Crossfade(True, "standard_crossfade", "smart_crossfade", 8)

    async def fake_seconds(client, seconds):
        sent.append(seconds)
        return True
    monkeypatch.setattr("couchside.ui.controller.crossfade.load", fake_load)
    monkeypatch.setattr("couchside.ui.controller.crossfade.set_seconds", fake_seconds)
    monkeypatch.setattr(ctl, "_queue_id", lambda: "q")
    async def settle():
        for _ in range(5):
            await asyncio.sleep(0)
        pump(0.1)
    go(view, "settings")
    await settle()
    named(view, "setupPage").setProperty("category", 2)      # This speaker
    pump(0.1)
    row = named(view, "crossfadeLengthRow")
    assert row.property("visible") is True
    assert ctl.crossfadeKnown is True and row.property("value") == "8 s"
    row.forceActiveFocus()
    press(view, Qt.Key.Key_Right)
    await settle()
    assert sent == [9] and row.property("value") == "9 s"
    press(view, Qt.Key.Key_Left)
    await settle()
    press(view, Qt.Key.Key_Left)
    await settle()
    assert sent == [9, 8, 7] and "crossfadeLengthRow" in focus_path(view)   # Left adjusts, stays put
    press(view, Qt.Key.Key_Up, 2)
    assert "crossfadeRow" in focus_path(view)
    assert problems(messages) == []


async def test_the_server_question_is_answered_with_the_remote(ui):
    """Another Music Assistant address was found: the question covers everything, Not now has
    the focus, Left/Right move between the two answers, Back is Not now."""
    import json

    from couchside.core.server_binding import ServerQuestion
    view, ctl, messages = ui
    go(view, "queue")
    ask = ServerQuestion(old_url="http://192.0.2.10:8095", new_url="http://192.0.2.20:8095", same_id=False)
    ctl._set_server_question(ask)
    pump(0.2)
    question = named(view, "serverQuestion")
    assert question.property("visible") is True
    assert "serverQuestionNo" in focus_path(view)
    assert named(view, "serverQuestionNo").property("text") == "Not now"
    press(view, Qt.Key.Key_Right)
    assert "serverQuestionYes" in focus_path(view)
    press(view, Qt.Key.Key_Down)               # nothing behind it reacts
    assert "serverQuestionYes" in focus_path(view)
    press(view, Qt.Key.Key_Left)
    assert "serverQuestionNo" in focus_path(view)
    back(view)                                 # Back = Not now
    assert question.property("visible") is False and not ctl.serverQuestionShown
    assert screen(view) == "queue" and view.activeFocusItem() is not None
    assert "http://192.0.2.20:8095" in ctl._declined_addresses

    ctl._set_server_question(ask)
    pump(0.2)
    press(view, Qt.Key.Key_Right)
    press(view, Qt.Key.Key_Return)             # Use this address
    pump(0.1)
    assert question.property("visible") is False
    stored = json.loads((Path(os.environ["XDG_CONFIG_HOME"]) / "couchside/token_server.json").read_text())
    assert stored["base_url"] == "http://192.0.2.20:8095"
    assert not problems(messages)


@pytest.mark.parametrize("key", [Qt.Key.Key_Escape, Qt.Key.Key_Back])
async def test_shell_on_its_own_goes_back_with_its_shortcut(ui, key):
    view, _ctl, _messages = ui
    go(view, "queue")
    press(view, key)
    assert screen(view) == "now"


async def test_the_app_window_can_switch_shells_back_shortcut_off(ui):
    """App.qml does: there KDE Bigscreen UI's BackHandler calls goBack, so one press never
    runs it twice (tests/real_library/back_keys.py checks that path)."""
    view, _ctl, _messages = ui
    view.rootObject().setProperty("backShortcut", False)
    go(view, "queue")
    press(view, Qt.Key.Key_Escape)
    press(view, Qt.Key.Key_Back)
    assert screen(view) == "queue"
    back(view)                                  # goBack itself is unchanged
    assert screen(view) == "now"
