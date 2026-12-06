import importlib.util
import json
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
spec = importlib.util.spec_from_file_location("stamp_release", ROOT / "flatpak/stamp-release.py")
stamp_release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stamp_release)


def tree(tmp_path):
    (tmp_path / "flatpak").mkdir()
    (tmp_path / "src/couchside").mkdir(parents=True)
    shutil.copy(stamp_release.METAINFO, tmp_path / "flatpak" / stamp_release.METAINFO.name)
    shutil.copy(ROOT / "pyproject.toml", tmp_path / "pyproject.toml")
    shutil.copy(ROOT / "src/couchside/__init__.py", tmp_path / "src/couchside/__init__.py")
    return tmp_path


def test_stamp_writes_build_info_and_metainfo(tmp_path):
    root = tree(tmp_path)
    stamp_release.stamp("0.7.12", "abcdef1234567890", "2026-11-12", root=root)
    assert json.loads((root / "src/couchside/build_info.json").read_text()) == {
        "version": "0.7.12", "commit": "abcdef123456", "feed": "https://plasma-bigscreen-suite.github.io/couchside/latest.json"}
    metainfo = (root / "flatpak" / stamp_release.METAINFO.name).read_text()
    assert '<release version="0.7.12" date="2026-11-12"' in metainfo


SITE = "https://plasma-bigscreen-suite.github.io/couchside"


def test_the_feed_and_the_repo_are_on_the_site_that_is_published():
    """The repository moved to the Plasma-Bigscreen-Suite organisation, and its Pages site
    with it: the old user site answers 404, so a build stamped with it never sees an update."""
    feed = stamp_release.FEED
    assert feed == f"{SITE}/latest.json"
    wf = (ROOT / ".github/workflows/ci.yml").read_text()
    assert f"REPO_URL: {SITE}/repo/" in wf                 # the remote the TVs pull from
    assert f"{SITE}/couchside.flatpakref" in (ROOT / "README.md").read_text()
    for path in [*(ROOT / ".github").rglob("*.yml"), *(ROOT / "flatpak").glob("*.*"),
                 *(ROOT / "src").rglob("*.py")]:
        assert "shreyasajj.github.io" not in path.read_text(), path


async def test_a_stamped_build_asks_the_published_feed(tmp_path, monkeypatch):
    from couchside.core import updates

    root = tree(tmp_path)
    stamp_release.stamp("0.10.0", "abcdef1234567890", "2026-12-05", root=root)
    monkeypatch.setattr(updates, "BUILD_INFO", root / "src/couchside/build_info.json")
    asked = []

    async def http(url, params):
        asked.append(url)
        return 200, {"version": "0.10.1", "commit": "0123"}
    info = updates.build_info()
    latest = await updates.latest_app_version(http, info["feed"])
    assert asked == [f"{SITE}/latest.json"]
    assert updates.is_newer(latest, info["version"])


def test_stamp_refuses_bad_input(tmp_path):
    root = tree(tmp_path)
    with pytest.raises(SystemExit):
        stamp_release.stamp("0.7.x", "abc", "2026-11-12", root=root)


def test_release_workflow_signs_and_publishes_only_the_app():
    """Signing, the export rules and the repo checks live in flatpak/release.py
    (tests/unit/test_release_script.py); the release job runs them with the real key."""
    wf = (ROOT / ".github/workflows/ci.yml").read_text()
    build = wf.split("\n  build:\n")[1].split("\n  publish:\n")[0]
    assert "FLATPAK_GPG_PRIVATE_KEY" in build
    steps = ["release.py prepare", "stamp-release.py", "gpg --batch --import", "release.py build build-dir",
             'release.py export repo build-dir --key "$KEY_ID"',
             'release.py bundle repo Couchside-x86_64.flatpak --key "$KEY_ID" --repo-url "$REPO_URL"',
             'release.py site site repo --key "$KEY_ID" --site-url "$SITE_URL" --repo-url "$REPO_URL"']
    positions = [build.index(step) for step in steps]
    assert positions == sorted(positions)


def test_build_info_is_packaged():
    text = (ROOT / "pyproject.toml").read_text()
    assert "build_info.json" in text


def test_release_follows_the_tests_and_needs_no_daily_run():
    """Dependabot's merges are made with the GitHub App's token, so they start this workflow
    like any other push to main; the daily run that used to catch them is gone."""
    wf = (ROOT / ".github/workflows/ci.yml").read_text()
    assert "schedule:" not in wf
    assert "needs: [ci]" in wf                                       # the report waits for the tests
    assert "needs.version.outputs.release == 'true'" in wf           # build, publish, deploy
    assert 'initial-version: "0.10.0"' in wf                         # above 0.7.N and 0.9.0
    automerge = (ROOT / ".github/workflows/automerge.yml").read_text()
    assert "CI_APP_ID" in automerge and "CI_APP_PRIVATE_KEY" in automerge


