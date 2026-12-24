import mimetypes
import re
from pathlib import Path

import pytest

from cats_eye import dashboard, paths
from cats_eye.clock import FakeClock
from cats_eye.dashboard.app import TOKEN_HEADER, create_app
from tests.builders import LA, local
from tests.dash_helpers import ORIGIN, PORT, TOKEN, app_for, client_for, client_of, post


def test_the_page_is_served_to_the_local_address_only(home):
    client = client_for(home)
    assert client.get("/").status_code == 200
    assert client.get("/", base_url=f"http://localhost:{PORT}").status_code == 200
    for host in ("evil.example", f"evil.example:{PORT}", "127.0.0.1:9999", "127.0.0.1"):
        assert client.get("/", base_url=f"http://{host}").status_code == 403


def _changing(home):
    """An app with one route that changes something, as later tasks add."""
    app = app_for(home)
    app.add_url_rule("/api/change", "change", lambda: {"done": True}, methods=["POST"])
    return client_of(app)


def test_a_change_needs_the_token_and_our_own_origin(home):
    client = _changing(home)
    good = {TOKEN_HEADER: TOKEN, "Origin": ORIGIN}
    assert client.post("/api/change", headers=good).status_code == 200
    for headers in (
        {"Origin": ORIGIN},  # no token
        {TOKEN_HEADER: "wrong", "Origin": ORIGIN},
        {TOKEN_HEADER: TOKEN},  # no Origin
        {TOKEN_HEADER: TOKEN, "Origin": "http://evil.example"},
        {TOKEN_HEADER: TOKEN, "Origin": "http://127.0.0.1:9999"},
    ):
        assert client.post("/api/change", headers=headers).status_code == 403


def test_a_change_sent_as_the_page_sends_it_is_accepted(home):
    assert post(_changing(home), "/api/change", {"job": "build"}).status_code == 200


def test_a_token_that_is_not_plain_ascii_is_refused_not_an_error(home):
    client = _changing(home)
    headers = {TOKEN_HEADER: "tést-token", "Origin": ORIGIN}
    assert client.post("/api/change", headers=headers).status_code == 403


def test_the_address_on_port_80_is_named_as_browsers_name_it(home):
    """A browser leaves the port out of the Host and Origin headers for port 80."""
    app = create_app(home, FakeClock(local(9, 30)), LA, port=80, token=TOKEN, boot="test")
    app.add_url_rule("/api/change", "change", lambda: {"done": True}, methods=["POST"])
    client = app.test_client()
    here = "http://127.0.0.1"
    assert client.get("/", base_url=here).status_code == 200
    headers = {TOKEN_HEADER: TOKEN, "Origin": here}
    assert client.post("/api/change", base_url=here, headers=headers).status_code == 200
    assert client.get("/", base_url="http://evil.example").status_code == 403


