"""Which QML file may import what. Shell.qml and everything under it load with the PyPI wheel
in the QML tests, which has neither Kirigami nor KDE Bigscreen UI; only the window (App.qml)
imports them, and the entry file (Main.qml) needs Qt Quick only, so it can say when they are
missing."""

import re
from pathlib import Path

QML = Path(__file__).parents[2] / "src/couchside/ui/qml"


def imports(name: str) -> list[str]:
    return re.findall(r"^import\s+(\S+)", (QML / name).read_text(), re.MULTILINE)


def test_only_the_window_imports_kirigami_and_kde_bigscreen_ui():
    for path in sorted(QML.glob("*.qml")):
        kde = [m for m in imports(path.name) if m.startswith("org.kde")]
        if path.name == "App.qml":
            assert kde == ["org.kde.kirigami", "org.kde.bigscreen.ui"]
        else:
            assert kde == [], path.name


def test_the_entry_file_needs_qt_quick_only():
    assert imports("Main.qml") == ["QtQuick", "QtQuick.Window"]
    assert '"App.qml"' in (QML / "Main.qml").read_text()


def test_the_window_uses_only_back_handler_from_the_library():
    text = (QML / "App.qml").read_text()
    assert "import org.kde.bigscreen.ui as BigscreenUI" in text
    assert set(re.findall(r"BigscreenUI\.(\w+)", text)) == {"BackHandler"}
    assert "BigscreenUI.BackHandler.onActivated: shell.goBack()" in text
    assert "Kirigami.ApplicationWindow {" in text           # not upstream's ApplicationWindow


def test_the_window_switches_shells_own_back_shortcut_off():
    assert "backShortcut: false" in (QML / "App.qml").read_text()
    shell = (QML / "Shell.qml").read_text()
    assert 'Shortcut { sequences: ["Back", "Esc"]; enabled: shell.backShortcut;' in shell
