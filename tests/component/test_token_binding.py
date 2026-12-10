"""The Music Assistant token only goes to the server it belongs to (audit round 6, R6-D4).

Anyone on the LAN can announce `_mass._tcp`. These run the real controller and connection;
discovery and the servers are stand-ins (`Lan`), so nothing is announced or contacted on a
real network. `Lan.sent` records every address the app handed the token to."""

import asyncio
import json
import logging
from types import SimpleNamespace as NS

import pytest

pytest.importorskip("PySide6.QtCore")

from couchside.core.discovery import MassServer
from couchside.core.settings import AppSettings, save_token
from tests.conftest import NoLyrics, settle, until
from tests.fake_ma import TV, FakeMA

HOME = "http://192.0.2.10:8095"
MOVED = "http://192.0.2.20:8095"
ROGUE = "http://192.0.2.66:8095"


def announce(url: str, server_id: str = "home-id") -> MassServer:
    return MassServer(server_id=server_id, name="Music Assistant", base_url=url, version="2.10.9")


class Down:
    """An address nothing answers on."""

    async def connect(self):
        raise ConnectionRefusedError("nothing there")

    async def disconnect(self):
        pass


class Lan:
    def __init__(self):
        self.announced: list[MassServer] = []
        self.up: dict[str, FakeMA] = {}
        self.sent: list[tuple[str, str]] = []

    async def discover(self, timeout: float = 4.0):
        return list(self.announced)

    def factory(self, url, token):
        self.sent.append((url, token))
        return self.up.get(url) or Down()

    def server(self, url: str, server_id: str = "home-id") -> FakeMA:
        ma = FakeMA.house()
        ma.server_info.base_url, ma.server_info.server_id = url, server_id
        self.up[url] = ma
        return ma

    def urls(self) -> list[str]:
        return [u for u, _ in self.sent]


@pytest.fixture
async def tv(qt_app, tmp_path, monkeypatch):
    """Start (and restart) the app on a stand-in LAN; settings and token live in tmp_path."""
    for var in ("XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME"):
        monkeypatch.setenv(var, str(tmp_path / var.lower()))
    from couchside.ui.controller import AppController

    lan = Lan()
    monkeypatch.setattr("couchside.ui.controller.discover_mass", lan.discover)
    running = []

    async def quick_sleep(_s):
        await asyncio.sleep(0.02)

    async def nothing(*_a):
        return []

    async def no_pactl(_kind):
        return ""

    async def start(settings: AppSettings | None = None):
        ctl = AppController(settings or AppSettings())
        ctl._client_id = TV
        ctl._lyrics_fetcher = NoLyrics()
        ctl._list_audio_devices = nothing
        ctl._pactl = no_pactl
        ctl.conn._factory = lan.factory
        ctl.conn._sleep = quick_sleep
        running.append((ctl, asyncio.ensure_future(ctl.conn.run())))
        return ctl

    async def stop():
        while running:
            ctl, task = running.pop()
            await ctl.conn.stop()
            try:
                await asyncio.wait_for(task, 2)
            except (TimeoutError, asyncio.CancelledError):
                task.cancel()
            await ctl.close()

    yield NS(lan=lan, start=start, stop=stop, config=tmp_path / "xdg_config_home" / "couchside")
    await stop()


async def first_setup(tv):
    """First run: discovery finds the home server, the token is typed, the app connects."""
    tv.lan.announced = [announce(HOME)]
    tv.lan.server(HOME)
    ctl = await tv.start()
    await until(lambda: ctl.connState == "auth_failed", what="asks for a token")
    assert tv.lan.sent == []                        # no token, nothing sent
    ctl.saveConnection("", "secret")
    await until(lambda: ctl.connState == "connected", what="connected to the home server")
    assert tv.lan.urls() == [HOME]
    await tv.stop()
    tv.lan.sent.clear()


async def home_goes_away(tv, *announced: MassServer):
    tv.lan.up.pop(HOME)
    tv.lan.announced = list(announced)


