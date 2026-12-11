import json

from couchside.core.discovery import MassServer
from couchside.core.server_binding import (
    ServerQuestion,
    TokenBinding,
    address_key,
    load_binding,
    pick,
    question_text,
    same_address,
    save_binding,
)

HOME = "http://192.0.2.10:8095"
OTHER = "http://192.0.2.20:8095"
THIRD = "http://192.0.2.30:8095"


def srv(url, sid="home-id"):
    return MassServer(server_id=sid, name="MA", base_url=url, version="2.10.9")


def test_binding_round_trip_is_private(tmp_path):
    path = tmp_path / "couchside" / "token_server.json"
    save_binding(TokenBinding(HOME, "home-id"), path)
    assert load_binding(path) == TokenBinding(HOME, "home-id")
    assert path.stat().st_mode & 0o777 == 0o600
    save_binding(TokenBinding(None), path)            # a new token, not used yet
    assert load_binding(path) == TokenBinding(None, None)


def test_no_or_broken_binding_counts_as_none(tmp_path):
    path = tmp_path / "token_server.json"
    assert load_binding(path) is None                 # an install from before
    for text in ("{not json", "[1]", json.dumps({"base_url": 5}), json.dumps({"base_url": ""}),
                 json.dumps({"base_url": HOME, "server_id": 3})):
        path.write_text(text)
        assert load_binding(path) is None
    path.write_text(json.dumps({"base_url": HOME, "server_id": ""}))
    assert load_binding(path) == TokenBinding(HOME, None)
    path.unlink()
    path.mkdir()                                      # unreadable
    assert load_binding(path) is None


def test_addresses_compare_by_scheme_host_and_port():
    assert same_address("http://MA.local:8095/", "http://ma.local:8095")
    assert same_address("http://192.0.2.10", "http://192.0.2.10:80")
    assert same_address("https://ma.example", "https://ma.example:443")
    assert same_address("http://[FE80::1]:8095", "http://[fe80::1]:8095")
    assert not same_address(HOME, OTHER)
    assert not same_address("http://192.0.2.10:8095", "https://192.0.2.10:8095")
    assert not same_address(HOME, None) and not same_address(None, None)
    assert address_key("http://ma:99999") == "http://ma:99999"   # a port that can't be: as typed


def test_pick_keeps_trying_the_bound_address_while_it_is_announced():
    bound = TokenBinding(HOME, "home-id")
    assert pick(bound, [srv(OTHER), srv(HOME + "/")], set(), None) == (HOME, None)


def test_pick_asks_about_another_address_and_never_returns_it():
    bound = TokenBinding(HOME, "home-id")
    url, q = pick(bound, [srv(OTHER, "home-id")], set(), None)
    assert url == HOME
    assert q == ServerQuestion(old_url=HOME, new_url=OTHER, same_id=True)
    _, q = pick(bound, [srv(OTHER, "new-id")], set(), None)
    assert q.same_id is False
    _, q = pick(TokenBinding(HOME), [srv(OTHER)], set(), None)
    assert q.same_id is None                           # nothing stored to compare with


def test_pick_skips_declined_addresses_and_keeps_the_question_on_screen():
    bound = TokenBinding(HOME)
    asking = ServerQuestion(HOME, THIRD, None)
    assert pick(bound, [srv(OTHER), srv(THIRD)], set(), asking) == (HOME, asking)
    _, q = pick(bound, [srv(OTHER), srv(THIRD)], {address_key(OTHER)}, None)
    assert q.new_url == THIRD
    assert pick(bound, [srv(OTHER)], {address_key(OTHER)}, None) == (HOME, None)
    assert pick(bound, [], set(), asking) == (HOME, None)   # gone: the question goes too


def test_pick_without_a_recorded_address_sends_nowhere_and_asks():
    url, q = pick(None, [srv(HOME)], set(), None)
    assert url is None and q == ServerQuestion(None, HOME, None)
    assert pick(None, [], set(), None) == (None, None)


def test_question_texts_name_both_addresses():
    title, body = question_text(ServerQuestion(HOME, OTHER, True))
    assert title == "Use a different Music Assistant?"
    assert HOME in body and OTHER in body and "can't be checked" in body
    assert "different server ID" in question_text(ServerQuestion(HOME, OTHER, False))[1]
    assert "server ID" not in question_text(ServerQuestion(HOME, OTHER, None))[1]
    title, body = question_text(ServerQuestion(None, HOME, None))
    assert title == "Send your login to this Music Assistant?" and HOME in body