def test_no_answer_lets_another_site_read_it(home):
    client = _changing(home)
    answers = [
        client.get("/"),
        client.get("/static/cats-eye.css"),
        client.get("/nothing-here"),
        client.options("/api/change", headers={"Origin": "http://evil.example"}),
        client.post("/api/change", headers={"Origin": "http://evil.example"}),
    ]
    for answer in answers:
        assert not [n for n in answer.headers.keys() if n.lower().startswith("access-control-")]
        assert answer.headers["X-Content-Type-Options"] == "nosniff"
        assert answer.headers["X-Frame-Options"] == "DENY"
        assert answer.headers["Cross-Origin-Resource-Policy"] == "same-origin"
        assert answer.headers["Content-Security-Policy"] == (
            "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        )
    assert answers[0].headers["Cache-Control"] == "no-store"
    assert answers[1].headers["Cache-Control"] == "no-cache"
    assert answers[3].status_code == 403


def test_every_answer_sends_no_referrer(home):
    client = _changing(home)
    for answer in (client.get("/"), client.get("/static/cats-eye.css"), client.get("/x")):
        assert answer.headers["Referrer-Policy"] == "no-referrer"


def test_options_is_refused_even_with_the_token_and_our_origin(home):
    client = _changing(home)
    good = {TOKEN_HEADER: TOKEN, "Origin": ORIGIN}
    assert client.options("/api/change", headers=good).status_code == 403


def test_the_page_carries_the_token_and_the_dark_reader_marker(home):
    body = client_for(home).get("/").get_data(as_text=True)
    assert '<meta name="cats-eye-token" content="test-token">' in body
    assert '<meta name="darkreader-lock">' in body
    assert '<meta name="color-scheme" content="light dark">' in body
    assert "cats-eye" in body


def test_the_page_links_its_stylesheet_and_icon_and_both_are_served(home):
    client = client_for(home)
    body = client.get("/").get_data(as_text=True)
    assert 'href="/static/cats-eye.css"' in body and 'href="/static/eye.svg"' in body
    assert client.get("/static/cats-eye.css").status_code == 200
    assert client.get("/static/eye.svg").status_code == 200
    for look in ("good", "busy", "bad", "none"):  # the home page's script puts these in its place
        assert f'data-{look}="/static/eye-{look}.svg"' in body
        answer = client.get(f"/static/eye-{look}.svg")
        assert (answer.status_code, answer.mimetype) == (200, "image/svg+xml")


def test_the_page_has_no_inline_script_or_style(home):
    body = client_for(home).get("/").get_data(as_text=True)
    assert [tag for tag in re.findall(r"<script\b[^>]*>", body) if "src=" not in tag] == []
    assert "<style" not in body
    assert 'style="' not in body
    assert "onclick=" not in body


def test_the_home_page_is_a_shell_the_scripts_fill(home):
    body = client_for(home).get("/").get_data(as_text=True)
    assert '<script type="module" src="/static/home.js"></script>' in body
    assert '<script src="/static/theme.js"></script>' in body
    assert "<noscript>" in body


def test_no_script_builds_html_from_text():
    static = Path(dashboard.__file__).parent / "static"
    scripts = sorted(static.glob("*.js"))
    assert scripts
    for script in scripts:
        text = script.read_text(encoding="utf-8")
        for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
            assert banned not in text, f"{script.name} uses {banned}"


def test_scripts_and_styles_are_sent_as_what_they_are_whatever_the_pc_says(
    home, monkeypatch: pytest.MonkeyPatch
):
    """Python takes a file's type from the Windows registry, where .js can be text/plain. With
    nosniff a browser runs no script and applies no stylesheet sent with another type."""
    mimetypes.guess_type("x.js")  # so the table below is the one in use
    for ending in (".js", ".css", ".svg"):
        monkeypatch.setitem(mimetypes.types_map, ending, "text/plain")
    client = client_for(home)
    for name, kind in (
        ("home.js", "text/javascript"),
        ("theme.js", "text/javascript"),
        ("cats-eye.css", "text/css"),
        ("eye.svg", "image/svg+xml"),
    ):
        answer = client.get(f"/static/{name}")
        assert (answer.status_code, answer.mimetype) == (200, kind), name


def _failing(home: Path):
    app = app_for(home)

    def boom():
        raise RuntimeError("secret-text")

    app.add_url_rule("/boom", "boom", boom)
    app.add_url_rule("/api/boom", "api_boom", boom)
    return client_of(app)


def test_an_error_in_a_view_says_nothing_about_itself(home):
    client = _failing(home)
    answer = client.get("/boom")
    assert answer.status_code == 500
    body = answer.get_data(as_text=True)
    assert "secret-text" not in body and "Traceback" not in body
    assert "Something went wrong. The dashboard log has details." in body
    log = (paths.logs_dir(home) / "dashboard.log").read_text(encoding="utf-8")
    assert "RuntimeError" in log
    assert "secret-text" not in log  # only the class name of an error not built to be safe


def test_an_error_under_api_is_answered_as_json(home):
    answer = _failing(home).get("/api/boom")
    assert answer.status_code == 500
    assert answer.get_json() == {"error": "Something went wrong. The dashboard log has details."}
    assert answer.headers["Cache-Control"] == "no-store"


def test_debug_is_off(home, monkeypatch: pytest.MonkeyPatch):
    assert app_for(home).debug is False
    monkeypatch.setenv("FLASK_DEBUG", "1")
    assert app_for(home).debug is False
