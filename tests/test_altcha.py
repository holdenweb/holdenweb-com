"""The proof of work, on the two forms this site exposes to strangers.

podpack-altcha has its own suite -- the challenge, the registry, the field,
the replay refusal -- and none of it is repeated here. What these tests are
about is the half that lives in this repository and that nothing else can
check: that `/register` and `/reset` are the forms carrying the field, that an
unsolved post to either is *refused*, and that the cost the site runs at is
the one `config/app.toml` names.

The rest of the suite proves the other direction on every run. Each of the
sixteen tests that posts to one of these forms supplies a solved payload and
insists the post worked, so a field that stopped accepting good work would
take those with it. What none of them would notice is a field that accepted
everything, which is the failure that matters: a CAPTCHA that is not there
looks exactly like a CAPTCHA that is working. That is what the refusals below
are for, and why they assert the *consequence* -- no account, no message --
rather than the status code, which is 200 either way.
"""

import tomllib
from pathlib import Path

import pytest
from flask_security.mail_util import MailUtil
from flask_security.utils import naive_utcnow
from proof_of_work import solved

from podpack import db
from podpack.auth import user_datastore
from podpack_altcha import DEFAULT_EXPIRES

CONFIG = Path(__file__).parents[1] / "config" / "app.toml"
"""The shipped config, as conftest and two other modules use it. `tests/` is
not a package, so it is named here rather than imported."""

PASSWORD = "a-long-enough-password"
STRANGER = "stranger@example.com"


@pytest.fixture
def signup(app):
    """The site with everything *else* that could refuse a message switched off.

    Deliverability checking, for the reason three other files give:
    `example.com` has no MX record, so with it on the form refuses every
    address and these tests would pass without the proof of work existing.

    And the mail throttle, which was found doing exactly that. These tests
    were written without it and two of them -- the reset and the replay --
    stayed green through a falsification run with the field taken off both
    forms, because the registration they do first spends that recipient's
    whole budget (`mail_per_recipient_window_max = 1`) and the second message
    was being refused by HW-0038 rather than by anything here. Raised rather
    than removed: the code path is still the shipped one, it simply has room
    to let a message through, so a proof of work that stopped refusing has
    nothing left to hide behind."""
    app.config["SECURITY_EMAIL_VALIDATOR_ARGS"] = {"check_deliverability": False}
    app.config["MAIL_THROTTLE_WINDOW_MAX"] = 100
    app.config["MAIL_THROTTLE_COOLDOWN_SECONDS"] = 0
    app.config["MAIL_THROTTLE_SITE_PER_HOUR_MAX"] = 1000
    return app


@pytest.fixture
def mailbox(monkeypatch):
    """Every message that reached delivery, captured there."""
    sent: list[str] = []
    monkeypatch.setattr(
        MailUtil,
        "send_mail",
        lambda self, template, subject, recipient, *a, **k: sent.append(recipient),
    )
    return sent


def registered(client, mailbox):
    """An account made the way a visitor makes one, then confirmed.

    Confirmed because flask-security sends no password reset to an
    unconfirmed account, and that was the second thing found masking these
    refusals: with the field taken off both forms, a `/reset` post that should
    have sent mail still sent none, because the account below it had never
    followed a link. A test that cannot fail is not evidence, and this one
    could not fail twice over.

    Registered through the guarded form rather than through `user_datastore`,
    so the account's existence is itself a witness that a solved payload is
    accepted. The mailbox is emptied afterwards: what each test weighs is the
    message its own post did or did not produce."""
    client.post(
        "/register",
        data={
            "email": STRANGER,
            "password": PASSWORD,
            "password_confirm": PASSWORD,
            "altcha": solved(client),
        },
    )
    user = user_datastore.find_user(email=STRANGER)
    assert user is not None, "the guarded registration failed; nothing below is tested"
    user.confirmed_at = naive_utcnow()
    db.session.commit()
    mailbox.clear()
    return user


# --- the widget is on both pages --------------------------------------------


@pytest.mark.parametrize("path", ["/register", "/reset"])
def test_the_widget_is_on_the_page(client, path):
    """Rendered by flask-security's own unmodified template, through
    `hidden_tag()`, which is the whole reason neither template is forked
    (HW-0013). A form whose markup lost the element would still accept a
    payload from a test client, so this is the only thing standing between a
    visitor and a form they cannot submit."""
    page = client.get(path).get_data(as_text=True)
    assert "<altcha-widget" in page, f"{path} has no widget"
    assert 'name="altcha"' in page, f"{path}'s widget posts under another name"
    # Self-hosted, from this site's own origin: no request to a CDN from a
    # page a stranger is on (plan §8).
    assert "/altcha/static/altcha.min.js" in page


# --- an unsolved post is refused --------------------------------------------


def test_registering_without_the_work_creates_nothing(signup, mailbox):
    """The defence itself. Falsify it by taking `altcha` off
    `GuardedRegisterForm`: the account appears, the mail goes, and every other
    test in the suite still passes."""
    client = signup.test_client()
    response = client.post(
        "/register",
        data={
            "email": STRANGER,
            "password": PASSWORD,
            "password_confirm": PASSWORD,
        },
    )
    assert response.status_code == 200, "refusal is a re-rendered form, not a redirect"
    assert user_datastore.find_user(email=STRANGER) is None
    assert mailbox == []


def test_resetting_without_the_work_sends_nothing(signup, mailbox):
    """The other form. Falsify it the same way, by taking `altcha` off
    `GuardedForgotPasswordForm`: the reset link goes out to an address nobody
    proved anything for."""
    client = signup.test_client()
    registered(client, mailbox)

    client.post("/reset", data={"email": STRANGER})
    assert mailbox == []


def test_a_payload_cannot_be_spent_twice(signup, mailbox):
    """Replay is the obvious attack on a scheme whose work happens once: solve
    one challenge, post it a thousand times. The registry that refuses this is
    podpack-altcha's and has its own tests; what this checks is that this
    site's forms are the ones going through it, with a real table behind them
    rather than whatever a unit test stands in."""
    client = signup.test_client()
    registered(client, mailbox)
    # Solved now, after the account exists, so that the only thing wrong with
    # the second post is that the payload has already been spent.
    payload = solved(client)
    assert client.post("/reset", data={"email": STRANGER, "altcha": payload})
    assert mailbox == [STRANGER], "the first spend of a good payload was refused"
    mailbox.clear()

    client.post("/reset", data={"email": STRANGER, "altcha": payload})
    assert mailbox == [], "a spent payload bought a second message"


# --- the number the site actually runs at -----------------------------------


def test_the_configured_cost_is_what_the_site_runs(shipped_app):
    """`shipped_app` is the only fixture built without the suite's cheap cost
    (`proof_of_work.CHEAP`), so this is what stands behind that shortcut: the
    number in `[apps.altcha]` reaches the guard, and dropping the key from the
    config file fails here rather than silently halving what a bot pays.

    Read out of the file rather than written down again, so there is one place
    the cost is stated. `expires` is the opposite case -- the section names
    none, so the app's own default is what should arrive."""
    configured = tomllib.loads(CONFIG.read_text())["apps"]["altcha"]
    guard = shipped_app.extensions["altcha"]
    assert guard.cost == configured["cost"]
    assert "expires" not in configured
    assert guard.expires == DEFAULT_EXPIRES
