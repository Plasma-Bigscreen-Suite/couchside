"""The Flatpak manifest's KDE Bigscreen UI module: built from the suite's pin, before the app."""

import re
from pathlib import Path

ROOT = Path(__file__).parents[2]
MANIFEST = ROOT / "flatpak/io.github.shreyasajj.Couchside.yml"
# plasma-bigscreen-suite's versions.toml, [libraries.bigscreen-ui]: one commit for the suite
SUITE_PIN = "ef7d939b8de6485ae2a64a7bce21182cd7991df6"


def modules() -> dict[str, str]:
    """Each top-level module of the manifest by name, as its text."""
    body = MANIFEST.read_text().split("\nmodules:\n", 1)[1]
    blocks = re.split(r"\n(?=  - )", "\n" + body)
    found = {}
    for block in blocks:
        name = re.match(r"\s*- (?:name: )?(\S+)", block)
        if name:
            found[name.group(1)] = block
    return found


def test_bigscreen_ui_is_built_from_the_suites_pin():
    block = modules()["bigscreen-ui"]
    assert "type: git" in block
    assert "url: https://invent.kde.org/libraries/bigscreen-ui.git" in block
    assert re.findall(r"commit: (\S+)", block) == [SUITE_PIN]
    assert "branch:" not in block and "tag:" not in block
    assert "buildsystem: cmake-ninja" in block and "-DBUILD_TESTING=OFF" in block


def test_bigscreen_ui_is_built_before_the_app_and_ships_its_licence():
    names = list(modules())
    assert names.index("bigscreen-ui") < names.index("couchside")
    block = modules()["bigscreen-ui"]
    assert "share/licenses/${FLATPAK_ID}/bigscreen-ui LICENSES/*.txt" in block


def test_the_comment_says_the_commit_is_a_copy_of_the_suites_pin():
    comment = MANIFEST.read_text().split("  - name: bigscreen-ui")[0].rsplit("\n\n", 1)[1]
    assert "copy of the suite's pin" in comment and "versions.toml" in comment
    assert "plasma-bigscreen-suite#29" in comment and "LGPL-2.0-or-later" in comment


def test_the_app_runs_on_the_runtime_the_library_is_built_for():
    text = MANIFEST.read_text()
    assert "runtime: org.kde.Platform" in text and "sdk: org.kde.Sdk" in text
    assert "base: io.qt.PySide.BaseApp" in text
