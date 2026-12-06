from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from couchside.core import library
from couchside.core.bridge_control import ControlError
from couchside.core.connection import ConnState
from couchside.core.settings import AppSettings


@pytest.fixture
async def ui(qt_app, tmp_path, monkeypatch):
    from couchside.ui.bridge_control import UiControl
    from couchside.ui.controller import AppController
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    controller = AppController(AppSettings())
    controller.conn.client = NS(players=[], music=NS())
    controller.conn.state = ConnState.CONNECTED
    control = UiControl()
    control.attach(controller)
    # Acknowledge the QML boundary; real QML navigation is tested on the TV.
    control.navigationRequested.connect(lambda request_id, *_: control.completeNavigation(request_id, True))
    yield control, controller
    await controller.close()


async def test_search_uses_controller_domain_rows(ui, monkeypatch):
    control, controller = ui
    card = library.MediaCard("library://track/1", "track", "Song", "Artist", None, "library://track/1")
    found = library.SearchOutcome([("Tracks", [card])])
    monkeypatch.setattr(library, "search", AsyncMock(return_value=found))
    result = await control.execute({"id": "search", "command": "navigate", "content_type": "search",
                                    "content_id": "Song"})
    assert controller.libraryRows[0]["items"][0]["title"] == "Song"
    assert result["view"] == {"type": "search", "id": "Song"}
    focused = await control.execute({"id": "focus", "command": "focus"})
    assert focused["view"] == result["view"]


async def test_item_resolution_is_ui_only(ui):
    control, controller = ui
    controller.conn.client.music.get_item_by_uri = AsyncMock(return_value=NS(
        uri="library://album/1", media_type="album", name="Album", artist_str="Artist", image=None))
    result = await control.execute({"id": "item", "command": "navigate", "content_type": "album",
                                        "content_id": "library://album/1"})
    assert result["view"] == {"type": "album", "id": "library://album/1"}
    assert not hasattr(controller.conn.client, "player_queues")  # No playback calls required.


async def test_disconnected_search_does_not_navigate(ui):
    control, controller = ui
    controller.conn.state = ConnState.RECONNECTING
    with pytest.raises(ControlError, match="not connected"):
        await control.execute({"id": "search", "command": "navigate", "content_type": "search",
                               "content_id": "Song"})
    assert control.view == {"type": "now_playing", "id": ""}


async def test_missing_sendspin_identity_never_matches_another_player(ui, monkeypatch):
    control, controller = ui
    monkeypatch.setattr(controller, "_get_client_id", lambda: None)
    controller.conn.client.players = [NS(player_id="another-speaker", output_protocols=[NS()])]
    assert control.snapshot()["ma_player_id"] is None


async def test_state_changes_are_announced_once(ui):
    control, controller = ui
    emitted = []
    control.endpoint = NS(StateChanged=lambda: emitted.append(True))
    controller.conn.client.music.get_item_by_uri = AsyncMock(return_value=NS(
        uri="library://album/1", media_type="album", name="Album", artist_str="Artist", image=None))
    await control.execute({"id": "item", "command": "navigate", "content_type": "album", "content_id": "library://album/1"})
    assert len(emitted) == 1
    controller.changed.emit()  # unrelated UI churn leaves the published state alone
    await control.execute({"id": "focus", "command": "focus"})
    assert len(emitted) == 1
    controller.conn.state = ConnState.RECONNECTING
    controller.changed.emit()
    assert len(emitted) == 2


async def test_browse_lists_library_without_navigating(ui):
    control, controller = ui
    root = await control.execute({"id": "root", "command": "browse"})
    assert [row["path"] for row in root["items"]] == ["playlist", "album", "artist", "track"]
    rows = [NS(uri=f"library://album/{n}", media_type="album", name=f"Album {n}", artist_str="Artist",
               image=None)
            for n in range(3)]
    rows += [NS(uri="not a uri", media_type="album", name="Broken", artist_str="", image=None)]
    controller.conn.client.music.get_library_albums = AsyncMock(return_value=rows[:3])
    page = await control.execute({"id": "page", "command": "browse", "path": "album",
                                  "offset": 4, "limit": 2})
    controller.conn.client.music.get_library_albums.assert_awaited_once_with(limit=3, offset=4)
    assert [row["id"] for row in page["items"]] == ["library://album/0", "library://album/1"]
    assert page["next_offset"] == 6 and page["items"][0]["content_type"] == "album"
    controller.conn.client.music.get_library_albums = AsyncMock(return_value=rows[3:])
    assert (await control.execute({"id": "bad", "command": "browse", "path": "album"}))["items"] == []
    assert control.view == {"type": "now_playing", "id": ""}
    controller.conn.state = ConnState.RECONNECTING
    with pytest.raises(ControlError, match="not connected"):
        await control.execute({"id": "down", "command": "browse", "path": "album"})


