"""Back through the real window (App.qml, loaded by Main.qml) with KDE Bigscreen UI's BackHandler.

The PyPI wheel the other tests use cannot load the library or Kirigami (two Qt builds in one
process), so this runs only where PySide6, Kirigami and the library come from the same Qt:
inside the Flatpak (tests/integration/test_flatpak.py runs it in the installed app), or on a
machine with a system PySide6 and a system install of the library. Not collected by pytest.

    python3 tests/real_library/back_keys.py            # the checks; exit status 1 on a failure
    python3 tests/real_library/back_keys.py --observe  # only print what each case leads to (JSON)
    python3 tests/real_library/back_keys.py --qml DIR --window Main.qml --observe
                                                        # the same cases on another checkout

`--observe` also works on a checkout from before the library (its Main.qml is the window, with
Back as a Shortcut), which is how the before/after table in the pull request was made.
Offscreen, with synthetic keys. A held key is imitated by key events with the repeat flag sent
to the window; they reach both the BackHandler and a window Shortcut (measured), but they are
not what a real remote sends, so held keys stay a check on the TV.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")
os.environ.setdefault("QT_QUICK_CONTROLS_STYLE", "org.kde.desktop")   # what app.py sets

from PySide6.QtCore import (
    Q_ARG,
    QCoreApplication,
    QEvent,
    QMetaObject,
    QPoint,
    Qt,
    QUrl,
    qInstallMessageHandler,
)
from PySide6.QtGui import QGuiApplication, QKeyEvent
from PySide6.QtQml import QQmlApplicationEngine, QQmlComponent
from PySide6.QtQuick import QQuickWindow
from PySide6.QtTest import QTest

HERE = Path(__file__).resolve().parent
FAKE_APP = HERE.parent / "qml" / "FakeApp.qml"


def default_qml() -> Path:
    try:
        import couchside.ui
        return Path(couchside.ui.__file__).parent / "qml"
    except ImportError:
        return HERE.parents[1] / "src/couchside/ui/qml"


def pump(seconds: float = 0.05) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        QCoreApplication.processEvents()
        time.sleep(0.003)


def wait(cond, seconds: float = 5.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        QCoreApplication.processEvents()
        if cond():
            return True
        time.sleep(0.003)
    return cond()


def items(root):
    yield root
    for child in root.childItems():
        yield from items(child)


class Couch:
    """One Couchside window on a stand-in controller (tests/qml/FakeApp.qml)."""

    def __init__(self, qml: Path, entry: str, messages: list[str], import_paths=(), app_source=None):
        self.messages = messages
        self.engine = QQmlApplicationEngine()
        for path in import_paths:
            self.engine.addImportPath(str(path))
        self.quits = 0                                   # Qt.quit() calls (no event loop runs here)
        self.engine.quit.connect(self._quit)
        self._fake = QQmlComponent(self.engine, QUrl.fromLocalFile(str(FAKE_APP)))
        self.app = self._fake.create()
        assert self.app is not None, self._fake.errors()
        self.engine.rootContext().setContextProperty("app", self.app)
        if app_source is not None:
            self.engine.setInitialProperties({"appSource": QUrl.fromLocalFile(str(app_source))})
        self.engine.load(QUrl.fromLocalFile(str(qml / entry)))
        roots = self.engine.rootObjects()
        assert roots, "nothing loaded"
        self.root = roots[0]
        # a checkout from before the library: Main.qml is the window; now Main.qml makes it
        self.window = self.root if isinstance(self.root, QQuickWindow) else self.root.property("window")
        assert isinstance(self.window, QQuickWindow), "no window"
        assert wait(self.window.isVisible, 5), "the window is not shown"
        self.window.requestActivate()
        assert wait(self.window.isActive, 5), "the window never became active"
        self.shell = next((i for i in items(self.window.contentItem()) if i.property("backTo") is not None),
                          None)
        pump(0.3)

    def _quit(self):
        self.quits += 1

    def close(self):
        self.window.close()
        for root in self.engine.rootObjects():
            root.deleteLater()
        self.engine.deleteLater()
        pump(0.1)

    # --- finding things ---------------------------------------------------------------
    def named(self, name):
        return next((i for i in items(self.window.contentItem()) if i.objectName() == name), None)

    def of_type(self, prefix):
        return next((i for i in items(self.window.contentItem())
                     if i.metaObject().className().startswith(prefix)), None)

    def call(self, obj, method, *args):
        QMetaObject.invokeMethod(obj, method, *[Q_ARG("QVariant", a) for a in args])
        pump(0.15)

    def go(self, screen):
        self.call(self.shell, "go", screen)

    def page(self):
        if self.shell.property("screen") == "now":
            return self.named("now")
        loader = next(i for i in items(self.window.contentItem())
                      if i.metaObject().className() == "QQuickLoader" and i.parentItem() is not None
                      and i.parentItem().objectName() == "content")
        return loader.property("item")

    # --- keys and buttons ---------------------------------------------------------------
    def key(self, key, modifiers=Qt.KeyboardModifier.NoModifier):
        QTest.keyClick(self.window, key, modifiers)
        pump(0.15)

    def press_only(self, key):
        QTest.keyPress(self.window, key)
        pump(0.15)

    def release(self, key):
        QTest.keyRelease(self.window, key)
        pump(0.15)

    def held(self, key, repeats=3):
        """A first press and then repeats, as a held key sends them (straight to the window)."""
        for i in range(repeats + 1):
            QCoreApplication.sendEvent(self.window, QKeyEvent(QEvent.Type.KeyPress, key,
                                                               Qt.KeyboardModifier.NoModifier, "", i > 0))
            pump(0.05)
        QCoreApplication.sendEvent(self.window, QKeyEvent(QEvent.Type.KeyRelease, key,
                                                           Qt.KeyboardModifier.NoModifier))
        pump(0.15)

    def mouse(self, press: bool, button=Qt.MouseButton.BackButton):
        centre = QPoint(self.window.width() // 2, self.window.height() // 2)
        send = QTest.mousePress if press else QTest.mouseRelease
        send(self.window, button, Qt.KeyboardModifier.NoModifier, centre)
        pump(0.15)

    # --- what the user sees ------------------------------------------------------------
    def state(self) -> str:
        shown = [name for name, item in (
            ("exit", self.named("exitConfirm")), ("sheet", self.of_type("ActionSheet")),
            ("editor", self.of_type("GroupEditor")), ("pairing", self.of_type("PairingOverlay")),
            ("admin", self.of_type("AdminCodeOverlay")), ("question", self.of_type("ServerQuestion")))
            if item is not None and item.isVisible()]
        volume = self.of_type("VolumePopup")
        if volume is not None and volume.isVisible() and volume.property("interactive"):
            shown.append("volume")
        now = self.named("now")
        if now is not None and now.property("partyMode"):
            shown.append("party")
        focus = self.window.activeFocusItem()
        where = "none"
        if focus is not None:
            kind = focus.metaObject().className()
            if "TextField" in kind or "TextInput" in kind:
                where = "text"
            elif self._under(focus, "topBar"):
                where = "bar"
            elif self._under(focus, "content"):
                where = "screen"
            elif not self._is_in(focus, self.shell):
                where = "outside"
            else:
                where = "overlay"
        return "/".join([self.shell.property("screen"), "+".join(shown) or "-", where])

    @staticmethod
    def _is_in(item, ancestor):
        while item is not None:
            if item is ancestor:
                return True
            item = item.parentItem()
        return False

    def _under(self, item, name):
        while item is not None:
            if item.objectName() == name:
                return True
            item = item.parentItem()
        return False

    def calls(self, name):
        calls = self.app.property("calls")
        calls = calls.toVariant() if hasattr(calls, "toVariant") else calls
        return [c for c in calls if c[0] == name]


# === the cases ============================================================================
# Each returns the state after the keys (see Couch.state): screen/overlays/where focus is.

def case_escape_on_a_tab_goes_to_now_playing(c):
    c.go("queue")
    c.key(Qt.Key.Key_Escape)
    return c.state()


def case_back_key_on_a_tab_goes_to_now_playing(c):
    c.go("search")
    c.key(Qt.Key.Key_Back)
    return c.state()


def case_back_on_now_playing_asks_to_exit(c):
    c.key(Qt.Key.Key_Back)
    return c.state() + " cancel-focused=" + str(c.window.activeFocusItem().objectName() == "exitCancel")


def case_back_answers_the_exit_question_no(c):
    c.key(Qt.Key.Key_Escape)
    c.key(Qt.Key.Key_Escape)
    return c.state()


def case_two_screens_deep_back_returns_one_at_a_time(c):
    c.go("queue")
    c.go("settings")
    c.go("guests")
    path = [c.state()]
    for _ in range(3):
        c.key(Qt.Key.Key_Escape)
        path.append(c.state())
    return " > ".join(path)


def case_logs_from_settings(c):
    c.go("settings")
    c.go("logs")
    c.key(Qt.Key.Key_Back)
    return c.state()


def case_visualizer_with_its_controls_away(c):
    c.go("visualizer")
    c.page().setProperty("chromeHidden", True)
    pump(0.1)
    c.key(Qt.Key.Key_Escape)
    return c.state()


def case_empty_queue(c):
    c.app.setProperty("queueRows", [])
    c.go("queue")
    c.key(Qt.Key.Key_Escape)
    return c.state()


def case_action_sheet_open(c):
    c.go("queue")
    c.call(c.of_type("ActionSheet"), "open", "Song", [{"id": "a", "label": "Play next"}],
           c.window.activeFocusItem(), None)
    before = c.state()
    c.key(Qt.Key.Key_Escape)
    return before + " > " + c.state()


def case_group_editor_open(c):
    c.go("speakers")
    c.call(c.of_type("GroupEditor"), "open", "", [], c.window.activeFocusItem())
    before = c.state()
    c.key(Qt.Key.Key_Back)
    return before + " > " + c.state()


def case_volume_popup_open(c):
    popup = c.of_type("VolumePopup")
    popup.setProperty("opener", c.window.activeFocusItem())     # the volume button, in the app
    c.call(popup, "open", True)
    before = c.state()
    c.key(Qt.Key.Key_Escape)
    return before + " > " + c.state()


def case_pairing_code_shown(c):
    c.app.setProperty("pairingCode", "4821")
    pump(0.2)
    before = c.state()
    c.key(Qt.Key.Key_Escape)
    return before + " > " + c.state()


def case_admin_code_shown(c):
    c.app.setProperty("adminCode", "123456")
    pump(0.2)
    before = c.state()
    c.key(Qt.Key.Key_Escape)
    return before + " > closeAdminCode x" + str(len(c.calls("closeAdminCode")))


def case_server_question_shown(c):
    c.app.setProperty("serverQuestionShown", True)
    pump(0.2)
    before = c.state()
    c.key(Qt.Key.Key_Back)
    answers = [c[1] for c in c.calls("answerServerQuestion")]
    return before + " > " + c.state() + " answers=" + json.dumps(answers)


def case_party_mode(c):
    c.call(c.named("now"), "enterParty")
    before = c.state()
    c.key(Qt.Key.Key_Escape)
    return before + " > " + c.state()


def case_typing_in_search(c):
    c.go("search")
    c.call(c.page(), "startEditing")
    before = c.state()
    c.key(Qt.Key.Key_Escape)
    return before + " > " + c.state()


def case_top_bar_focused(c):
    c.go("queue")
    c.call(c.shell, "enterBar")
    before = c.state()
    c.key(Qt.Key.Key_Escape)
    return before + " > " + c.state()


def case_focus_outside_the_shell(c):
    """Focus on an item of the window that is not in the Shell (Kirigami's empty page stack)."""
    c.go("queue")
    c.of_type("PageRow").forceActiveFocus()
    pump(0.1)
    before = c.state()
    c.key(Qt.Key.Key_Escape)
    return before + " > " + c.state()


def case_acts_on_the_press(c):
    c.go("queue")
    c.press_only(Qt.Key.Key_Escape)
    on_press = c.state()
    c.release(Qt.Key.Key_Escape)
    return on_press + " > " + c.state()


def case_held_back_acts_once(c):
    c.go("queue")
    c.held(Qt.Key.Key_Escape, repeats=3)
    return c.state()


def case_mouse_back_button(c):
    c.go("queue")
    c.mouse(press=True)
    pressed = c.state()
    c.mouse(press=False)
    return pressed + " > " + c.state()


def case_shift_escape(c):
    c.go("queue")
    c.key(Qt.Key.Key_Escape, Qt.KeyboardModifier.ShiftModifier)
    return c.state()


def case_ctrl_escape(c):
    c.go("queue")
    c.key(Qt.Key.Key_Escape, Qt.KeyboardModifier.ControlModifier)
    return c.state()


def case_alt_left(c):
    c.go("queue")
    c.key(Qt.Key.Key_Left, Qt.KeyboardModifier.AltModifier)
    return c.state()


def case_backspace(c):
    c.go("queue")
    c.key(Qt.Key.Key_Backspace)
    return c.state()


CASES = {name[5:]: fn for name, fn in globals().items() if name.startswith("case_")}

# What each case leads to with the BackHandler. With the Shortcut before it, four differed:
# held_back_acts_once ("now/exit/overlay": every repeat ran goBack again), mouse_back_button
# (nothing happened), shift_escape and ctrl_escape (nothing happened). The rest were the same.
EXPECTED = {
    "escape_on_a_tab_goes_to_now_playing": "now/-/screen",
    "back_key_on_a_tab_goes_to_now_playing": "now/-/screen",
    "back_on_now_playing_asks_to_exit": "now/exit/overlay cancel-focused=True",
    "back_answers_the_exit_question_no": "now/-/screen",
    "two_screens_deep_back_returns_one_at_a_time":
        "guests/-/screen > settings/-/screen > queue/-/screen > now/-/screen",
    "logs_from_settings": "settings/-/screen",
    "visualizer_with_its_controls_away": "now/-/screen",
    "empty_queue": "now/-/screen",
    "action_sheet_open": "queue/sheet/overlay > queue/-/screen",
    "group_editor_open": "speakers/editor/overlay > speakers/-/screen",
    "volume_popup_open": "now/volume/overlay > now/-/screen",
    "pairing_code_shown": "now/pairing/overlay > now/-/screen",
    "admin_code_shown": "now/admin/overlay > closeAdminCode x1",
    "server_question_shown": "now/question/overlay > now/-/screen answers=[false]",
    "party_mode": "now/party/screen > now/-/screen",
    "typing_in_search": "search/-/text > search/-/screen",
    "top_bar_focused": "queue/-/bar > queue/-/screen",
    "focus_outside_the_shell": "queue/-/outside > now/-/screen",
    "acts_on_the_press": "now/-/screen > now/-/screen",
    "held_back_acts_once": "now/-/screen",
    "mouse_back_button": "queue/-/screen > now/-/screen",
    "shift_escape": "now/-/screen",
    "ctrl_escape": "now/-/screen",
    "alt_left": "queue/-/screen",
    "backspace": "queue/-/screen",
}

_APP: list = []
# A module of that name that does not fit: it has a type, but no BackHandler (as a library
# whose API moved would). A qmldir without any types is no good for this: Qt then still finds
# the real module's attached types behind it (measured with Qt 6.11.3).
UNFIT = {"qmldir": "module org.kde.bigscreen.ui\nButton 1.0 Button.qml\n",
         "Button.qml": "import QtQuick\nItem {}\n"}


def check_entry(qml: Path, messages: list[str]) -> list[tuple[str, bool, str]]:
    """Main.qml with the library (the window opens) and with a module that does not fit."""
    results = []
    del messages[:]
    c = Couch(qml, "Main.qml", messages)
    ok = c.window.objectName() != "missingPart" and c.shell is not None
    results.append(("entry_loads_the_window_with_the_library", ok, c.window.metaObject().className()))
    kirigami = [m for m in messages if "Kirigami Back shortcuts disabled" in m]
    results.append(("kirigami_back_shortcuts_are_off", bool(kirigami), "; ".join(kirigami)))
    bad = [m for m in messages if any(s in m for s in ("ReferenceError", "TypeError", "is not defined",
                                                       "is not a type", "Cannot assign", "Binding loop"))]
    results.append(("no_qml_errors", not bad, "; ".join(bad)))
    c.close()

    # In a process of its own, which has not loaded the real plugin yet.
    with tempfile.TemporaryDirectory() as tmp:
        unfit = Path(tmp) / "org/kde/bigscreen/ui"
        unfit.mkdir(parents=True)
        for name, text in UNFIT.items():
            (unfit / name).write_text(text)
        out = subprocess.run([sys.executable, __file__, "--qml", str(qml), "--unfit", tmp],
                             capture_output=True, text=True, check=False).stdout
    for line in out.splitlines():
        if line.startswith("RESULT "):
            name, ok, detail = json.loads(line[7:])
            results.append((name, ok, detail))
    if not any(r[0] == "a_module_that_does_not_fit_shows_the_message" for r in results):
        results.append(("a_module_that_does_not_fit_shows_the_message", False, out[-2000:]))
    return results


def check_unfit(qml: Path, unfit: str, messages: list[str]) -> None:
    """Run by check_entry in a fresh process, with a module that has no BackHandler first."""
    results = []
    c = Couch(qml, "Main.qml", messages, import_paths=[unfit])
    what = c.named("missingWhat")
    text = what.property("text") if what is not None else ""
    lines = [m for m in messages if m.startswith("Couchside cannot open its window")]
    results.append(("a_module_that_does_not_fit_shows_the_message",
                    c.window.objectName() == "missingPart" and "KDE Bigscreen UI" in text
                    and len(lines) == 1 and "flatpak update --user" in lines[0],
                    text + " | " + "; ".join(lines)))
    c.key(Qt.Key.Key_Down)
    quits_after_down = c.quits
    c.key(Qt.Key.Key_Back)
    results.append(("the_message_closes_on_back_not_on_down", quits_after_down == 0 and c.quits == 1,
                    f"down {quits_after_down}, back {c.quits}"))
    c.close()
    for result in results:
        print("RESULT " + json.dumps(result), flush=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--qml", type=Path, default=None, help="the qml directory (default: the installed app's)")
    ap.add_argument("--window", default="Main.qml")
    ap.add_argument("--observe", action="store_true", help="print what each case leads to, check nothing")
    ap.add_argument("--unfit", help=argparse.SUPPRESS)
    ap.add_argument("cases", nargs="*")
    a = ap.parse_args(argv)
    qml = a.qml or default_qml()
    _APP.append(QGuiApplication.instance() or QGuiApplication(sys.argv[:1]))   # kept alive
    messages: list[str] = []
    qInstallMessageHandler(lambda _m, _c, text: messages.append(text))
    from PySide6 import __version__ as pyside
    from PySide6.QtCore import qVersion
    print(f"PySide6 {pyside}, Qt {qVersion()}, qml {qml}, window {a.window}", flush=True)
    if a.unfit:
        check_unfit(qml, a.unfit, messages)
        return 0

    observed, failures = {}, 0
    for name in a.cases or CASES:
        c = Couch(qml, a.window, messages)
        try:
            observed[name] = CASES[name](c)
        except Exception as error:                      # reported, then counted as a failure
            observed[name] = f"ERROR {type(error).__name__}: {error}"
        finally:
            c.close()
    if a.observe:
        print(json.dumps(observed, indent=1))
        return 0
    results = [(name, got == EXPECTED[name], f"got {got!r}, expected {EXPECTED[name]!r}")
               for name, got in observed.items()]
    if a.window == "Main.qml" and not a.cases:
        results += check_entry(qml, messages)
    for name, ok, detail in results:
        failures += not ok
        print(("PASS " if ok else "FAIL ") + name + ("" if ok else f": {detail}"))
    print(f"{len(results) - failures} passed, {failures} failed", flush=True)
    return 1 if failures else 0

if __name__ == "__main__":
    sys.exit(main())
