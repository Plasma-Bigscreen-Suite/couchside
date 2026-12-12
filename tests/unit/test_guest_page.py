import re
from pathlib import Path

import pytest

PAGE = Path(__file__).parents[2] / "src/couchside/web/guest.html"


def test_page_is_self_contained():
    html = PAGE.read_text()
    # no external requests: no absolute URLs, scripts or styles from elsewhere
    assert not re.search(r"""(src|href)=["']https?://""", html)
    assert "<script src" not in html and "<link" not in html


def test_page_uses_relative_api_paths():
    html = PAGE.read_text()
    assert 'new URL("api/" + p, location.href)' in html
    assert "fetch(\"/" not in html and "fetch('/" not in html


def test_page_never_renders_server_text_as_html():
    html = PAGE.read_text()
    assert "innerHTML" not in html


def test_page_is_packaged():
    text = (Path(__file__).parents[2] / "pyproject.toml").read_text()
    assert "web/*.html" in text


def test_skip_names_the_song_being_skipped():
    html = PAGE.read_text()
    assert 'act($("skip"), "skip", { currentItemId: last.nowPlaying.itemId }' in html


def test_admin_controls_use_the_admin_api():
    html = PAGE.read_text()
    for route in ("admin/queue", "admin/volume", "admin/shuffle", "admin/speaker", "admin/guest", '"code"'):
        assert route in html
    assert 'autocomplete="one-time-code"' in html


# --- the guest Wi-Fi portal check ----------------------------------------------------------------
def test_join_screen_has_a_message_and_a_try_again_button():
    html = PAGE.read_text()
    assert '<p id="joinMsg" class="notice hidden" role="alert"></p>' in html
    assert '<button id="retry" type="button" class="ghost hidden">Try again</button>' in html
    assert '$("retry").onclick' in html and "await start($(\"name\").value);" in html
    # a page loaded with a saved name shows why the automatic join failed
    assert 'start(store.get("couchside-name") || "", true);' in html
    assert "if (quiet || joinProblem(e)) showJoin(e); else toast(e.message);" in html
    # a phone the portal turned away mid-party goes back to the join screen, saying why
    assert html.count("portalDenied(e)") >= 3
    assert "err.code = data.code" in html


@pytest.fixture
def join_problem(qt_app):
    QtQml = pytest.importorskip("PySide6.QtQml")
    html = PAGE.read_text()
    src = html[html.index("// BEGIN joinProblem"):html.index("// END joinProblem")]
    engine = QtQml.QJSEngine()
    engine.evaluate(src)
    fn = engine.globalObject().property("joinProblem")

    def call(code=None, message=""):
        err = engine.newObject()
        if code is not None:
            err.setProperty("code", code)
        err.setProperty("message", message)
        result = fn.call([err])
        assert not result.isError(), result.toString()
        return result.toVariant()
    return call


def test_join_problem_messages(join_problem):
    assert join_problem("verification_unavailable", "anything") == \
        {"message": "Guest verification is unavailable", "retry": True}
    assert join_problem("portal_denied", "Sign in to the guest Wi-Fi first") == \
        {"message": "Sign in to the guest Wi-Fi first", "retry": False}
    assert join_problem("portal_denied") == {"message": "This phone isn't allowed to join", "retry": False}
    # every other failure keeps the old behaviour (a toast, no message on the join screen)
    assert join_problem("", "Enter a name") is None and join_problem() is None


# --- the name from the guest Wi-Fi portal ----------------------------------------------------------
def test_page_asks_for_the_portal_name_and_joins_under_it():
    html = PAGE.read_text()
    assert 'portalName = portalNameOf(await call("GET", "name"));' in html
    # with a portal name the page posts no name (the server uses the portal's) and hides the field
    assert 'await join(portalName ? "" : typed);' in html
    assert '$("nameField").classList.toggle("hidden", !!portalName);' in html
    assert '$("name").required = !portalName;' in html
    # shown as text only, never as markup
    assert '$("asName").textContent = portalName ?' in html
    assert '<p id="asName" class="hidden"></p>' in html
    # a portal name isn't saved as a typed one
    assert 'if (!portalName) store.set("couchside-name", r.name);' in html
    # a denial or an outage while asking is shown like on joining; anything else: type a name
    assert "catch (e) { portalName = null; if (joinProblem(e)) throw e; }" in html


@pytest.fixture
def portal_name_of(qt_app):
    QtQml = pytest.importorskip("PySide6.QtQml")
    html = PAGE.read_text()
    src = html[html.index("// BEGIN portalNameOf"):html.index("// END portalNameOf")]
    engine = QtQml.QJSEngine()
    engine.evaluate(src)
    fn = engine.globalObject().property("portalNameOf")

    def call(js):
        result = fn.call([engine.evaluate("(" + js + ")")])
        assert not result.isError(), result.toString()
        return result.toVariant()
    return call


def test_portal_name_of(portal_name_of):
    assert portal_name_of('{"name": "Maya Chen"}') == "Maya Chen"
    assert portal_name_of('{"name": "<b>x</b>"}') == "<b>x</b>"     # text, set with textContent
    for no_name in ('{"name": null}', "{}", '{"name": ""}', '{"name": "  "}', '{"name": 5}',
                    '{"name": ["Maya"]}', "null", "undefined"):
        assert portal_name_of(no_name) is None, no_name


# --- auto-play playlists (admin panel) -------------------------------------------------------------
def _admin_panel(html):
    start = html.index('<section id="adminPanel"')
    return html[start:html.index("</section>", start)]


def test_autoplay_section_is_inside_the_admin_panel_between_speakers_and_guests():
    html = PAGE.read_text()
    panel = _admin_panel(html)
    assert 'id="autoplay"' in panel and 'id="autoplay"' not in html.replace(panel, "")
    assert panel.index('id="speakers"') < panel.index('id="autoplay"') < panel.index('id="guests"')
    assert "<h2>Auto-play</h2>" in panel
    assert "When the queue runs out, songs come from:" in panel
    # the input and the results sit outside the part that refresh rebuilds
    assert 'id="autoplayQuery"' in panel and 'maxlength="500"' in panel and 'aria-label="' in panel
    assert 'id="autoplayList"' in panel and 'id="autoplayResults"' in panel
    assert "info.autoplay" in html
    assert "No playlists yet — add one and it will play when the queue runs out" in html
    assert "Nothing found" in html


def test_autoplay_never_uses_inner_html_or_inline_handlers():
    html = PAGE.read_text()
    assert "innerHTML" not in html
    assert not re.search(r"\son(click|submit|keydown)=", html)


def test_autoplay_calls_both_endpoints_with_the_documented_bodies():
    html = PAGE.read_text()
    assert 'call("POST", "admin/autoplay/find", { deviceId, query })' in html
    assert 'act(btn, "admin/autoplay", { action: "add", uri: p.uri }' in html
    assert 'act(rm, "admin/autoplay", { action: "remove", uri: p.uri }' in html


def test_autoplay_shows_the_count_only_when_it_is_a_number():
    html = PAGE.read_text()
    assert 'typeof p.count === "number"' in html
    assert " songs" in html