# --- the finding -------------------------------------------------------------------------
async def test_the_token_is_not_sent_to_another_server_that_announces_itself(tv):
    """R6-D4: with the home server away, a device announcing `_mass._tcp` (even with the home
    server's id) used to be picked as "the first one found" and handed the token."""
    await first_setup(tv)
    await home_goes_away(tv, announce(ROGUE, server_id="home-id"))
    tv.lan.server(ROGUE)
    ctl = await tv.start()
    await until(lambda: ROGUE in tv.lan.urls() or getattr(ctl, "serverQuestionShown", False),
                what="the rogue server reached, or a question asked")
    await settle(0.2)                               # several more rounds of discovery
    assert ROGUE not in tv.lan.urls()
    assert set(tv.lan.urls()) == {HOME}             # only ever the address it belongs to
    assert ctl.connState != "connected"
    assert ctl.serverQuestionShown
    assert (ctl.serverQuestionOld, ctl.serverQuestionNew) == (HOME, ROGUE)
    assert "can't be checked" in ctl.serverQuestionText   # same id, said to be unverifiable


# --- the question ------------------------------------------------------------------------
async def test_saying_yes_moves_the_token_to_the_new_address(tv):
    await first_setup(tv)
    await home_goes_away(tv, announce(MOVED, server_id="new-id"))
    tv.lan.server(MOVED, server_id="new-id")
    ctl = await tv.start()
    await until(lambda: ctl.serverQuestionShown, what="asked about the new address")
    assert MOVED not in tv.lan.urls()
    assert "different server ID" in ctl.serverQuestionText
    ctl.answerServerQuestion(True)
    await until(lambda: ctl.connState == "connected", what="connected at the new address")
    assert tv.lan.urls()[-1] == MOVED and not ctl.serverQuestionShown
    stored = json.loads((tv.config / "token_server.json").read_text())
    assert stored == {"base_url": MOVED, "server_id": "new-id"}
    assert (tv.config / "token_server.json").stat().st_mode & 0o777 == 0o600

    # next start: straight to the new address, nothing asked
    await tv.stop()
    tv.lan.sent.clear()
    ctl = await tv.start()
    await until(lambda: ctl.connState == "connected", what="connected again")
    assert tv.lan.urls() == [MOVED] and not ctl.serverQuestionShown


async def test_saying_no_sends_nothing_and_is_not_asked_again_this_session(tv):
    await first_setup(tv)
    await home_goes_away(tv, announce(MOVED))
    tv.lan.server(MOVED)
    ctl = await tv.start()
    await until(lambda: ctl.serverQuestionShown, what="asked")
    ctl.answerServerQuestion(False)
    assert not ctl.serverQuestionShown
    ctl.answerServerQuestion(True)                  # a late second press: nothing to answer
    await settle(0.3)                               # many more rounds of discovery
    assert not ctl.serverQuestionShown
    assert MOVED not in tv.lan.urls()
    assert ctl.connState != "connected"

    # a different address showing up is asked about
    tv.lan.announced.append(announce(ROGUE, server_id="x"))
    await until(lambda: ctl.serverQuestionShown, what="asked about the other address")
    assert ctl.serverQuestionNew == ROGUE
    ctl.answerServerQuestion(False)
    await settle(0.1)
    assert set(tv.lan.urls()) == {HOME}

    # a new session asks again
    await tv.stop()
    ctl = await tv.start()
    await until(lambda: ctl.serverQuestionShown, what="asked again after a restart")


async def test_the_server_coming_back_at_its_address_ends_the_question(tv):
    await first_setup(tv)
    await home_goes_away(tv, announce(MOVED))
    ctl = await tv.start()
    await until(lambda: ctl.serverQuestionShown, what="asked")
    tv.lan.server(HOME)                              # back, at the address the token belongs to
    await until(lambda: ctl.connState == "connected", what="connected at the old address")
    assert not ctl.serverQuestionShown
    assert set(tv.lan.urls()) == {HOME}
    assert json.loads((tv.config / "token_server.json").read_text())["base_url"] == HOME


