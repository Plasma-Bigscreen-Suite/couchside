"""flatpak/release.py with a fake command runner and a fake HTTP client: the commands the
release jobs run, the site files TVs read, and the checks that refuse a broken repo or site."""

import base64
import hashlib
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
spec = importlib.util.spec_from_file_location("release", ROOT / "flatpak/release.py")
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)

APP_REF = f"app/{release.APP_ID}/x86_64/master"
SITE = "https://plasma-bigscreen-suite.github.io/couchside"
REPO_URL = f"{SITE}/repo/"


class Runner:
    """Records commands; answers `ostree refs`, `ostree ls` and `gpg --export` from its fields,
    and runs a hook per command name (e.g. to write the bundle file)."""

    def __init__(self, refs=(APP_REF,), listing="", key=b"KEY", hooks=None):
        self.calls, self.refs, self.listing, self.key, self.hooks = [], refs, listing, key, hooks or {}

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        if cmd[:2] == ["gpg", "--export"]:
            out = self.key
        elif cmd[0] == "ostree" and cmd[2] == "refs":
            out = "\n".join(self.refs) + "\n"
        elif cmd[0] == "ostree":
            out = self.listing
        else:
            out = ""
        hook = self.hooks.get(cmd[1] if cmd[0] == "flatpak" else cmd[0])
        if hook:
            hook(cmd)
        return subprocess.CompletedProcess(cmd, 0, out, "")


def signed_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "summary.sig").write_bytes(b"sig")
    return repo


def test_prepare_adds_flathub_installs_the_runtimes_and_pins_the_python_files(tmp_path):
    run = Runner()
    release.prepare(root=tmp_path, run=run)
    assert run.calls[0] == ["flatpak", "remote-add", "--user", "--if-not-exists", "flathub", release.FLATHUB]
    assert run.calls[1][-3:] == ["org.kde.Sdk//6.11", "org.kde.Platform//6.11", "io.qt.PySide.BaseApp//6.11"]
    assert run.calls[2][:2] == ["flatpak", "run"] and f"--filesystem={tmp_path}" in run.calls[2]
    assert run.calls[2][-1] == str(tmp_path / "flatpak/gen-python-deps.py")


def test_build_uses_the_manifest_and_an_optional_state_dir(tmp_path):
    run = Runner()
    release.build(tmp_path / "b", root=tmp_path, run=run)
    release.build(tmp_path / "b", root=tmp_path, state_dir=tmp_path / "s", run=run)
    plain, with_state = run.calls
    assert plain[0] == "flatpak-builder" and "--force-clean" in plain and "--disable-rofiles-fuse" in plain
    assert plain[-1] == str(tmp_path / f"flatpak/{release.APP_ID}.yml")
    assert not any(a.startswith("--state-dir") for a in plain)
    assert f"--state-dir={tmp_path / 's'}" in with_state


def test_export_signs_without_debug_or_locale_files_and_checks_the_repo(tmp_path):
    repo = signed_repo(tmp_path)
    run = Runner()
    release.export(repo, tmp_path / "b", "KEYID", run=run)
    exp, update = run.calls[:2]
    assert exp[:3] == ["flatpak", "build-export", "--gpg-sign=KEYID"]
    assert "--exclude=/lib/debug/*" in exp and "--include=/lib/debug/app" in exp
    assert "--exclude=/share/runtime/locale/*/*" in exp and exp[-1] == "master"
    assert update[:3] == ["flatpak", "build-update-repo", "--gpg-sign=KEYID"] and "--prune" in update
    assert ["ostree", f"--repo={repo}", "refs"] in run.calls      # check_repo ran


@pytest.mark.parametrize("refs, listing, signed, reason", [
    (("appstream/x86_64",), "", True, "is not in the repo"),
    ((APP_REF, f"runtime/{release.APP_ID}.Debug/x86_64/master"), "", True, "extension refs"),
    ((APP_REF, f"runtime/{release.APP_ID}.Locale/x86_64/master"), "", True, "extension refs"),
    ((APP_REF,), "-00644 0 0 10 /files/lib/debug/x.so.debug\n", True, "debug info"),
    ((APP_REF,), "", False, "not signed"),
])
def test_check_repo_refuses_a_broken_repo(tmp_path, refs, listing, signed, reason):
    repo = signed_repo(tmp_path) if signed else tmp_path
    with pytest.raises(SystemExit, match=reason):
        release.check_repo(repo, Runner(refs=refs, listing=listing))