async def test_browse_requests_are_validated_by_the_dispatcher(ui):
    import json
    control, _ = ui
    for extra in ({"path": "radio"}, {"limit": 51}, {"offset": -1}, {"content_id": "x"}):
        request = json.dumps(dict(id=str(extra), command="browse", **extra))
        reply = json.loads(await control.dispatcher.handle(request))
        assert reply["error"]["code"] == "invalid_request"
    reply = json.loads(await control.dispatcher.handle(json.dumps({"id": "ok", "command": "browse"})))
    assert reply["ok"] and len(reply["result"]["items"]) == 4


async def test_commands_wait_for_the_ui_and_give_up(qt_app):
    from couchside.ui.bridge_control import UiControl
    control = UiControl()                      # no controller attached yet: still starting
    control.READY_TIMEOUT = 0.05
    with pytest.raises(ControlError, match="UI is not ready") as e:
        await control.execute({"id": "early", "command": "focus"})
    assert e.value.code == "not_ready"
    assert control.snapshot()["ready"] is False and control.snapshot()["ma_player_id"] is None
    control.close()                            # never on the bus: nothing to leave


async def test_search_failures_are_reported_and_do_not_navigate(ui, monkeypatch):
    import asyncio
    control, controller = ui
    asked = []
    control.navigationRequested.connect(lambda *a: asked.append(a))
    request = {"id": "s", "command": "navigate", "content_type": "search", "content_id": "Song"}

    monkeypatch.setattr(library, "search", AsyncMock(return_value=library.SearchOutcome(error="boom")))
    with pytest.raises(ControlError, match="search failed") as e:
        await control.execute(request)
    assert e.value.code == "search_failed"

    async def slow(client, value):
        await asyncio.sleep(5)
    monkeypatch.setattr(library, "search", slow)
    control.MA_TIMEOUT = 0.05
    with pytest.raises(ControlError, match="timed out"):
        await control.execute(request)

    async def overtaken(client, value):
        controller._search_gen += 1            # the person typed another search on the TV meanwhile
        return library.SearchOutcome()
    monkeypatch.setattr(library, "search", overtaken)
    with pytest.raises(ControlError, match="newer UI search") as e:
        await control.execute(request)
    assert e.value.code == "superseded"
    assert asked == [] and control.view == {"type": "now_playing", "id": ""}


async def test_items_that_cannot_be_resolved_are_not_opened(ui):
    control, controller = ui
    request = {"id": "i", "command": "navigate", "content_type": "album", "content_id": "library://album/1"}
    controller.conn.client.music.get_item_by_uri = AsyncMock(side_effect=RuntimeError("no such item"))
    with pytest.raises(ControlError, match="could not resolve") as e:
        await control.execute(request)
    assert e.value.code == "content_not_found"
    controller.conn.client.music.get_item_by_uri = AsyncMock(return_value=NS(
        uri="library://track/1", media_type="track", name="A track", artist_str="Artist", image=None))
    with pytest.raises(ControlError, match="does not match"):
        await control.execute(request)
    assert control.view == {"type": "now_playing", "id": ""}


async def test_navigation_that_qml_refuses_or_ignores_fails(qt_app, tmp_path, monkeypatch):
    from couchside.ui.bridge_control import UiControl
    from couchside.ui.controller import AppController
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    controller = AppController(AppSettings())
    control = UiControl()
    control.attach(controller)
    control.NAVIGATION_TIMEOUT = 0.05
    try:
        with pytest.raises(ControlError, match="did not acknowledge") as e:
            await control.execute({"id": "ignored", "command": "focus"})     # nothing answers
        assert e.value.code == "navigation_failed" and control.pending == {}
        control.navigationRequested.connect(
            lambda request_id, *_: control.completeNavigation(request_id, False))
        with pytest.raises(ControlError, match="could not open"):
            await control.execute({"id": "refused", "command": "navigate", "content_type": "now_playing",
                                   "content_id": ""})
        control.completeNavigation("long-gone", True)                         # a late answer: ignored
        assert control.view == {"type": "now_playing", "id": ""} and control.pending == {}
    finally:
        await controller.close()


async def test_browse_reports_music_assistant_trouble_and_skips_other_kinds(ui):
    control, controller = ui
    controller.conn.client.music.get_library_albums = AsyncMock(side_effect=RuntimeError("busy"))
    with pytest.raises(ControlError, match="could not list") as e:
        await control.execute({"id": "b1", "command": "browse", "path": "album"})
    assert e.value.code == "browse_failed"
    controller.conn.client.music.get_library_albums = AsyncMock(return_value=[
        NS(uri="library://track/1", media_type="track", name="A track", artist_str="", image=None),
        NS(uri=None, media_type="album", name="No address", artist_str="", image=None),
        NS(uri="library://album/2", media_type="album", name="Album", artist_str="Artist", image=None)])
    page = await control.execute({"id": "b2", "command": "browse", "path": "album"})
    assert [row["id"] for row in page["items"]] == ["library://album/2"] and page["next_offset"] is None
