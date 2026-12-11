"""Main.qml, the file `couchside` loads: it opens the window (App.qml) and, when that cannot be
loaded, shows a message instead of nothing. Runs with the PyPI wheel, which has neither Kirigami
nor KDE Bigscreen UI, so the real window is never loaded here: fixtures stand in for it. The
real window with the real library is checked in the Flatpak (tests/real_library/back_keys.py,
run by tests/integration/test_flatpak.py)."""

import os
import time
from pathlib import Path

import pytest

pytest.importorskip("PySide6.QtQuick")
from PySide6.QtCore import QCoreApplication, QPoint, Qt, QUrl, qInstallMessageHandler
from PySide6.QtQml import QQmlComponent, QQmlEngine
from PySide6.QtQuick import QQuickWindow
from PySide6.QtTest import QTest

QML = Path(__file__).parents[2] / "src/couchside/ui/qml"
SHOTS = os.environ.get("COUCHSIDE_SHOTS")   # a directory: save a picture of the message there
LINE = "Couchside cannot open its window"

NEEDS_LIBRARY = """import QtQuick
import QtQuick.Window
import org.kde.bigscreen.ui as BigscreenUI
Window { visible: true; BigscreenUI.BackHandler.onActivated: {} }
"""
NEEDS_KIRIGAMI = """import QtQuick
import org.kde.kirigami as Kirigami
Kirigami.ApplicationWindow { visible: true }
"""
LOADS = """import QtQuick
import QtQuick.Window
Window { objectName: "fixtureWindow"; visible: true; width: 640; height: 360 }
"""


def pump(seconds=0.05):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        QCoreApplication.processEvents()
        time.sleep(0.005)


class Entry:
    """Main.qml made in an engine of its own, with `appSource` pointing where a test wants."""

    def __init__(self, app_source: Path | None, import_paths=()):
        self.messages = []
        self._previous = qInstallMessageHandler(lambda _m, _c, text: self.messages.append(text))
        self.engine = QQmlEngine()
        for path in import_paths:
            self.engine.addImportPath(str(path))
        self.quits = 0
        self.engine.quit.connect(self._quit)
        self.component = QQmlComponent(self.engine, QUrl.fromLocalFile(str(QML / "Main.qml")))
        props = {} if app_source is None else {"appSource": QUrl.fromLocalFile(str(app_source))}
        self.root = self.component.createWithInitialProperties(props)
        assert self.root is not None, self.component.errors()
        self.window = self.root.property("window")
        pump(0.1)

    def _quit(self):
        self.quits += 1

    def activate(self):
        self.window.requestActivate()
        end = time.monotonic() + 3
        while not self.window.isActive() and time.monotonic() < end:
            pump(0.02)
        assert self.window.isActive()

    def text(self, name):
        stack = [self.window.contentItem()]
        while stack:
            item = stack.pop()
            if item.objectName() == name:
                return item.property("text")
            stack.extend(item.childItems())
        return None

    def lines(self):
        return [m for m in self.messages if m.startswith(LINE)]

    def close(self):
        if self.window is not None:
            self.window.close()
        self.root.deleteLater()
        pump(0.05)
        qInstallMessageHandler(self._previous)


@pytest.fixture
def entry(qt_app):
    made = []

    def make(app_source, import_paths=()):
        e = Entry(app_source, import_paths)
        made.append(e)
        return e
    yield make
    for e in made:
        e.close()


def fixture(tmp_path, text, name="Window.qml"):
    path = tmp_path / name
    path.write_text(text)
    return path


def module(tmp_path, files):
    """A module named org.kde.bigscreen.ui under tmp_path/imports, made of `files`."""
    folder = tmp_path / "imports/org/kde/bigscreen/ui"
    folder.mkdir(parents=True)
    for name, content in files.items():
        (folder / name).write_bytes(content if isinstance(content, bytes) else content.encode())
    return tmp_path / "imports"


def assert_message(e, names):
    assert e.root.property("failed") is True
    assert isinstance(e.window, QQuickWindow) and e.window.objectName() == "missingPart"
    assert e.window.isVisible() and e.window.visibility() == QQuickWindow.Visibility.FullScreen
    what = e.text("missingWhat")
    assert what.startswith(names) and "Music keeps playing on this TV." in what, what
    lines = e.lines()
    assert len(lines) == 1, e.messages                       # one line in the log
    assert names in lines[0] and "flatpak update --user io.github.shreyasajj.Couchside" in lines[0]


