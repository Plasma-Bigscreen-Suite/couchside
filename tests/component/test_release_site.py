"""The site flatpak/release.py writes, served over HTTP on 127.0.0.1: the post-deploy check reads
it with its real HTTP client, and the app's update check reads the same latest.json."""

import asyncio
import functools
import http.server
import importlib.util
import json
import subprocess
import threading
import urllib.request
from pathlib import Path

import pytest

from couchside.core import updates

ROOT = Path(__file__).parents[2]
spec = importlib.util.spec_from_file_location("release", ROOT / "flatpak/release.py")
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@pytest.fixture
def served(tmp_path):
    """An empty site directory served on an ephemeral port; yields (directory, base URL)."""
    handler = functools.partial(Quiet, directory=str(tmp_path))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield tmp_path, f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def publish(directory: Path, url: str, version: str, repo_url: str | None = None) -> str:
    repo_url = repo_url or f"{url}/repo/"
    (directory / "repo").mkdir(exist_ok=True)
    (directory / "repo/summary.sig").write_bytes(b"signature")
    files = release.site_files(gpg_key=b"key", site_url=url, repo_url=repo_url, version=version,
                               commit="c" * 40, homepage="https://github.com/Plasma-Bigscreen-Suite/couchside")
    for name, text in files.items():
        (directory / name).write_text(text)
    return f"{url}/repo/"


def test_the_published_site_passes_the_post_deploy_check(served):
    directory, url = served
    repo_url = publish(directory, url, "0.10.1")
    release.check_site(url, repo_url, "0.10.1", attempts=1)


def test_the_check_fails_on_a_site_still_naming_the_old_address(served):
    directory, url = served
    repo_url = publish(directory, url, "0.10.1", repo_url="https://shreyasajj.github.io/couchside/repo/")
    with pytest.raises(SystemExit, match="does not name"):
        release.check_site(url, repo_url, "0.10.1", attempts=1)


def test_the_check_waits_for_a_version_that_is_not_there_yet(served):
    directory, url = served
    repo_url = publish(directory, url, "0.10.0")
    slept = []

    def deploy_meanwhile(seconds):
        slept.append(seconds)
        publish(directory, url, "0.10.1")
    release.check_site(url, repo_url, "0.10.1", sleep=deploy_meanwhile, wait=0.5)
    assert slept == [0.5]


def test_the_check_treats_a_missing_site_and_a_dead_server_as_not_published(served):
    _directory, url = served
    with pytest.raises(SystemExit, match="does not show"):
        release.check_site(url, f"{url}/repo/", "0.10.1", sleep=lambda s: None, attempts=2)
    assert release._get("http://127.0.0.1:9/latest.json") == (0, b"")


async def test_the_app_reads_the_version_the_site_publishes(served):
    directory, url = served
    publish(directory, url, "0.10.1")

    def fetch(feed):
        with urllib.request.urlopen(feed, timeout=5) as resp:
            return resp.status, json.load(resp)

    async def http_get(feed, params):
        return await asyncio.to_thread(fetch, feed)
    assert await updates.latest_app_version(http_get, f"{url}/latest.json") == "0.10.1"
    assert updates.is_newer("0.10.1", "0.10.0")


def test_the_command_runner_fails_on_errors_unless_told_not_to():
    """check_repo lists the debug directory with check=False: it may not exist in the app."""
    assert release._run(["sh", "-c", "echo out; exit 3"], check=False, capture_output=True,
                        text=True).returncode == 3
    assert release._run(["sh", "-c", "echo out"], capture_output=True, text=True).stdout == "out\n"
    with pytest.raises(subprocess.CalledProcessError):
        release._run(["sh", "-c", "exit 3"])