def test_check_repo_accepts_the_app_with_appstream_refs(tmp_path):
    release.check_repo(signed_repo(tmp_path), Runner(refs=(APP_REF, "appstream/x86_64", "appstream2/x86_64"),
                                                     listing="d00755 0 0 0 /files/lib/debug/app\n"))


def test_bundle_carries_the_key_and_the_repo_url_and_gets_a_checksum(tmp_path):
    out = tmp_path / release.BUNDLE

    def write(cmd):
        keyring = next(a for a in cmd if a.startswith("--gpg-keys=")).split("=", 1)[1]
        assert Path(keyring).read_bytes() == b"KEY"
        out.write_bytes(b"flatpak bundle")
    run = Runner(hooks={"build-bundle": write})
    sha = release.bundle(tmp_path / "repo", out, "KEYID", REPO_URL, run=run)
    cmd = run.calls[-1]
    assert f"--repo-url={REPO_URL}" in cmd and "--gpg-sign=KEYID" in cmd
    assert f"--runtime-repo={release.FLATHUB}" in cmd and cmd[-2:] == [release.APP_ID, "master"]
    assert sha.read_text() == f"{hashlib.sha256(b'flatpak bundle').hexdigest()}  {release.BUNDLE}\n"
    assert not (tmp_path / "couchside.gpg").exists()


def test_bundle_fails_when_nothing_was_written(tmp_path):
    with pytest.raises(SystemExit, match="was not written"):
        release.bundle(tmp_path / "repo", tmp_path / release.BUNDLE, "KEYID", REPO_URL, run=Runner())


def fields(version="0.10.1"):
    return {"site_url": SITE, "repo_url": REPO_URL, "version": version, "commit": "a" * 40,
            "homepage": "https://github.com/Plasma-Bigscreen-Suite/couchside"}


def test_the_site_files_name_the_repo_and_carry_the_key():
    files = release.site_files(gpg_key=b"\x01\x02key", **fields())
    key = base64.b64encode(b"\x01\x02key").decode()
    for name in ("couchside.flatpakrepo", "couchside.flatpakref"):
        lines = files[name].splitlines()
        assert f"Url={REPO_URL}" in lines and f"GPGKey={key}" in lines
    assert "SuggestRemoteName=couchside" in files["couchside.flatpakref"].splitlines()
    assert f"Name={release.APP_ID}" in files["couchside.flatpakref"].splitlines()
    assert files["couchside.flatpakrepo"].startswith("[Flatpak Repo]\n")
    assert json.loads(files["latest.json"]) == {"version": "0.10.1", "commit": "a" * 40}
    assert f"flatpak install --user {SITE}/couchside.flatpakref" in files["index.html"]
    assert files[".nojekyll"] == ""


def test_site_moves_the_repo_in_and_writes_the_files(tmp_path):
    repo = signed_repo(tmp_path)
    release.site(tmp_path / "site", repo, "KEYID", run=Runner(), **fields())
    assert (tmp_path / "site/repo/summary.sig").is_file() and not repo.exists()
    assert json.loads((tmp_path / "site/latest.json").read_text())["version"] == "0.10.1"
    assert (tmp_path / "site/.nojekyll").exists()


def test_site_refuses_a_key_gpg_does_not_know(tmp_path):
    with pytest.raises(SystemExit, match="no public key"):
        release.site(tmp_path / "site", signed_repo(tmp_path), "KEYID", run=Runner(key=b""), **fields())


