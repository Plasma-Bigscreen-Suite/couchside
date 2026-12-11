import pytest

from couchside.core import admin_actions as aa
from couchside.core.autoplay import LINK_ERROR, Autoplay
from couchside.core.guest_actions import boost, skip
from couchside.core.guests import GuestError
from tests.unit.test_guest_actions import Q, item, setup


class Host:
    def __init__(self):
        self.calls = []
        self.vol, self.shuf = 40, False
        self.autoplay = Autoplay([])
        self.saves = 0
        self.rows = [{"playerId": "tv", "name": "TV", "controlled": True, "available": True,
                      "playing": "Song", "isGroup": False, "members": []},
                     {"playerId": "kitchen", "name": "Kitchen", "controlled": False, "available": True,
                      "playing": "", "isGroup": False, "members": []},
                     {"playerId": "off", "name": "Off", "controlled": False, "available": False,
                      "playing": "", "isGroup": False, "members": []}]

    def host(self):
        async def set_volume(v): self.calls.append(("volume", v))
        async def set_shuffle(on): self.calls.append(("shuffle", on))
        async def transfer(pid):
            self.calls.append(("transfer", pid))
            return True
        def save():
            self.saves += 1
        return aa.AdminHost(volume=lambda: self.vol, set_volume=set_volume, shuffle=lambda: self.shuf,
                            set_shuffle=set_shuffle, speakers=lambda: self.rows,
                            control=lambda pid: self.calls.append(("control", pid)), transfer=transfer,
                            autoplay=lambda: self.autoplay, save_autoplay=save)


def admin_setup(items=None):
    client, s, g = setup(items or [item("cur", "Now"), item("a", "A"), item("b", "B")], skips=0)
    calls = []
    q = client.player_queues
    for m in ("move_up", "move_down", "delete_item", "play_index"):
        async def f(qid, iid, _m=m):
            calls.append((_m, iid))
        setattr(q, m, f)
    other = s.join("device-otherone", "Olly")
    return client, s, g, other, calls


async def test_non_admins_are_refused_everything():
    client, s, g, other, calls = admin_setup()
    h = Host().host()
    with pytest.raises(GuestError, match="admin"):
        await aa.admin_queue(client, Q, s, g, "a", "remove")
    with pytest.raises(GuestError, match="admin"):
        await aa.admin_shuffle(h, g, True)
    with pytest.raises(GuestError, match="admin"):
        await aa.admin_volume(h, g, level=10)
    with pytest.raises(GuestError, match="admin"):
        await aa.admin_speaker(h, g, "kitchen", "control")
    with pytest.raises(GuestError, match="admin"):
        await aa.admin_guest(s, g, other.public_id, "remove")
    assert calls == [] and other.device_id in s.guests


async def test_admin_queue_actions_on_any_song():
    client, s, g, _, calls = admin_setup()
    g.admin = True
    for action in ("up", "down", "remove", "next", "play"):
        await aa.admin_queue(client, Q, s, g, "b", action)
    assert [c[0] for c in calls] == ["move_up", "move_down", "delete_item", "play_index"]
    assert ("move_next", "b") in client.player_queues.calls


async def test_admin_queue_refuses_unknown_items_and_actions():
    client, s, g, _, calls = admin_setup()
    g.admin = True
    with pytest.raises(GuestError):
        await aa.admin_queue(client, Q, s, g, "gone", "remove")
    with pytest.raises(GuestError):
        await aa.admin_queue(client, Q, s, g, "a", "explode")
    assert calls == []


async def test_admin_volume_shuffle_speakers():
    host = Host()
    h = host.host()
    _, _s, g, _, _ = admin_setup()
    g.admin = True
    await aa.admin_volume(h, g, level=150)
    await aa.admin_volume(h, g, step=-5)
    await aa.admin_shuffle(h, g, True)
    await aa.admin_speaker(h, g, "kitchen", "control")
    await aa.admin_speaker(h, g, "kitchen", "transfer")
    assert host.calls == [("volume", 100), ("volume", 35), ("shuffle", True),
                          ("control", "kitchen"), ("transfer", "kitchen")]
    for pid, action in (("off", "control"), ("nope", "control"), ("kitchen", "delete")):
        with pytest.raises(GuestError):
            await aa.admin_speaker(h, g, pid, action)