def test_the_release_is_stamped_with_the_site_it_is_published_on():
    wf = (ROOT / ".github/workflows/ci.yml").read_text()
    assert f"SITE_URL: {SITE}\n" in wf
    assert 'stamp-release.py "$VERSION" "$GITHUB_SHA" "$(date -u +%F)" "$SITE_URL/latest.json"' in wf
    assert "name: release-flatpak" in wf and "Couchside-x86_64.flatpak" in wf


def test_every_bundled_package_is_pinned():
    """python-deps.json is generated at build time, so the requirements must pin the whole
    tree: nothing reaches TVs without passing a PR (Dependabot bumps each pin)."""
    import re
    lines = [ln.split("#")[0].strip() for ln in (ROOT / "flatpak/requirements.txt").read_text().splitlines()]
    lines = [ln for ln in lines if ln]
    assert len(lines) > 30  # the whole tree, not just the top level
    assert all(re.fullmatch(r"[A-Za-z0-9._-]+==[0-9][A-Za-z0-9.+-]*", ln) for ln in lines), lines


def test_bundled_packages_are_a_pip_compile_lock():
    """Dependabot re-resolves pip-compile locks as a whole tree; bumping lone pins failed
    (e.g. aiosendspin 10.3 while sendspin 9.1 needs ~=10.2.2)."""
    req_in = (ROOT / "flatpak/requirements.in").read_text()
    lock = (ROOT / "flatpak/requirements.txt").read_text()
    assert "sendspin==" in req_in and "aiosendspin" not in req_in  # top level only
    assert "autogenerated by pip-compile with Python 3.13" in lock


def test_one_dependabot_entry_owns_the_bundled_packages():
    import re
    text = (ROOT / ".github/dependabot.yml").read_text()
    pip_dirs = re.findall(r"package-ecosystem: pip\s*\n\s*directory: (\S+)", text)
    assert pip_dirs == ["/flatpak"]  # a root entry picked up flatpak/ too: duplicate PRs


def test_the_flatpak_is_built_and_installed_by_the_integration_level():
    """The stamp, the build, the signed repo and the site are exercised on every pull request,
    not first on main: tests/integration/test_flatpak.py, which CI must not skip."""
    wf = (ROOT / ".github/workflows/ci.yml").read_text()
    ci = wf.split("\n  ci:\n")[1].split("\n  report:\n")[0]
    assert "integration: tests/integration\n" in ci and "COUCHSIDE_NO_SKIPS=1" in ci
    assert all(tool in ci.split("apt-packages:")[1].split("env:")[0].split()
               for tool in ("flatpak", "flatpak-builder", "ostree", "gnupg", "elfutils"))
    assert "\n  flatpak:\n" not in wf
    test = (ROOT / "tests/integration/test_flatpak.py").read_text()
    assert "stamp_release.stamp(" in test and 'f"{SITE}/latest.json"' in test
    assert "flatpak/release.py" in test and '"flatpak", "update"' in test


def test_the_published_site_is_checked_after_the_deploy():
    wf = (ROOT / ".github/workflows/ci.yml").read_text()
    deploy = wf.split("\n  deploy:\n")[1]
    assert deploy.index("deploy-pages@") < deploy.index("Check what TVs will see")
    check = deploy.split("Check what TVs will see")[1]
    assert 'release.py check-site --site-url "$SITE_URL" --repo-url "$REPO_URL" --version "$VERSION"' in check
    build = wf.split("\n  build:\n")[1].split("\n  publish:\n")[0]
    assert "retention-days: 7" in build.split("upload-pages-artifact@")[1]


def test_stamp_sets_the_package_version_too(tmp_path):
    root = tree(tmp_path)
    stamp_release.stamp("0.10.3", "abcdef1234567890", "2026-12-05", root=root)
    assert '\nversion = "0.10.3"\n' in (root / "pyproject.toml").read_text()
    assert '__version__ = "0.10.3"\n' in (root / "src/couchside/__init__.py").read_text()
    assert 'version = "0.1.0"' not in (root / "pyproject.toml").read_text()


@pytest.mark.parametrize("name", ["pyproject.toml", "src/couchside/__init__.py"])
def test_stamp_refuses_a_tree_without_a_version_line(tmp_path, name):
    root = tree(tmp_path)
    (root / name).write_text("# nothing to stamp\n")
    with pytest.raises(SystemExit):
        stamp_release.stamp("0.10.3", "abcdef1234567890", "2026-12-05", root=root)
    assert not (root / "src/couchside/build_info.json").exists()      # nothing half-stamped
