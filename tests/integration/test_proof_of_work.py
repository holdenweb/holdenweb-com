"""The proof of work, solved by a real browser on a real page.

`tests/test_altcha.py` proves the other three quarters of this: the widget is
in the markup, an unsolved post is refused, a spent payload cannot be spent
again. What no test client can reach is whether the thing a visitor is handed
actually *works* -- and that is the half with the history. A page whose script
is dead on arrival renders exactly like one whose script runs, and the only
witness is a browser.

So this module brings its own site, the way `test_sign_out.py` does and for
the same reason: it serves this checkout on a loopback port rather than
pointing at a deployment, because what is under test is this repository's
markup and this version of the vendored asset.

At the shipped cost, deliberately. 2500 was chosen from a browser
measurement, and this is the only place that figure is exercised by a browser
rather than asserted in a config test; the fast suite runs at the band's floor
(`tests/proof_of_work.py`). A solve here takes around half a second and can
take two.

What this catches that nothing else does: the asset 404ing, the bundle failing
to parse, a Content-Security-Policy refusing its worker, a widget major that
has renamed its attributes, and a protocol mismatch between the widget and the
library. All of those leave every other test in the repository green.
"""

import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import Page, expect

SITE_ROOT = Path(__file__).parents[2]
CONFIG = SITE_ROOT / "config" / "app.toml"

NEWCOMER = "browser-check@example.com"
PASSWORD = "a-long-enough-password"

ALREADY_OFF_SITE = frozenset({"fonts.googleapis.com", "fonts.gstatic.com"})
"""Hosts this site's chrome already reaches, before any of this was added.

`base.html` loads Cabin from Google Fonts, so a page a stranger is on has
always made one request off this origin. That is not this change's doing and
not this test's to settle; what the test is for is that *the proof of work*
adds nothing to the list. Pinning the set rather than waiving the check is
what keeps that true: a widget release that reached for a CDN would put a new
host here and fail, which a blanket "no third party" could not do without
failing today.

`fonts.gstatic.com` is where the stylesheet from the first host points for the
font files themselves. It appears only when that stylesheet actually loads,
which on a laptop with no network -- or in CI -- it does not; it is listed
because the test should not care which of those a run gets.
"""


@pytest.fixture(scope="session")
def served(tmp_path_factory: pytest.TempPathFactory, playwright):
    """This checkout, serving on a loopback port, and the app object itself.

    Both, because the page is only half the evidence. A browser that somehow
    reached a *different* server -- the deployment the sibling tests point at,
    or the server `test_sign_out.py` stands up -- would see the same site and
    the same flash, and this test would pass having proved nothing. Asking
    this app's own database whether the account appeared is what makes that
    impossible.

    Session-scoped for the reason `test_sign_out.py` gives: pytest-playwright's
    session-scoped `browser_context_args` asks for `base_url`, and a
    module-scoped override of it is a ScopeMismatch rather than an override.
    Every `goto` below is still absolute, so a `base_url` cached from another
    module cannot silently redirect this one.
    """
    if not Path(playwright.chromium.executable_path).exists():
        pytest.skip("no chromium: run `uv run playwright install chromium`")

    from werkzeug.serving import make_server

    tmp = tmp_path_factory.mktemp("altcha-site")
    # Read at create_app, so they have to be in the environment before the
    # import below, and out of it afterwards -- a stray
    # SQLALCHEMY_DATABASE_URI pointing at a deleted scratch file is a horrible
    # thing to leave for whatever runs next.
    settings = dict(
        SECRET_KEY="test-secret-key",
        SQLALCHEMY_DATABASE_URI=f"sqlite:///{tmp / 'site.db'}",
        SECURITY_PASSWORD_SALT="test-password-salt",
        MAIL_PASSWORD="test-mail-password",
        ALTCHA_HMAC_SECRET="test-altcha-hmac-secret",
    )
    restore = {name: os.environ.get(name) for name in settings}
    os.environ.update(settings)

    from holdenweb import create_app
    from podpack import db

    app = create_app(
        {
            "MAIL_BACKEND": "dummy",
            # example.com is reserved for documentation and has no MX record,
            # so with deliverability checking on the form would refuse the
            # address and the proof of work would never be reached.
            "SECURITY_EMAIL_VALIDATOR_ARGS": {"check_deliverability": False},
        },
        config_path=CONFIG,
        data_root=tmp / "data",
        log_root=tmp / "logs",
    )
    with app.app_context():
        db.create_all()

    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield SimpleNamespace(url=f"http://127.0.0.1:{server.server_port}", app=app)
    finally:
        server.shutdown()
        thread.join(timeout=5)
        for name, was in restore.items():
            if was is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = was


