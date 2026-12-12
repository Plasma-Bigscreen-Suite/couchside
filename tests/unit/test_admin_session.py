import pytest

from couchside.core.guests import (
    CODE_TRIES,
    CODE_TRIES_PER_PHONE,
    CODE_TTL,
    GuestError,
    GuestRules,
    GuestSession,
)

A, B = "device-aaaaaaaa", "device-bbbbbbbb"


def setup():
    s = GuestSession(GuestRules(skips=1, boosts=0, max_waiting=1, cooldown=60))
    return s, s.join(A, "Ana"), s.join(B, "Ben")


def test_public_ids_are_random_and_not_device_ids():
    s, a, b = setup()
    assert a.public_id and b.public_id and a.public_id != b.public_id
    assert A not in a.public_id
    assert s.by_public_id(a.public_id) is a
    with pytest.raises(GuestError):
        s.by_public_id("nope")


def test_code_is_six_digits_and_one_use():
    s, a, b = setup()
    code = s.new_admin_code(now=0)
    assert len(code) == 6 and code.isdigit() and s.admin_code == code
    s.redeem_code(a, code, now=1)
    assert a.admin and s.admin_code is None
    with pytest.raises(GuestError):
        s.redeem_code(b, code, now=2)
    assert not b.admin


def test_code_expires():
    s, a, _ = setup()
    code = s.new_admin_code(now=0)
    with pytest.raises(GuestError):
        s.redeem_code(a, code, now=CODE_TTL + 1)
    assert not a.admin and s.admin_code is None


def test_no_code_means_no_admin():
    s, a, _ = setup()
    for c in ("", "000000", None, 123456):
        with pytest.raises(GuestError):
            s.redeem_code(a, c, now=0)
    assert not a.admin


def test_wrong_tries_cancel_the_code():
    s = GuestSession(GuestRules())
    phones = [s.join(f"device-{n:08d}", f"G{n}") for n in range(CODE_TRIES)]
    code = s.new_admin_code(now=0)
    wrong = "000000" if code != "000000" else "111111"
    for i in range(CODE_TRIES):
        with pytest.raises(GuestError):
            s.redeem_code(phones[i], wrong, now=1)
    assert s.admin_code is None and s.code_cancelled
    with pytest.raises(GuestError):
        s.redeem_code(phones[0], code, now=2)  # the right code no longer works


def test_one_phone_cannot_burn_the_code():
    s, a, b = setup()
    code = s.new_admin_code(now=0)
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(CODE_TRIES):
        with pytest.raises(GuestError):
            s.redeem_code(a, wrong, now=1)
    assert s.admin_code == code  # still live for the right person
    with pytest.raises(GuestError):
        s.redeem_code(a, code, now=1)  # a phone out of tries can't use it
    s.redeem_code(b, code, now=1)
    assert b.admin and not a.admin
    assert CODE_TRIES_PER_PHONE == 3


def test_errors_dont_reveal_whether_a_code_is_live():
    s, a, b = setup()
    with pytest.raises(GuestError) as none:
        s.redeem_code(a, "123456", now=0)
    code = s.new_admin_code(now=0)
    with pytest.raises(GuestError) as live:
        s.redeem_code(b, "000000" if code != "000000" else "111111", now=0)
    assert str(none.value) == str(live.value)


def test_cancel_code():
    s, a, _ = setup()
    code = s.new_admin_code(now=0)
    s.cancel_admin_code()
    with pytest.raises(GuestError):
        s.redeem_code(a, code, now=1)


def test_promote_and_revoke():
    s, a, _ = setup()
    s.promote(a.public_id)
    assert a.admin
    s.revoke(a.public_id)
    assert not a.admin


def test_admin_survives_rejoin_and_ends_with_the_session():
    s, a, _ = setup()
    s.promote(a.public_id)
    assert s.join(A, "Ana 2").admin
    s.new_token()
    assert s.join(A, "Ana").admin is False


def test_admins_have_no_limits():
    s, a, _ = setup()
    s.promote(a.public_id)
    s.note_added(a, "i1", now=0)
    s.check_add(a, ["i1", "i2"], now=1)  # waiting and cooldown don't apply
    for _ in range(5):
        s.use_skip(a)
    s.use_boost(a, "i1", ["i1"])  # boosts 0 for guests
    assert a.skips_used == 0 and a.boosts_used == 0


def test_reset_gives_limits_back():
    s, _, b = setup()
    s.use_skip(b)
    s.note_added(b, "i1", now=0)
    s.reset(b.public_id)
    assert b.skips_used == 0 and b.boosts_used == 0 and b.last_add is None


def test_remove_bans_the_device_and_keeps_credit():
    s, _, b = setup()
    s.note_added(b, "i1", now=0)
    s.remove(b.public_id)
    assert B not in s.guests
    assert s.added_by("i1") == "Ben"
    with pytest.raises(GuestError):
        s.join(B, "Someone else")
    with pytest.raises(GuestError):
        s.guest(B)
    s.new_token()
    assert s.join(B, "Ben").name == "Ben"  # a new party starts fresh


