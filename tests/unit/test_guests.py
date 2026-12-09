import pytest

from couchside.core.guests import GuestError, GuestRules, GuestSession

DEV = "device-abcdef12"


def session(**rules):
    return GuestSession(GuestRules(**rules))


def test_token_is_random_and_rotates():
    s = session()
    t1 = s.token
    assert len(t1) == 16 and t1.replace("-", "").replace("_", "").isalnum()
    s.new_token()
    assert s.token != t1


def test_rotating_token_forgets_guests_and_credits():
    s = session()
    g = s.join(DEV, "Sam")
    s.note_added(g, "item1", now=0)
    s.new_token()
    assert s.guests == {} and s.added_by("item1") is None


def test_join_validates_name_and_device():
    s = session()
    assert s.join(DEV, "  Sam  ").name == "Sam"
    for bad_name in ("", "   ", "x" * 25, "bad\nname"):
        with pytest.raises(GuestError):
            s.join(DEV, bad_name)
    for bad_dev in ("short", "x" * 65, "has space here!", ""):
        with pytest.raises(GuestError):
            s.join(bad_dev, "Sam")


def test_rejoin_keeps_quota_and_updates_name():
    s = session()
    g = s.join(DEV, "Sam")
    s.use_skip(g)
    g2 = s.join(DEV, "Samuel")
    assert g2 is g and g2.name == "Samuel" and g2.skips_used == 1


def test_unknown_guest():
    with pytest.raises(GuestError):
        session().guest("nobody-123456")


def test_max_waiting_songs():
    s = session(max_waiting=2)
    g = s.join(DEV, "Sam")
    s.note_added(g, "a", now=0)
    s.note_added(g, "b", now=0)
    s.check_add(g, upcoming_ids=["a"], now=10)           # 'b' already played: one waiting
    with pytest.raises(GuestError, match="2 songs waiting"):
        s.check_add(g, upcoming_ids=["a", "b"], now=10)


def test_cooldown_between_adds():
    s = session(cooldown=30)
    g = s.join(DEV, "Sam")
    s.note_added(g, "a", now=100)
    with pytest.raises(GuestError, match="20 s"):
        s.check_add(g, upcoming_ids=[], now=110)
    s.check_add(g, upcoming_ids=[], now=130)


def test_skips_run_out():
    s = session(skips=1)
    g = s.join(DEV, "Sam")
    s.use_skip(g)
    with pytest.raises(GuestError, match="No skips left"):
        s.use_skip(g)


def test_boost_only_own_waiting_songs():
    s = session(boosts=1)
    g = s.join(DEV, "Sam")
    other = s.join("device-other999", "Ana")
    s.note_added(g, "mine", now=0)
    s.note_added(other, "theirs", now=0)
    with pytest.raises(GuestError, match="your own"):
        s.use_boost(g, "theirs", upcoming_ids=["mine", "theirs"])
    with pytest.raises(GuestError, match=r"already playing|not waiting"):
        s.use_boost(g, "mine", upcoming_ids=["theirs"])
    s.use_boost(g, "mine", upcoming_ids=["theirs", "mine"])
    with pytest.raises(GuestError, match="No boosts left"):
        s.use_boost(g, "mine", upcoming_ids=["mine"])


def test_credits_and_remaining():
    s = session(skips=3, boosts=2, max_waiting=3)
    g = s.join(DEV, "Sam")
    s.note_added(g, "a", now=0)
    s.use_skip(g)
    assert s.added_by("a") == "Sam" and s.added_by("zzz") is None
    assert s.remaining(g, upcoming_ids=["a"]) == {"skips": 2, "boosts": 2, "waiting": 1, "maxWaiting": 3}


def test_party_has_a_guest_cap():
    from couchside.core.guests import MAX_GUESTS
    s = session()
    for n in range(MAX_GUESTS):
        s.join(f"device-{n:04d}-abc", f"G{n}")
    with pytest.raises(GuestError, match="full"):
        s.join("device-extra-abc", "Late")
    s.join("device-0001-abc", "G1 again")  # someone already in can still rejoin


def test_only_the_newest_search_results_stay_addable():
    from couchside.core.guests import GuestRules, GuestSession
    g = GuestSession(GuestRules()).join("device-abcdef12", "Sam")
    g.offer(f"library://track/{n}" for n in range(600))
    assert set(g.offered) == {f"library://track/{n}" for n in range(100, 600)}
    g.offer(["library://track/100", "library://track/new"])
    assert len(g.offered) == 500
    assert "library://track/new" in g.offered
    assert "library://track/100" in g.offered
    assert "library://track/101" not in g.offered


def test_check_join_refuses_what_join_refuses_without_joining():
    s = GuestSession()
    assert s.check_join("device-abcdef12", "  Sam ") == "Sam" and s.guests == {}
    for dev, name in (("bad", "Sam"), ("device-abcdef12", ""), ("device-abcdef12", "x" * 25), (None, "Sam")):
        with pytest.raises(GuestError):
            s.check_join(dev, name)


def test_forget_lets_the_guest_go_without_a_ban_and_keeps_their_credits():
    s = GuestSession()
    g = s.join("device-abcdef12", "Sam")
    g.admin = True
    s.note_added(g, "item1", now=0)
    s.forget(g)
    assert s.guests == {} and s.added_by("item1") == "Sam" and not s.is_banned(g.device_id)
    s.forget(g)                                 # already gone: nothing happens
    again = s.join("device-abcdef12", "Sam")
    assert again is not g and again.admin is False and again.verified_ip is None


# --- names from the guest Wi-Fi portal --------------------------------------------------------
def test_check_device_checks_only_the_phone():
    s = session()
    s.check_device(DEV)
    for bad_dev in ("short", None, 5):
        with pytest.raises(GuestError, match="recognised"):
            s.check_device(bad_dev)
    s.remove(s.join(DEV, "Sam").public_id)
    with pytest.raises(GuestError, match="removed"):
        s.check_device(DEV)


def test_a_typed_name_cannot_be_another_guests_portal_name():
    s = session()
    maya = s.join(DEV, "Maya Chen", verified=True)
    assert maya.name_verified
    with pytest.raises(GuestError, match="has that name"):
        s.join("device-other0001", "maya chen")
    assert "device-other0001" not in s.guests
    # the phone itself may type its own name (the portal stopped naming it): no longer verified
    assert not s.join(DEV, "Maya Chen").name_verified
    s.join(DEV, "Maya Chen", verified=True)
    # the same person's other phone, named by the portal too, is fine
    assert s.join("device-other0002", "Maya Chen", verified=True).name == "Maya Chen"
    # typed names may repeat as before
    s.join("device-other0003", "Sam")
    assert s.join("device-other0004", "Sam").name == "Sam"