@pytest.fixture(scope="session")
def base_url(served) -> str:
    """Shadows the session fixture in `conftest.py`, which resolves a
    deployment and skips when none answers. This module is not testing a
    deployment, and the skip would take its tests with it."""
    return served.url


def test_a_browser_solves_the_challenge_and_the_form_is_accepted(
    page: Page, served
) -> None:
    """The whole journey, with every step the visitor's.

    Falsified three ways, each watched go red, and all three at the same
    assertion -- that the POST carried a payload:

    * the vendored asset moved aside, so the script 404s;
    * the bundle replaced with one that throws on load, which is what a
      release that did not parse would look like;
    * `altcha = AltchaField()` taken off `GuardedRegisterForm`.

    The third is why the POST body is inspected at all rather than only the
    page. A form with no check accepts everything, so it lands on the same
    confirmation page as one that passed, and every assertion about what the
    visitor sees stays green while the defence is gone.

    What the console and uncaught-error handlers below are for is the
    *message*: by the time the payload is missing, the reason is in the
    browser's log and nowhere else.
    """
    problems: list[str] = []
    fetched: list[str] = []

    def note_console(message) -> None:
        """Console errors, minus the ones the site's own fonts produce.

        A subresource that will not load logs `Failed to load resource` with
        no URL in its text -- the address is in `location`. Without this
        filter the test fails whenever Google Fonts is slow or absent, which
        is a property of the network and not of anything here.
        """
        if message.type != "error":
            return
        where = urlsplit((message.location or {}).get("url", "")).netloc
        if where not in ALREADY_OFF_SITE:
            problems.append(f"{message.type}: {message.text}")

    def note_page_error(error) -> None:
        """An uncaught exception, which is the failure this module exists for:
        a bundle that does not parse, or throws on load, leaves a page that
        renders perfectly and a widget that will never produce a payload."""
        problems.append(f"uncaught: {error}")

    def note_request(request) -> None:
        # The URL, not the Request: playwright refuses a bound builtin as a
        # handler (`'builtin_function_or_method' object has no attribute
        # '_pw_impl_instance_'`), and a plain list of strings outlives the
        # page either way.
        fetched.append(request.url)

    page.on("console", note_console)
    page.on("pageerror", note_page_error)
    page.on("request", note_request)

    page.goto(f"{served.url}/register")
    page.get_by_role("textbox", name="Email Address").fill(NEWCOMER)
    page.get_by_label("Password", exact=True).fill(PASSWORD)
    page.get_by_label("Retype Password").fill(PASSWORD)

    # The POST itself is watched, because what it carries is the evidence.
    # The widget's whole job is to put a payload in this body; a form that
    # submits without one has failed even if the server happens to accept it.
    with page.expect_request(
        lambda request: request.method == "POST"
        and urlsplit(request.url).path.rstrip("/").endswith("/register")
    ) as posted:
        page.get_by_role("button", name="Register").click()

    body = parse_qs(posted.value.post_data or "")
    assert "altcha" in body, (
        "the browser posted no `altcha` field: the widget is not on the form, "
        "its name no longer matches, or its script never ran. Fields sent: "
        f"{sorted(body)}. Page errors: {problems or 'none'}"
    )
    payload = body["altcha"][0]
    assert len(payload) > 100, (
        f"the `altcha` field was {len(payload)} characters, which is not a "
        "solved challenge. The script did not run, or ran and failed -- "
        f"console errors: {problems or 'none'}"
    )

    # And the server agreed. flask-security answers 200 to a refused
    # registration by re-rendering the form, so the page is not the proof --
    # the account is.
    expect(page.get_by_text("please click on the link in the email")).to_be_visible()
    with served.app.app_context():
        from podpack.auth import user_datastore

        assert user_datastore.find_user(email=NEWCOMER) is not None, (
            "the browser's registration was refused. The payload reached the "
            "server, so the solve itself is what the guard rejected"
        )

    assert not problems, f"the page logged errors: {problems}"

    # Self-hosted, which is the claim this app makes in place of a CAPTCHA
    # service. `blob:` is the widget building its own hashing worker, and
    # ALREADY_OFF_SITE is what this page reached for before any of this.
    strangers = sorted(
        {
            urlsplit(url).netloc
            for url in fetched
            if not url.startswith((served.url, "blob:", "data:"))
        }
        - ALREADY_OFF_SITE
    )
    assert not strangers, (
        f"the page fetched from a host it did not use before: {strangers}. "
        "The widget is vendored into this site's own static folder precisely "
        "so that a visitor to a login form makes no request to a CDN"
    )
