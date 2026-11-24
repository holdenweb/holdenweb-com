"""Signing out, which is a POST and has to be offered as one.

flask-security-too 5.9 changed the default of `SECURITY_LOGOUT_METHODS` from
`["GET", "POST"]` to `["POST"]`. The bluebar's Sign Out was an `<a>` from the
day the Bootstrap dropdown was retired, and the 5.8.2 -> 5.9.2 lock bump on
2026-11-01 turned it into a 405 that leaves the visitor signed in. It shipped
that way in r1.10.0, r1.11.0a1 and r1.12.0 before anyone clicked it, because
nothing here exercised logout. These are that missing cover.
"""

import re
from datetime import datetime, timezone

import pytest
from flask_security import hash_password

from podpack import db
from podpack.auth import user_datastore

EMAIL = "someone@example.com"
PASSWORD = "x" * 12


@pytest.fixture
def signed_in(app, client):
    """A client holding a real session, won through the login form.

    Through the form rather than by writing `_user_id` into the session, so
    that what is signed out is what a visitor's sign-in actually produced.
    `check_deliverability` off because example.com has no MX records and
    flask-security validates the address on the way in.
    """
    app.config["SECURITY_EMAIL_VALIDATOR_ARGS"] = {"check_deliverability": False}
    with app.app_context():
        user_datastore.create_user(
            email=EMAIL,
            password=hash_password(PASSWORD),
            active=True,
            confirmed_at=datetime.now(timezone.utc),
        )
        db.session.commit()
    assert client.post("/login", data={"email": EMAIL, "password": PASSWORD}).status_code == 302
    return client


def test_the_logout_route_refuses_get(signed_in):
    """The upstream change itself, pinned: should a later release allow GET
    again this goes red, and the form below becomes a free choice rather than
    the only thing that works."""
    response = signed_in.get("/logout")
    assert response.status_code == 405
    assert "POST" in response.headers["Allow"]


def test_sign_out_is_offered_as_a_post(signed_in):
    """The bug was a link to a POST-only route, so the shape of the markup is
    the thing to hold: a form, and no anchor that would 405."""
    body = signed_in.get("/").get_data(as_text=True)
    assert '<form action="/logout" method="post">' in body
    assert 'href="/logout"' not in body


def test_signing_out_ends_the_session(signed_in):
    """End to end, through the markup rather than past it.

    The route and method come out of the served page, so this cannot pass on
    a page whose Sign Out does not work: hard-coding `post("/logout")` here
    would go green against the broken `<a>` template, which is the whole bug.
    No CSRF token is sent, as the form sends none -- SECURITY_LOGOUT_CSRF is
    off, so the view forces csrf_valid itself.
    """
    menu = re.search(
        r'<form action="([^"]+)" method="(\w+)">\s*<button[^>]*>\s*Sign Out',
        signed_in.get("/").get_data(as_text=True),
    )
    assert menu, "the page offers no Sign Out form to submit"
    action, method = menu.group(1), menu.group(2)

    assert getattr(signed_in, method.lower())(action).status_code == 302
    assert 'href="/login"' in signed_in.get("/").get_data(as_text=True)
