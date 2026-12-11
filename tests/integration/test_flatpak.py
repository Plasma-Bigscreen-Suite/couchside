"""The Flatpak as TVs get it, built by the same script the release jobs run (flatpak/release.py):
stamped like a release, signed with a throwaway key, published as a site served on 127.0.0.1,
installed from that site's .flatpakref and then updated from it.

Everything a Flatpak command could write to is private to the test: the user installation
(FLATPAK_USER_DIR), HOME, the XDG directories, XDG_RUNTIME_DIR and GNUPGHOME. Nothing installed on
the machine is used or changed. It needs flatpak, flatpak-builder, ostree and gpg, downloads the
KDE SDK and runtimes (several GB) and takes minutes: CI runs it in the integration level. On a
machine where that is not wanted, deselect it with `-m "not flatpak"`."""

import functools
import hashlib
import http.server
import importlib.util
import json
import os
import shutil
import subprocess
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
SITE = "https://plasma-bigscreen-suite.github.io/couchside"
TOOLS = ("flatpak", "flatpak-builder", "ostree", "gpg")
IMPORTS = "import couchside.ui.app, couchside.sendspin.runner, sendspin.cli, music_assistant_client"

pytestmark = pytest.mark.flatpak


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


release = _load("release", ROOT / "flatpak/release.py")
stamp_release = _load("stamp_release", ROOT / "flatpak/stamp-release.py")


def _private_env(base: Path) -> dict[str, str]:
    env = {"FLATPAK_USER_DIR": base / "flatpak-user", "HOME": base / "home",
           "XDG_DATA_HOME": base / "data", "XDG_CONFIG_HOME": base / "config",
           "XDG_CACHE_HOME": base / "cache", "XDG_STATE_HOME": base / "state",
           "XDG_RUNTIME_DIR": base / "runtime", "GNUPGHOME": base / "gnupg"}
    for path in env.values():
        path.mkdir(mode=0o700, parents=True)
        assert path.resolve().is_relative_to(base.resolve()), path
    return {k: str(v) for k, v in env.items()}


def _serve(directory: Path) -> tuple[str, http.server.ThreadingHTTPServer]:
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(directory))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_address[1]}", server


def _in_app(code: str, *args: str) -> str:
    return subprocess.run(["flatpak", "run", "--user", "--command=python3", release.APP_ID, "-c", code,
                           *args], check=True, capture_output=True, text=True).stdout


BUILD_INFO = "import json; from couchside.core.updates import build_info; print(json.dumps(build_info()))"


@pytest.fixture(scope="module")
def published(tmp_path_factory):
    """Release 0.0.1 built, signed and published on a local site, then installed from it."""
    missing = [tool for tool in TOOLS if not shutil.which(tool)]
    if missing:
        pytest.skip(f"needs {', '.join(missing)}")
    base = tmp_path_factory.mktemp("flatpak")
    saved = dict(os.environ)
    os.environ.update(_private_env(base))
    server = None
    try:
        subprocess.run(["gpg", "--batch", "--passphrase", "", "--quick-gen-key",
                        "Couchside test key <test@invalid>", "default", "default", "never"], check=True)
        key = subprocess.run(["gpg", "--list-secret-keys", "--with-colons"], check=True, capture_output=True,
                             text=True).stdout.split("fpr:::::::::")[1].split(":")[0]
        src = base / "src"
        shutil.copytree(ROOT, src, ignore=shutil.ignore_patterns(
            ".git", ".venv", "build-dir", ".flatpak-builder", "__pycache__", "*.egg-info", ".pytest_cache",
            ".ruff_cache", ".coverage*", "coverage*.xml", "node_modules"))
        site_dir = base / "site"
        site_dir.mkdir()
        url, server = _serve(site_dir)
        repo_url = f"{url}/repo/"

        def release_build(version: str, repo: Path) -> None:
            stamp_release.stamp(version, "0123456789abcdef", "2026-12-06", root=src)
            release.build(base / "build-dir", root=src, state_dir=base / "builder-state")
            release.export(repo, base / "build-dir", key)

        release.prepare(root=src)
        release_build("0.0.1", base / "repo")
        checksum = release.bundle(base / "repo", base / release.BUNDLE, key, repo_url)
        release.site(site_dir, base / "repo", key, site_url=url, repo_url=repo_url, version="0.0.1",
                     commit="0123456789abcdef", homepage="https://github.com/Plasma-Bigscreen-Suite/couchside")
        release.check_site(url, repo_url, "0.0.1", attempts=1)
        subprocess.run(["flatpak", "install", "--user", "-y", "--noninteractive", "--from",
                        f"{url}/couchside.flatpakref"], check=True)
        yield {"url": url, "repo_url": repo_url, "site": site_dir, "checksum": checksum,
               "release": release_build}
    finally:
        if server:
            server.shutdown()
        subprocess.run(["gpgconf", "--kill", "all"], check=False)
        os.environ.clear()
        os.environ.update(saved)