async def test_admin_resets_and_removes_guests_but_not_admins():
    _, s, g, other, _ = admin_setup()
    g.admin = True
    other.skips_used = 2
    await aa.admin_guest(s, g, other.public_id, "reset")
    assert other.skips_used == 0
    other.admin = True
    with pytest.raises(GuestError, match="host"):
        await aa.admin_guest(s, g, other.public_id, "remove")
    with pytest.raises(GuestError, match="host"):
        await aa.admin_guest(s, g, g.public_id, "remove")
    other.admin = False
    await aa.admin_guest(s, g, other.public_id, "remove")
    assert other.device_id not in s.guests


async def test_admin_info_lists_guests_without_device_ids():
    host = Host()
    _, s, g, _other, _ = admin_setup()
    g.admin = True
    info = aa.admin_info(s, host.host(), g)
    assert info["volume"] == 40 and info["shuffle"] is False
    guests = [(x["name"], x["admin"], x["you"]) for x in info["guests"]]
    assert guests == [("Sam", True, True), ("Olly", False, False)]
    assert all(set(x) == {"id", "name", "admin", "you", "skipsLeft", "boostsLeft"} for x in info["guests"])
    assert "device" not in repr(info)
    speakers = [(x["playerId"], x["available"]) for x in info["speakers"]]
    assert speakers == [("tv", True), ("kitchen", True), ("off", False)]
    assert info["autoplay"] == []


async def test_admin_skips_are_unlimited_and_failures_dont_go_negative():
    client, s, g, _, _ = admin_setup()
    g.admin = True
    await skip(client, Q, "tv", s, g, "cur")
    client.players.fail = True
    with pytest.raises(GuestError):
        await skip(client, Q, "tv", s, g, client.player_queues.current)
    assert g.skips_used == 0
    s.note_added(g, "b", now=0)
    client.player_queues.fail.add("move")
    with pytest.raises(GuestError):
        await boost(client, Q, s, g, "b")
    assert g.boosts_used == 0


async def test_a_queue_action_music_assistant_refuses_is_a_guest_error():
    client, s, g, _, _calls = admin_setup()
    g.admin = True

    async def refuse(qid, iid):
        raise RuntimeError("nope")
    client.player_queues.delete_item = refuse
    with pytest.raises(GuestError, match="didn't work"):
        await aa.admin_queue(client, Q, s, g, "a", "remove")


async def test_volume_steps_need_a_volume_to_step_from():
    _client, _s, g, _, _calls = admin_setup()
    g.admin = True
    host = Host()
    host.vol = None
    with pytest.raises(GuestError, match="Volume isn't available"):
        await aa.admin_volume(host.host(), g, step=5)
    host.vol = 40
    with pytest.raises(GuestError, match="Volume isn't available"):
        await aa.admin_volume(host.host(), g)          # neither a level nor a step
    assert host.calls == []


async def test_a_transfer_that_fails_is_a_guest_error():
    _client, _s, g, _, _calls = admin_setup()
    g.admin = True
    host = Host()
    h = host.host()

    async def transfer(pid):
        host.calls.append(("transfer", pid))
        return False
    h = aa.AdminHost(volume=h.volume, set_volume=h.set_volume, shuffle=h.shuffle, set_shuffle=h.set_shuffle,
                     speakers=h.speakers, control=h.control, transfer=transfer)
    with pytest.raises(GuestError, match="Couldn't move the music"):
        await aa.admin_speaker(h, g, "kitchen", "transfer")
    assert host.calls == [("transfer", "kitchen")]


async def test_an_unknown_guest_action_is_refused():
    _client, s, g, other, _calls = admin_setup()
    g.admin = True
    with pytest.raises(GuestError, match="Bad request"):
        await aa.admin_guest(s, g, other.public_id, "promote")
    assert other.device_id in s.guests


# --- auto-play ---------------------------------------------------------------------------------
def ap_setup():
    from tests.fake_ma import FakeMA
    _, s, g, other, _ = admin_setup()
    g.admin = True
    return FakeMA.house(), s, g, other, Host()


async def test_non_admins_cannot_find_or_change_auto_play():
    ma, _s, g, other, host = ap_setup()
    with pytest.raises(aa.NotAdmin):
        await aa.admin_autoplay_find(ma, host.host(), other, "mix")
    g.offer_playlists([{"uri": "library://playlist/1", "name": "Party Mix", "source": "Library"}])
    other.offered_playlists.update(g.offered_playlists)
    for action in ("add", "remove"):
        with pytest.raises(aa.NotAdmin):
            aa.admin_autoplay_change(host.host(), other, action, "library://playlist/1")
    assert host.autoplay.playlists == [] and host.saves == 0
    assert not [c for c in ma.calls if c[0] == "search"]


