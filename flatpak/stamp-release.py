#!/usr/bin/env python3
"""Stamp a release build: write src/couchside/build_info.json (shown in Settings), set
the AppStream release entry and the package version (pyproject.toml, __version__), in the
build tree only. Usage: stamp-release.py VERSION COMMIT DATE [FEED_URL]"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
METAINFO = ROOT / "flatpak/io.github.shreyasajj.Couchside.metainfo.xml"
BUILD_INFO = ROOT / "src/couchside/build_info.json"
FEED = "https://plasma-bigscreen-suite.github.io/couchside/latest.json"
VERSION_LINES = {  # file -> (pattern of its one version line, replacement template)
    "pyproject.toml": (r'(?m)^version = "[^"]*"$', 'version = "{}"'),
    "src/couchside/__init__.py": (r'(?m)^__version__ = "[^"]*"$', '__version__ = "{}"'),
}


def stamp(version: str, commit: str, date: str, feed: str = FEED, root: Path = ROOT) -> None:
    if not re.fullmatch(r"\d+\.\d+\.\d+", version) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        raise SystemExit(f"bad version or date: {version} {date}")
    # Every new text first, written only once all of them were found: never half-stamped.
    edits = {METAINFO.relative_to(ROOT).as_posix(): (r'<release version="[^"]*" date="[^"]*"',
                                                     f'<release version="{version}" date="{date}"')}
    edits.update({name: (pattern, template.format(version))
                  for name, (pattern, template) in VERSION_LINES.items()})
    texts = {}
    for name, (pattern, replacement) in edits.items():
        text, n = re.subn(pattern, replacement, (root / name).read_text(), count=1)
        if n != 1:
            raise SystemExit(f"no version line in {name}")
        texts[name] = text
    info = {"version": version, "commit": commit[:12], "feed": feed}
    (root / BUILD_INFO.relative_to(ROOT)).write_text(json.dumps(info) + "\n")
    for name, text in texts.items():
        (root / name).write_text(text)


if __name__ == "__main__":
    stamp(*sys.argv[1:5])
