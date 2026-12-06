#!/usr/bin/env python3
"""Build, sign and publish the Couchside Flatpak: the steps of the release jobs in ci.yml, also
run by tests/integration/test_flatpak.py on every pull request (with a throwaway key).

    release.py prepare                      flathub, the SDK and runtimes, python-deps.json
    release.py build BUILD_DIR [--state-dir DIR]
    release.py export REPO BUILD_DIR --key KEY_ID
    release.py bundle REPO OUT --key KEY_ID --repo-url URL
    release.py site SITE REPO --key KEY_ID --site-url URL --repo-url URL --version V --commit SHA
                            --homepage URL
    release.py check-site --site-url URL --repo-url URL --version V

Flatpak commands use the user installation (FLATPAK_USER_DIR when set)."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_ID = "io.github.shreyasajj.Couchside"
BRANCH = "master"
FLATHUB = "https://dl.flathub.org/repo/flathub.flatpakrepo"
SDK = "org.kde.Sdk//6.11"
RUNTIMES = (SDK, "org.kde.Platform//6.11", "io.qt.PySide.BaseApp//6.11")
BUNDLE = "Couchside-x86_64.flatpak"

Run = Callable[..., subprocess.CompletedProcess]


def _run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    """subprocess.run, failing on a non-zero exit unless the caller passes check=False."""
    print("+", " ".join(cmd), flush=True)
    check = kw.pop("check", True)
    return subprocess.run(cmd, check=check, **kw)


def prepare(root: Path = ROOT, run: Run = _run) -> None:
    """Flathub, the SDK and runtimes, and the pinned Python files for the offline build."""
    run(["flatpak", "remote-add", "--user", "--if-not-exists", "flathub", FLATHUB])
    run(["flatpak", "install", "--user", "-y", "--noninteractive", "flathub", *RUNTIMES])
    run(["flatpak", "run", "--share=network", f"--filesystem={root}", "--command=python3", SDK,
         str(root / "flatpak/gen-python-deps.py")])


def build(build_dir: Path, root: Path = ROOT, state_dir: Path | None = None, run: Run = _run) -> None:
    cmd = ["flatpak-builder", "--user", "--install-deps-from=flathub", "--disable-rofiles-fuse",
           "--force-clean"]
    if state_dir is not None:
        cmd.append(f"--state-dir={state_dir}")
    run([*cmd, str(build_dir), str(root / f"flatpak/{APP_ID}.yml")])


def export(repo: Path, build_dir: Path, key: str, run: Run = _run) -> None:
    """The app into a signed OSTree repo, without the Debug and Locale extensions
    (flatpak-builder's own export rules), then the checks of check_repo."""
    run(["flatpak", "build-export", f"--gpg-sign={key}", "--exclude=/lib/debug/*",
         "--include=/lib/debug/app", "--exclude=/share/runtime/locale/*/*",
         str(repo), str(build_dir), BRANCH])
    run(["flatpak", "build-update-repo", f"--gpg-sign={key}", "--title=Couchside",
         f"--default-branch={BRANCH}", "--prune", str(repo)])
    check_repo(repo, run)


def check_repo(repo: Path, run: Run = _run) -> None:
    """Refuse a repo without the app's ref, with extension refs, with debug info in the app, or
    without a signed summary. Raises SystemExit with the reason."""
    refs = run(["ostree", f"--repo={repo}", "refs"], capture_output=True, text=True).stdout.split()
    if f"app/{APP_ID}/x86_64/{BRANCH}" not in refs:
        raise SystemExit(f"app/{APP_ID}/x86_64/{BRANCH} is not in the repo: {refs}")
    extensions = [r for r in refs if any(f".{kind}/" in r for kind in ("Debug", "Locale", "Sources"))]
    if extensions:
        raise SystemExit(f"extension refs in the repo: {extensions}")
    listing = run(["ostree", f"--repo={repo}", "ls", "-R", f"app/{APP_ID}/x86_64/{BRANCH}",
                   "/files/lib/debug"], capture_output=True, text=True, check=False).stdout
    if any(line.endswith(".debug") for line in listing.splitlines()):
        raise SystemExit("debug info in the app")
    sig = repo / "summary.sig"
    if not sig.is_file() or sig.stat().st_size == 0:
        raise SystemExit("the repo summary is not signed")


def bundle(repo: Path, out: Path, key: str, repo_url: str, run: Run = _run) -> Path:
    """The single-file bundle: it carries the key and the repo URL, so a TV installed from it
    updates from the signed repo. Writes OUT and OUT.sha256 (sha256sum format)."""
    keyring = out.parent / "couchside.gpg"
    keyring.write_bytes(run(["gpg", "--export", key], capture_output=True).stdout)
    run(["flatpak", "build-bundle", f"--gpg-sign={key}", f"--gpg-keys={keyring}",
         f"--repo-url={repo_url}", f"--runtime-repo={FLATHUB}", str(repo), str(out), APP_ID, BRANCH])
    keyring.unlink()
    if not out.is_file() or out.stat().st_size == 0:
        raise SystemExit(f"{out} was not written")
    digest = hashlib.sha256(out.read_bytes()).hexdigest()
    sha = out.with_name(out.name + ".sha256")
    sha.write_text(f"{digest}  {out.name}\n")
    return sha


def site_files(*, gpg_key: bytes, site_url: str, repo_url: str, version: str, commit: str,
               homepage: str) -> dict[str, str]:
    """Name -> text of every file the Pages site carries next to repo/."""
    key = base64.b64encode(gpg_key).decode()
    return {
        "couchside.flatpakrepo": (
            "[Flatpak Repo]\nTitle=Couchside\n"
            f"Url={repo_url}\nHomepage={homepage}\nComment=Music Assistant on your TV\nGPGKey={key}\n"),
        "couchside.flatpakref": (
            f"[Flatpak Ref]\nName={APP_ID}\nBranch={BRANCH}\nTitle=Couchside\nUrl={repo_url}\n"
            f"SuggestRemoteName=couchside\nRuntimeRepo={FLATHUB}\nIsRuntime=false\nGPGKey={key}\n"),
        "index.html": (
            '<!doctype html><meta charset="utf-8"><title>Couchside</title>\n<h1>Couchside</h1>\n'
            "<p>Install on the TV: <code>flatpak install --user "
            f"{site_url}/couchside.flatpakref</code></p>\n"),
        "latest.json": json.dumps({"version": version, "commit": commit}) + "\n",
        ".nojekyll": "",
    }


def site(site_dir: Path, repo: Path, key: str, run: Run = _run, **fields: str) -> None:
    """The Pages site: the signed repo moved to SITE/repo and the files of site_files."""
    gpg_key = run(["gpg", "--export", key], capture_output=True).stdout
    if not gpg_key:
        raise SystemExit(f"no public key for {key}")
    site_dir.mkdir(parents=True, exist_ok=True)
    repo.rename(site_dir / "repo")
    for name, text in site_files(gpg_key=gpg_key, **fields).items():
        (site_dir / name).write_text(text)


def _get(url: str) -> tuple[int, bytes]:
    try:
        with urllib.request.urlopen(url, timeout=30) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, b""
    except (urllib.error.URLError, TimeoutError, ConnectionError):
        return 0, b""


def _version_of(body: bytes) -> str | None:
    try:
        data = json.loads(body)
    except ValueError:
        return None
    return data.get("version") if isinstance(data, dict) else None


def check_site(site_url: str, repo_url: str, version: str, get=_get, sleep=time.sleep,
               attempts: int = 40, wait: float = 15.0) -> None:
    """What TVs will see: wait until latest.json names VERSION (Pages' CDN may lag), then the
    remote files must point at REPO_URL and the repo's summary must be signed."""
    for attempt in range(1, attempts + 1):
        status, body = get(f"{site_url}/latest.json")
        if status == 200 and _version_of(body) == version:
            break
        print(f"attempt {attempt}: {version} is not published yet", flush=True)
        if attempt < attempts:
            sleep(wait)
    else:
        raise SystemExit(f"{site_url}/latest.json does not show {version}")
    for name in ("couchside.flatpakrepo", "couchside.flatpakref"):
        status, body = get(f"{site_url}/{name}")
        if status != 200 or f"Url={repo_url}" not in body.decode(errors="replace").splitlines():
            raise SystemExit(f"{site_url}/{name} does not name Url={repo_url}")
    status, body = get(f"{repo_url}summary.sig")
    if status != 200 or not body:
        raise SystemExit(f"{repo_url}summary.sig is not served")


def main(argv: list[str] | None = None, run: Run = _run) -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("prepare")
    b = sub.add_parser("build")
    b.add_argument("build_dir", type=Path)
    b.add_argument("--state-dir", type=Path)
    e = sub.add_parser("export")
    e.add_argument("repo", type=Path)
    e.add_argument("build_dir", type=Path)
    e.add_argument("--key", required=True)
    bu = sub.add_parser("bundle")
    bu.add_argument("repo", type=Path)
    bu.add_argument("out", type=Path)
    bu.add_argument("--key", required=True)
    bu.add_argument("--repo-url", required=True)
    s = sub.add_parser("site")
    s.add_argument("site_dir", type=Path)
    s.add_argument("repo", type=Path)
    for opt in ("--key", "--site-url", "--repo-url", "--version", "--commit", "--homepage"):
        s.add_argument(opt, required=True)
    c = sub.add_parser("check-site")
    for opt in ("--site-url", "--repo-url", "--version"):
        c.add_argument(opt, required=True)
    a = p.parse_args(argv)
    if a.cmd == "prepare":
        prepare(run=run)
    elif a.cmd == "build":
        build(a.build_dir, state_dir=a.state_dir, run=run)
    elif a.cmd == "export":
        export(a.repo, a.build_dir, a.key, run=run)
    elif a.cmd == "bundle":
        bundle(a.repo, a.out, a.key, a.repo_url, run=run)
    elif a.cmd == "site":
        site(a.site_dir, a.repo, a.key, run=run, site_url=a.site_url, repo_url=a.repo_url,
             version=a.version, commit=a.commit, homepage=a.homepage)
    else:
        check_site(a.site_url, a.repo_url, a.version)


if __name__ == "__main__":
    sys.exit(main())