async def test_find_then_add_then_remove_saves_each_change():
    ma, s, g, _other, host = ap_setup()
    found = await aa.admin_autoplay_find(ma, host.host(), g, "party")
    assert found == [{"uri": "library://playlist/1", "name": "Party Mix", "source": "Library", "count": None}]
    aa.admin_autoplay_change(host.host(), g, "add", "library://playlist/1")
    assert host.autoplay.playlists == [
        {"uri": "library://playlist/1", "name": "Party Mix", "source": "Library"}]
    assert host.saves == 1
    assert aa.admin_info(s, host.host(), g)["autoplay"] == host.autoplay.playlists
    aa.admin_autoplay_change(host.host(), g, "remove", "library://playlist/1")
    assert host.autoplay.playlists == [] and host.saves == 2


async def test_only_a_playlist_this_admins_own_lookup_returned_can_be_added():
    ma, _s, g, other, host = ap_setup()
    other.admin = True
    with pytest.raises(GuestError, match="Find the playlist first"):
        aa.admin_autoplay_change(host.host(), g, "add", "library://playlist/1")
    await aa.admin_autoplay_find(ma, host.host(), other, "party")       # another admin's lookup
    with pytest.raises(GuestError, match="Find the playlist first"):
        aa.admin_autoplay_change(host.host(), g, "add", "library://playlist/1")
    for bad in (None, 5, ["x"]):
        with pytest.raises(GuestError):
            aa.admin_autoplay_change(host.host(), g, "add", bad)
    assert host.autoplay.playlists == [] and host.saves == 0


async def test_a_non_playlist_link_is_never_offered():
    ma, _s, g, _other, host = ap_setup()
    for link in ("library://album/1", "library://track/1", "https://open.spotify.com/album/abc?si=x"):
        with pytest.raises(GuestError) as e:
            await aa.admin_autoplay_find(ma, host.host(), g, link)
        assert str(e.value) == LINK_ERROR
    assert not g.offered_playlists


async def test_duplicates_the_limit_and_unknown_removals_are_refused_and_not_saved():
    ma, _s, g, _other, host = ap_setup()
    await aa.admin_autoplay_find(ma, host.host(), g, "party")
    aa.admin_autoplay_change(host.host(), g, "add", "library://playlist/1")
    with pytest.raises(GuestError, match="already on the list"):
        aa.admin_autoplay_change(host.host(), g, "add", "library://playlist/1")
    for n in range(9):
        host.autoplay.add({"uri": f"x://playlist/{n}", "name": f"P{n}", "source": "x"})
    await aa.admin_autoplay_find(ma, host.host(), g, "chill")
    with pytest.raises(GuestError, match="Auto-play can hold 10 playlists"):
        aa.admin_autoplay_change(host.host(), g, "add", "ytmusic://playlist/PLchillmix0001")
    with pytest.raises(GuestError, match="isn't on the list"):
        aa.admin_autoplay_change(host.host(), g, "remove", "ytmusic://playlist/PLchillmix0001")
    with pytest.raises(GuestError, match="Bad request"):
        aa.admin_autoplay_change(host.host(), g, "shuffle", "library://playlist/1")
    assert host.saves == 1


async def test_the_allow_list_keeps_the_last_fifty_playlists():
    _ma, _s, g, _other, _host = ap_setup()
    g.offer_playlists({"uri": f"x://playlist/{n}", "name": "P", "source": "x", "count": None}
                      for n in range(60))
    assert len(g.offered_playlists) == 50 and "x://playlist/10" in g.offered_playlists
    assert "x://playlist/9" not in g.offered_playlists
    assert g.offered_playlists["x://playlist/59"] == {"uri": "x://playlist/59", "name": "P", "source": "x"}


async def test_without_auto_play_on_the_host_admins_are_told_so():
    ma, s, g, _other, host = ap_setup()
    host.autoplay = None
    with pytest.raises(GuestError, match="Auto-play isn't available"):
        await aa.admin_autoplay_find(ma, host.host(), g, "party")
    with pytest.raises(GuestError, match="Auto-play isn't available"):
        aa.admin_autoplay_change(host.host(), g, "remove", "x://playlist/1")
    assert aa.admin_info(s, host.host(), g)["autoplay"] == []