# --- two sources of admin: the host and the guest Wi-Fi portal ------------------------------------
def test_a_guest_is_an_admin_from_the_host_or_from_the_portal():
    s, a, b = setup()
    assert (a.host_admin, a.portal_admin, a.admin_revoked, a.admin) == (False, False, False, False)
    assert s.set_portal_level(a, elevated=True) is True        # became an admin through this call
    assert a.admin and a.portal_admin and not a.host_admin
    assert s.set_portal_level(a, elevated=True) is False       # already one: nothing new
    s.promote(b.public_id)
    assert b.admin and b.host_admin and not b.portal_admin


def test_the_portal_level_follows_the_portal_both_ways():
    s, a, _ = setup()
    s.set_portal_level(a, elevated=True)
    assert s.set_portal_level(a, elevated=False) is False      # demoted in the portal
    assert not a.admin and not a.portal_admin
    s.set_portal_level(a, elevated=True)                        # and elevated again
    assert a.admin


def test_a_host_admin_demoted_in_the_portal_stays_an_admin():
    """Admin by code and elevated in the portal, then demoted in the portal: still an admin."""
    s, a, _ = setup()
    code = s.new_admin_code(now=0)
    s.redeem_code(a, code, now=1)
    assert s.set_portal_level(a, elevated=True) is False       # was an admin already
    s.set_portal_level(a, elevated=False)
    assert a.admin and a.host_admin and not a.portal_admin


def test_host_revoke_of_a_portal_admin_wins_over_the_portal():
    s, a, _ = setup()
    s.set_portal_level(a, elevated=True)
    s.revoke(a.public_id)
    assert not a.admin and a.admin_revoked
    for _ in range(3):                                          # every later check still says elevated
        assert s.set_portal_level(a, elevated=True) is False
        assert not a.admin
    # ... for the rest of this guest-mode session, even after leaving and joining again
    s.forget(a)
    again = s.join(A, "Ana")
    assert again.admin_revoked and s.set_portal_level(again, elevated=True) is False and not again.admin
    s.new_token()
    fresh = s.join(A, "Ana")
    assert not fresh.admin_revoked and s.set_portal_level(fresh, elevated=True) is True


def test_promotion_or_a_code_undoes_a_revoke():
    s, a, b = setup()
    for g in (a, b):
        s.set_portal_level(g, elevated=True)
        s.revoke(g.public_id)
    s.promote(a.public_id)
    assert a.admin and a.host_admin and not a.admin_revoked
    s.revoke(a.public_id)
    assert not a.admin
    code = s.new_admin_code(now=0)
    s.redeem_code(b, code, now=1)
    assert b.admin and not b.admin_revoked
    s.revoke(b.public_id)                       # revoke takes host admin away too
    assert not b.admin and not b.host_admin and b.admin_revoked


def test_revoke_clears_host_admin_and_portal_admin_comes_back_only_after_promotion():
    s, a, _ = setup()
    s.promote(a.public_id)
    s.revoke(a.public_id)
    assert not a.admin and not a.host_admin
    s.set_portal_level(a, elevated=True)
    assert not a.admin                          # the host's revoke stands
    s.promote(a.public_id)
    s.set_portal_level(a, elevated=False)
    assert a.admin                              # host-granted


def test_the_admin_announcement_is_once_per_guest_and_session():
    s, a, b = setup()
    assert s.set_portal_level(a, elevated=True) is True
    s.set_portal_level(a, elevated=False)
    assert s.set_portal_level(a, elevated=True) is False        # back again: no second toast
    assert s.set_portal_level(b, elevated=True) is True         # another guest: their own
    s.new_token()
    c = s.join(A, "Ana")
    assert s.set_portal_level(c, elevated=True) is True         # a new session


def test_the_admin_flag_still_reads_and_writes_as_host_admin():
    from couchside.core.guests import Guest
    g = Guest("device-cccccccc", "Cat", admin=True)
    assert g.admin and g.host_admin and not g.portal_admin
    g.admin = False
    assert not g.admin and not g.host_admin
    g.admin = True
    assert g.admin and g.host_admin and not g.admin_revoked
    assert not Guest("device-dddddddd", "Dan").admin


async def test_portal_admins_have_no_limits_and_admins_cannot_act_on_each_other():
    from couchside.core.admin_actions import admin_guest
    s, a, b = setup()
    s.set_portal_level(a, elevated=True)
    s.note_added(a, "i1", now=0)
    s.check_add(a, ["i1", "i2"], now=1)
    for _ in range(3):
        s.use_skip(a)
    assert a.skips_used == 0
    s.promote(b.public_id)
    for actor, target in ((b, a), (a, b)):          # host admin vs portal admin, both ways
        for action in ("reset", "remove"):
            with pytest.raises(GuestError, match="another admin"):
                await admin_guest(s, actor, target.public_id, action)
    assert A in s.guests and B in s.guests
