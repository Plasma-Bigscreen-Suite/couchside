"""The PySide6 wheel the tests install is the Qt minor the Flatpak ships."""

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).parents[2]


def test_the_test_wheel_is_the_qt_minor_the_flatpak_ships():
    manifest = (ROOT / "flatpak/io.github.shreyasajj.Couchside.yml").read_text()
    runtime = re.search(r"^runtime-version: '([\d.]+)'", manifest, re.MULTILINE).group(1)
    base = re.search(r"^base-version: '([\d.]+)'", manifest, re.MULTILINE).group(1)
    assert runtime == base
    major, minor = map(int, runtime.split("."))
    extras = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["optional-dependencies"]
    for extra in ("test", "lint"):
        wheel = [d for d in extras[extra] if d.startswith("PySide6-Essentials")]
        assert len(wheel) == 1, extra
        pattern = rf"PySide6-Essentials>={major}\.{minor}(\.\d+)?,<{major}\.{minor + 1}"
        assert re.fullmatch(pattern, wheel[0]), extra
