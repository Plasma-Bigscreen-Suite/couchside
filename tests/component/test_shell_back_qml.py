"""Shell.qml's own Back shortcut, with the stand-in controller (tests/qml/FakeApp.qml): on by
default, so Shell works on its own; off in the app's window (App.qml), where KDE Bigscreen UI's
BackHandler calls goBack instead (tests/real_library/back_keys.py)."""

import time
from pathlib import Path

import pytest

pytest.importorskip("PySide6.QtQuick")
from PySide6.QtCore import Q_ARG, QCoreApplication, QMetaObject, Qt, QUrl
from PySide6.QtQml import QQmlComponent
from PySide6.QtQuick import QQuickItem, QQuickView
from PySide6.QtTest import QTest

HERE = Path(__file__).parents[1]
SHELL = HERE.parent / "src/couchside/ui/qml/Shell.qml"


def pump(seconds=0.1):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        QCoreApplication.processEvents()
        time.sleep(0.005)


@pytest.fixture
def shell(qt_app):
    view = QQuickView()
    view.resize(1280, 720)
    view.setResizeMode(QQuickView.ResizeMode.SizeRootObjectToView)
    fake = QQmlComponent(view.engine(), QUrl.fromLocalFile(str(HERE / "qml/FakeApp.qml")))
    app = fake.create()
    view.rootContext().setContextProperty("app", app)
    view.setSource(QUrl.fromLocalFile(str(SHELL)))
    assert view.status() == QQuickView.Status.Ready, view.errors()
    view.show()
    view.requestActivate()
    pump(0.2)
    yield view
    view.close()


def go(view, screen):
    QMetaObject.invokeMethod(view.rootObject(), "go", Q_ARG("QVariant", screen))
    pump()


def press(view, key):
    QTest.keyClick(view, key)
    pump()


def test_the_back_shortcut_is_on_by_default(shell):
    assert shell.rootObject().property("backShortcut") is True
    go(shell, "settings")
    press(shell, Qt.Key.Key_Escape)
    assert shell.rootObject().property("screen") == "now"
    press(shell, Qt.Key.Key_Back)                       # Now Playing: asks to exit
    assert shell.rootObject().findChild(QQuickItem, "exitConfirm").isVisible()


def test_with_the_shortcut_off_back_keys_do_nothing_in_shell_itself(shell):
    shell.rootObject().setProperty("backShortcut", False)
    go(shell, "settings")
    for key in (Qt.Key.Key_Escape, Qt.Key.Key_Back):
        press(shell, key)
    assert shell.rootObject().property("screen") == "settings"