class Site:
    """A fake Pages site: latest.json shows `versions` in turn (the CDN catching up)."""

    def __init__(self, versions, repo_url=REPO_URL, sig=b"sig", files=None):
        self.versions, self.asked = list(versions), []
        text = release.site_files(gpg_key=b"k", **{**fields(), "repo_url": repo_url})
        self.files = {f"{SITE}/{n}": t.encode() for n, t in text.items()} | {f"{REPO_URL}summary.sig": sig}
        self.files.update(files or {})

    def __call__(self, url):
        self.asked.append(url)
        if url.endswith("/latest.json"):
            v = self.versions.pop(0) if len(self.versions) > 1 else self.versions[0]
            return (200, json.dumps({"version": v}).encode()) if v else (404, b"")
        body = self.files.get(url)
        return (200, body) if body else (404, b"")


def test_check_site_waits_for_the_cdn_then_checks_what_tvs_read():
    site, slept = Site(["0.10.0", None, "0.10.1"]), []
    release.check_site(SITE, REPO_URL, "0.10.1", get=site, sleep=slept.append)
    assert slept == [15.0, 15.0]
    assert site.asked[-3:] == [f"{SITE}/couchside.flatpakrepo", f"{SITE}/couchside.flatpakref",
                               f"{REPO_URL}summary.sig"]


def test_check_site_gives_up_when_the_version_never_shows():
    slept = []
    with pytest.raises(SystemExit, match=r"does not show 0\.10\.1"):
        release.check_site(SITE, REPO_URL, "0.10.1", get=Site(["0.10.0"]), sleep=slept.append, attempts=3)
    assert len(slept) == 2


def test_check_site_reads_a_broken_feed_as_not_published():
    site, slept = Site(["0.10.1"]), []
    feeds = iter([(200, b"not json"), (200, b"[1]"), (200, json.dumps({"version": "0.10.1"}).encode())])
    release.check_site(SITE, REPO_URL, "0.10.1", sleep=slept.append,
                       get=lambda url: next(feeds) if url.endswith("latest.json") else site(url))
    assert len(slept) == 2


def test_check_site_refuses_a_remote_that_names_another_address():
    old = "https://shreyasajj.github.io/couchside/repo/"
    with pytest.raises(SystemExit, match=r"couchside\.flatpakrepo does not name"):
        release.check_site(SITE, REPO_URL, "0.10.1", get=Site(["0.10.1"], repo_url=old), sleep=None)


def test_check_site_refuses_a_repo_without_a_signed_summary():
    with pytest.raises(SystemExit, match=r"summary\.sig is not served"):
        release.check_site(SITE, REPO_URL, "0.10.1", get=Site(["0.10.1"], sig=b""), sleep=None)


@pytest.mark.parametrize("argv, first", [
    (["prepare"], ["flatpak", "remote-add"]),
    (["build", "bd", "--state-dir", "st"], ["flatpak-builder", "--user"]),
])
def test_main_runs_the_subcommand(argv, first):
    run = Runner()
    release.main(argv, run=run)
    assert run.calls[0][:2] == first


def test_main_export_bundle_and_site(tmp_path):
    repo = signed_repo(tmp_path)
    out = tmp_path / release.BUNDLE
    run = Runner(hooks={"build-bundle": lambda cmd: out.write_bytes(b"b")})
    release.main(["export", str(repo), "bd", "--key", "K"], run=run)
    release.main(["bundle", str(repo), str(out), "--key", "K", "--repo-url", REPO_URL], run=run)
    release.main(["site", str(tmp_path / "site"), str(repo), "--key", "K", "--site-url", SITE, "--repo-url",
                  REPO_URL, "--version", "1.2.3", "--commit", "c", "--homepage", "h"], run=run)
    assert (tmp_path / f"{release.BUNDLE}.sha256").exists()
    assert json.loads((tmp_path / "site/latest.json").read_text()) == {"version": "1.2.3", "commit": "c"}


def test_main_check_site_asks_the_network(monkeypatch):
    seen = []
    monkeypatch.setattr(release, "check_site", lambda *a: seen.append(a))
    release.main(["check-site", "--site-url", SITE, "--repo-url", REPO_URL, "--version", "1.2.3"])
    assert seen == [(SITE, REPO_URL, "1.2.3")]