async def test_announced_at_its_own_address_is_retried_without_asking(tv):
    await first_setup(tv)
    tv.lan.up.pop(HOME)                              # announced, but not answering yet
    ctl = await tv.start()
    await settle(0.2)
    assert not ctl.serverQuestionShown and set(tv.lan.urls()) == {HOME}
    tv.lan.server(HOME)
    await until(lambda: ctl.connState == "connected", what="connected")


async def test_a_typed_address_still_wins_and_takes_the_token_with_it(tv):
    await first_setup(tv)
    tv.lan.server(MOVED)
    ctl = await tv.start(AppSettings(server_url=MOVED))
    await until(lambda: ctl.connState == "connected", what="connected to the typed address")
    assert tv.lan.urls() == [MOVED] and not ctl.serverQuestionShown
    assert json.loads((tv.config / "token_server.json").read_text())["base_url"] == MOVED


async def test_a_new_token_keeps_the_address_and_typing_one_binds_it(tv):
    await first_setup(tv)
    ctl = await tv.start()
    await until(lambda: ctl.connState == "connected")
    ctl.saveConnection("", "another-secret")         # a new token for the same server
    await until(lambda: tv.lan.sent and tv.lan.sent[-1] == (HOME, "another-secret"))
    assert json.loads((tv.config / "token_server.json").read_text())["base_url"] == HOME
    ctl.saveConnection("192.0.2.20", "")              # typing the address
    assert json.loads((tv.config / "token_server.json").read_text())["base_url"] == MOVED


async def test_a_different_id_at_the_stored_address_is_logged(tv, caplog):
    await first_setup(tv)
    tv.lan.server(HOME, server_id="reinstalled")
    with caplog.at_level(logging.WARNING, logger="couchside.ui.controller"):
        ctl = await tv.start()
        await until(lambda: ctl.connState == "connected")
    assert "server ID changed" in caplog.text
    assert json.loads((tv.config / "token_server.json").read_text())["server_id"] == "reinstalled"


# --- installs from before the binding ------------------------------------------------------
async def test_an_existing_install_asks_once_before_sending_its_token(tv):
    """A token saved by an older version has no address with it: nothing records which server
    it was used with, so the first server found is asked about instead of trusted."""
    save_token("old-secret")
    tv.lan.announced = [announce(HOME)]
    tv.lan.server(HOME)
    ctl = await tv.start()
    await until(lambda: ctl.serverQuestionShown, what="asked about the server found")
    await settle(0.1)
    assert tv.lan.sent == []
    assert (ctl.serverQuestionOld, ctl.serverQuestionNew) == ("", HOME)
    assert not ctl.needsSetup                         # the question is the next step, not Settings
    assert ctl.statusText == "Confirm the Music Assistant address on the screen"
    ctl.answerServerQuestion(True)
    await until(lambda: ctl.connState == "connected", what="connected after yes")
    assert tv.lan.sent == [(HOME, "old-secret")]

    # asked once: the next start goes straight there
    await tv.stop()
    tv.lan.sent.clear()
    ctl = await tv.start()
    await until(lambda: ctl.connState == "connected")
    assert tv.lan.sent == [(HOME, "old-secret")]


async def test_an_existing_install_that_says_no_goes_to_settings(tv):
    save_token("old-secret")
    tv.lan.announced = [announce(ROGUE)]
    ctl = await tv.start()
    await until(lambda: ctl.serverQuestionShown, what="asked")
    ctl.answerServerQuestion(False)
    await settle(0.1)
    assert tv.lan.sent == [] and ctl.needsSetup


async def test_an_existing_install_with_a_typed_address_keeps_working(tv):
    save_token("old-secret")
    tv.lan.server(HOME)
    ctl = await tv.start(AppSettings(server_url=HOME))
    await until(lambda: ctl.connState == "connected")
    assert not ctl.serverQuestionShown
    assert json.loads((tv.config / "token_server.json").read_text())["base_url"] == HOME
