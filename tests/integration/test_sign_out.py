"""Signing out through the menu, in a real browser, with a real click.

The 405 that prompted this was invisible to everything the site had: the unit
tests never fetched /logout, and the integration suite cannot sign in --
`test_the_login_form_is_usable` says why, and it is right. A credential that
reaches a deployed target is a credential this repository would be carrying.

So this module brings its own site. It stands the real application up on a
loopback port with a scratch SQLite database and one account whose password it
generates here, and points Playwright at that instead of `--base-url`. What is
under test is this checkout's markup, CSS and flask-security version -- which
is where the bug was -- so a local server tests it exactly as well as a remote
one would, and signs in without being trusted with anything.

Separate from `tests/test_logout.py`, which asserts the same behaviour through
the test client in half a second. This is the one that would have caught a
`<details>` that will not open, a button the stylesheet hides, or a form the
browser declines to submit -- none of which a test client can see.
"""

import os
import secrets
import threading
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import Page, expect

SITE_ROOT = Path(__file__).parents[2]
CONFIG = SITE_ROOT / "config" / "app.toml"

EMAIL = "someone@example.com"
PASSWORD = "test-" + secrets.token_urlsafe(12)
"""Generated here, used here, never written down.

HW's rule is that a test must not depend on a secret it did not set itself;
this one is set, used and dropped inside this module, and the account it opens
exists only in a database that pytest deletes.
"""


@pytest.fixture(scope="session")
def base_url(tmp_path_factory: pytest.TempPathFactory, playwright):
    """The real site, served on a loopback port for the life of this module.

    Session-scoped because pytest-playwright's own session-scoped
    `browser_context_args` asks for `base_url`, and a module-scoped one is a
    ScopeMismatch error rather than an override. It is still only visible to
    this module, which is where it is defined.

    Shadows the session fixture in conftest.py, which resolves a deployment
    and skips when none answers: this module is not testing a deployment.
    `werkzeug.serving.make_server` rather than the app's own `run`, so the
    port can be 0 -- the kernel picks one free, and parallel runs or a dev
    server already on 8460 cannot collide with it.

    CSRF stays on, as it is on the site: the Sign Out form sends no token, and
    whether that is accepted is precisely what the browser is here to find
    out.
    """
    # The suite beside this one skips in CI because nothing is listening at
    # its target, and so never reaches a browser. This module supplies its own
    # target and would sail past that guard into a failed launch, where
    # HW-0029 wants a skip -- hence the check here.
    #
    # Asked of pytest-playwright's own session instance rather than a fresh
    # `sync_playwright()`. Nesting one inside another raises, and the first
    # version of this caught that with the browsers themselves: run alone it
    # passed, run after the rest of the directory it reported no chromium on a
    # machine that has three.
    if not Path(playwright.chromium.executable_path).exists():
        pytest.skip("no chromium: run `uv run playwright install chromium`")

    from werkzeug.serving import make_server

    tmp = tmp_path_factory.mktemp("logout-site")
    # podpack reads these at create_app, so they have to be in the environment
    # before the import below -- and out of it afterwards, because a stray
    # SQLALCHEMY_DATABASE_URI pointing at a deleted scratch file is a horrible
    # thing to leave lying around for whatever runs next.
    settings = dict(
        SECRET_KEY="test-secret-key",
        SQLALCHEMY_DATABASE_URI=f"sqlite:///{tmp / 'site.db'}",
        SECURITY_PASSWORD_SALT="test-password-salt",
        MAIL_PASSWORD="test-mail-password",
        # Declared by the altcha app, so the site will not boot without it.
        # Nothing here posts to a guarded form -- this signs in, which is not
        # one -- but the secret has to exist for the site to exist.
        ALTCHA_HMAC_SECRET="test-altcha-hmac-secret",
    )
    restore = {name: os.environ.get(name) for name in settings}
    os.environ.update(settings)

    from flask_security import hash_password

    from holdenweb import create_app
    from podpack import db
    from podpack.auth import user_datastore

    app = create_app(
        {
            "MAIL_BACKEND": "dummy",
            # example.com is reserved for documentation and has no MX records,
            # so the login form would reject the address before it ever looked
            # for the account.
            "SECURITY_EMAIL_VALIDATOR_ARGS": {"check_deliverability": False},
        },
        config_path=CONFIG,
        data_root=tmp / "data",
        log_root=tmp / "logs",
    )
    with app.app_context():
        db.create_all()
        user_datastore.create_user(
            email=EMAIL,
            password=hash_password(PASSWORD),
            active=True,
            confirmed_at=datetime.now(timezone.utc),
        )
        db.session.commit()

    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join(timeout=5)
        for name, was in restore.items():
            if was is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = was


@pytest.fixture
def signed_in(page: Page, base_url: str) -> Page:
    """A browser holding a session, won through the form like a visitor."""
    page.goto(f"{base_url}/login")
    page.get_by_role("textbox", name="Email Address").fill(EMAIL)
    page.get_by_label("Password", exact=True).fill(PASSWORD)
    page.get_by_role("button", name="Login").click()

    expect(page.locator(".bluebar .acct > summary")).to_have_text(EMAIL)
    return page


def test_clicking_sign_out_signs_the_visitor_out(signed_in: Page, base_url: str) -> None:
    """Open the account menu, click Sign Out, and be signed out.

    Every step is the visitor's: the menu is a native `<details>` and has to
    be opened before the item exists to click, the item is found by its
    accessible name rather than by a selector only this test knows, and the
    POST is watched so that a form which renders but goes nowhere cannot pass.
    """
    signed_in.locator(".bluebar .acct > summary").click()
    sign_out = signed_in.get_by_role("button", name="Sign Out")
    assert sign_out.count() == 1, (
        "the open account menu offers no Sign Out button: either the menu did "
        "not open, or Sign Out is still an <a href=\"/logout\">, which has "
        "answered 405 since flask-security-too 5.9"
    )
    expect(sign_out).to_be_visible()

    # Any request to /logout, not only a POST: a form that reverted to GET
    # should fail on the 405 it earns, with that number in the message, rather
    # than time out waiting for a POST that is never coming. Matched on the
    # path, because a GET form submits to `/logout?` -- measured, by watching
    # this very check time out instead of reporting the 405 it had provoked.
    with signed_in.expect_response(
        lambda r: urlsplit(r.url).path.rstrip("/").endswith("/logout")
    ) as logout:
        sign_out.click()

    assert logout.value.request.method == "POST", (
        f"Sign Out sent {logout.value.request.method} /logout; the route has "
        "taken POST alone since flask-security-too 5.9"
    )
    assert logout.value.status < 400, (
        f"POST /logout answered {logout.value.status}. A 405 here is the "
        "regression this test exists for: /logout takes POST alone since "
        "flask-security-too 5.9, so Sign Out has to be a form, not a link."
    )

    # The session is gone on the server, not merely on the page we were left
    # with: ask for the front page afresh and the bluebar offers a login.
    signed_in.goto(base_url)
    expect(signed_in.locator(".bluebar").get_by_role("link", name="login")).to_be_visible()
    expect(signed_in.locator(".bluebar .acct")).to_have_count(0)