def test_the_window_loads_and_no_message_is_shown(entry, tmp_path):
    e = entry(fixture(tmp_path, LOADS))
    assert e.root.property("failed") is False
    assert e.window.objectName() == "fixtureWindow" and e.window.isVisible()
    assert e.lines() == []


def test_the_real_window_cannot_load_with_the_wheel_and_says_so(entry):
    """The wheel has no Kirigami (and no Bigscreen UI): App.qml fails, the message shows."""
    e = entry(None)
    assert e.root.property("appSource").toLocalFile() == str(QML / "App.qml")
    assert_message(e, "Kirigami (org.kde.kirigami)")


def test_a_missing_library_names_kde_bigscreen_ui(entry, tmp_path):
    e = entry(fixture(tmp_path, NEEDS_LIBRARY))
    assert_message(e, "KDE Bigscreen UI (org.kde.bigscreen.ui)")
    assert 'module "org.kde.bigscreen.ui" is not installed' in e.lines()[0]


def test_a_library_without_back_handler_does_not_fit(entry, tmp_path):
    """A module of that name whose API moved: it has types, but no BackHandler."""
    imports = module(tmp_path, {"qmldir": "module org.kde.bigscreen.ui\nButton 1.0 Button.qml\n",
                                "Button.qml": "import QtQuick\nItem {}\n"})
    e = entry(fixture(tmp_path, NEEDS_LIBRARY), [imports])
    assert_message(e, "KDE Bigscreen UI (org.kde.bigscreen.ui)")


def test_a_library_built_for_another_qt_does_not_fit(entry, tmp_path):
    """A plugin that cannot be loaded, as one built against another Qt."""
    imports = module(tmp_path, {"qmldir": "module org.kde.bigscreen.ui\nplugin bigscreenuiplugin\n",
                                "libbigscreenuiplugin.so": b"\x7fELF built for another Qt\n"})
    e = entry(fixture(tmp_path, NEEDS_LIBRARY), [imports])
    assert_message(e, "KDE Bigscreen UI (org.kde.bigscreen.ui)")


def test_missing_kirigami_is_named_as_such(entry, tmp_path):
    e = entry(fixture(tmp_path, NEEDS_KIRIGAMI))
    assert_message(e, "Kirigami (org.kde.kirigami)")


@pytest.mark.parametrize("key", [Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Select, Qt.Key.Key_Space,
                                 Qt.Key.Key_Escape, Qt.Key.Key_Back])
def test_ok_or_back_closes_the_message(entry, tmp_path, key):
    e = entry(fixture(tmp_path, NEEDS_LIBRARY))
    e.activate()
    QTest.keyClick(e.window, key)
    pump()
    assert e.quits == 1


def test_other_keys_leave_the_message_open(entry, tmp_path):
    e = entry(fixture(tmp_path, NEEDS_LIBRARY))
    e.activate()
    for key in (Qt.Key.Key_Down, Qt.Key.Key_Up, Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Backspace,
                Qt.Key.Key_A):
        QTest.keyClick(e.window, key)
    pump()
    assert e.quits == 0


@pytest.mark.parametrize("button", [Qt.MouseButton.LeftButton, Qt.MouseButton.BackButton])
def test_a_click_or_the_mouse_back_button_closes_the_message(entry, tmp_path, button):
    e = entry(fixture(tmp_path, NEEDS_LIBRARY))
    e.activate()
    QTest.mouseClick(e.window, button, Qt.KeyboardModifier.NoModifier,
                     QPoint(e.window.width() // 2, e.window.height() // 2))
    pump()
    assert e.quits == 1


def test_the_message_is_drawn_in_couchsides_colours(entry, tmp_path):
    e = entry(fixture(tmp_path, NEEDS_LIBRARY))
    e.window.setVisibility(QQuickWindow.Visibility.Windowed)
    e.window.resize(1920, 1080)
    pump(0.2)
    image = e.window.grabWindow()
    assert image.pixelColor(5, 5).name() == "#07070b"            # Theme.bg, edge to edge
    if SHOTS:
        image.save(str(Path(SHOTS) / "missing-library.png"))
