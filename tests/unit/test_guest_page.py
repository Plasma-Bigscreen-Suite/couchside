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
    assert '$("retry").onclick' in html and "await tryJoin($(\"name\").value);" in html
    # a page loaded with a saved name shows why the automatic join failed
    assert "join(saved).catch((e) => showJoin(e))" in html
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