def test_the_installed_app_starts_and_asks_the_published_feed(published):
    assert "imports ok" in _in_app(IMPORTS + "; print('imports ok')")
    info = json.loads(_in_app(BUILD_INFO))
    assert info == {"version": "0.0.1", "commit": "0123456789ab", "feed": f"{SITE}/latest.json"}


def test_the_tv_remote_names_the_site_and_verifies_the_signature(published):
    remotes = subprocess.run(["flatpak", "remotes", "--user", "--columns=name,url,options"], check=True,
                             capture_output=True, text=True).stdout
    line = next(ln for ln in remotes.splitlines() if ln.startswith("couchside"))
    assert published["repo_url"] in line
    assert "no-gpg-verify" not in line


def test_the_bundle_and_its_checksum_are_written(published):
    bundle = published["checksum"].with_name(release.BUNDLE)
    digest, name = published["checksum"].read_text().split()
    assert name == release.BUNDLE
    assert bundle.stat().st_size > 1_000_000
    assert hashlib.sha256(bundle.read_bytes()).hexdigest() == digest


def test_a_new_release_arrives_as_an_update(published):
    """The channel that broke: a later release published on the site reaches an installed TV."""
    published["release"]("0.0.2", published["site"] / "repo")
    (published["site"] / "latest.json").write_text(json.dumps({"version": "0.0.2", "commit": "0123"}) + "\n")
    release.check_site(published["url"], published["repo_url"], "0.0.2", attempts=1)
    subprocess.run(["flatpak", "update", "--user", "-y", "--noninteractive", release.APP_ID], check=True)
    assert json.loads(_in_app(BUILD_INFO))["version"] == "0.0.2"


LIBRARY = "/app/lib/qml/org/kde/bigscreen/ui"
LICENCES = f"/app/share/licenses/{release.APP_ID}/bigscreen-ui"


def test_kde_bigscreen_ui_is_bundled_with_its_licence(published):
    out = _in_app("import os, sys; print(open(sys.argv[1] + '/kde-qmlmodule.version').read().strip());"
                  " print(sorted(os.listdir(sys.argv[1]))); print(sorted(os.listdir(sys.argv[2])))",
                  LIBRARY, LICENCES)
    version, files, licences = out.splitlines()
    assert version == "0.1.0"
    assert "libbigscreenuiplugin.so" in files and "qmldir" in files
    assert "LGPL-2.0-or-later.txt" in licences


def test_back_goes_through_the_bundled_back_handler(published):
    """The real window in the installed app, with its runtime's PySide6 and Kirigami and the
    bundled library: Back, Esc and the mouse's Back button through KDE Bigscreen UI's
    BackHandler, the message when the library does not fit (tests/real_library/back_keys.py)."""
    tests = ROOT / "tests"
    cmd = ["flatpak", "run", "--user", f"--filesystem={tests}:ro", "--env=QT_QPA_PLATFORM=offscreen",
           "--env=QT_QUICK_BACKEND=software", "--command=python3", release.APP_ID,
           str(tests / "real_library/back_keys.py")]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=600, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert " 0 failed" in result.stdout, result.stdout
