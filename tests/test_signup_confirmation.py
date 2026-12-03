"""Sign-up's gate, driven rather than read off the config.

HW-0015 says a registrant gets no session until they follow a link mailed to
the address they gave. What stood behind that until now was
`assert app.config["SECURITY_CONFIRMABLE"] is True` in `test_routes.py`, which
pins the setting and not the behaviour: `SECURITY_LOGIN_WITHOUT_CONFIRMATION`
set anywhere -- the deployment's `.env` included -- or a flask-security release
that changed what `CONFIRMABLE` does, leaves that assertion green while
`/register` hands out sessions again. That is the half of SEC-1 the setting
exists to close, so it is checked by driving `/register`, `/login` and the
mailed link itself.

The token is taken from the captured message rather than generated here, so
what these tests follow is the link a registrant would actually receive: the
only route to a confirmed account runs through the mailbox.
"""

import re

import pytest
from flask_security.mail_util import MailUtil

from proof_of_work import solved
from podpack.auth import user_datastore

NEWCOMER = "newcomer@example.com"
PASSWORD = "a-long-enough-password"


@pytest.fixture
def signup(app):
    """The site with address deliverability checking off.

    flask-security validates through `email_validator`, which resolves MX
    records by default -- and `example.com`, reserved for documentation, has
    none. Left on, every registration below fails the form with "Invalid email
    address", `/register` answers 200 either way, and the suite passes for the
    wrong reason. `test_password_reset.py` disables it for the same reason.
    """
    app.config["SECURITY_EMAIL_VALIDATOR_ARGS"] = {"check_deliverability": False}
    return app


@pytest.fixture
def mailbox(monkeypatch):
    """Every message flask-security sends, captured where a backend would send.

    Patched at `MailUtil.send_mail`, which is what `ReportingMailUtil` calls
    through to, so the confirmation link is read from the arguments a real
    delivery would have carried.
    """
    sent: list[dict] = []

    def capture(self, template, subject, recipient, sender, body, html, **kwargs):
        sent.append(
            {"template": template, "recipient": recipient, "body": body, "html": html}
        )

    monkeypatch.setattr(MailUtil, "send_mail", capture)
    return sent


def register(app, client, email=NEWCOMER, password=PASSWORD):
    """Sign `email` up, and insist it worked.

    The assertion is the point. Written without it, every test below passed
    while `/register` was answering 200 with "Password not provided": the form
    is flask-security's `ConfirmRegisterForm` and
    `SECURITY_PASSWORD_CONFIRM_REQUIRED` defaults on, so a registration
    missing `password_confirm` is rejected and re-rendered -- no account, no
    session and no mail, which is indistinguishable from a working gate. A
    form that stops accepting what this sends must fail these tests rather
    than satisfy them.
    """
    response = client.post(
        "/register",
        data={
            "email": email,
            "password": password,
            "password_confirm": password,
            # Proof of work, solved per post. The assertion below is what
            # makes this safe to add: a payload that stopped verifying would
            # re-render the form, create no account, and fail here rather
            # than quietly turning these tests into tests of nothing.
            "altcha": solved(client),
        },
    )
    with app.app_context():
        user = user_datastore.find_user(email=email)
    assert user is not None, (
        f"/register answered {response.status_code} and created no account: "
        "the form rejected this registration, so nothing below is being tested"
    )
    return user


def signed_in(client):
    """Whether this client holds a session flask-login would accept."""
    with client.session_transaction() as session:
        return "_user_id" in session


def confirmation_link(mailbox):
    """The /confirm URL out of the one message sent, as a path."""
    assert len(mailbox) == 1, f"expected one message, got {len(mailbox)}"
    link = re.search(r"https?://[^\s<>\"]+/confirm/[^\s<>\"]+", mailbox[0]["body"])
    assert link, f"no confirmation link in the message body:\n{mailbox[0]['body']}"
    return "/confirm/" + link.group(0).split("/confirm/", 1)[1]


def test_registering_creates_an_unconfirmed_account(signup, mailbox):
    user = register(signup, signup.test_client())
    assert user.confirmed_at is None, "the account was confirmed without the mailed link"


def test_registering_hands_out_no_session(signup, mailbox):
    """SEC-1's instant-account hole, driven: registering must not sign you in."""
    client = signup.test_client()
    register(signup, client)
    assert not signed_in(client), "/register signed the newcomer in unconfirmed"


def test_an_unconfirmed_account_cannot_sign_in(signup, mailbox):
    client = signup.test_client()
    register(signup, client)
    fresh = signup.test_client()
    response = fresh.post(
        "/login",
        data={"email": NEWCOMER, "password": PASSWORD},
        follow_redirects=True,
    )
    required = signup.config["SECURITY_MSG_CONFIRMATION_REQUIRED"][0]
    assert required in response.get_data(as_text=True), "login was not refused for want of confirmation"
    assert not signed_in(fresh), "an unconfirmed account got a session from /login"


def test_the_link_is_mailed_to_the_address_given_and_nowhere_else(signup, mailbox):
    """One message, to the address on the form -- the gate is only a gate if
    the token goes nowhere else. The template is flask-security's welcome
    mail: with confirmation on, that is the message carrying the link, rather
    than the separate `confirmation_instructions` a re-send uses."""
    register(signup, signup.test_client())
    assert [message["recipient"] for message in mailbox] == [NEWCOMER]
    assert mailbox[0]["template"] == "security/email/welcome"


def test_following_the_mailed_link_confirms_the_account(signup, mailbox):
    register(signup, signup.test_client())
    signup.test_client().get(confirmation_link(mailbox), follow_redirects=True)
    with signup.app_context():
        user = user_datastore.find_user(email=NEWCOMER)
    assert user.confirmed_at is not None, "the mailed link did not confirm the account"


def test_sign_in_works_once_the_link_has_been_followed(signup, mailbox):
    """The other side of the gate: it refuses the unconfirmed and nobody else,
    so a test that only watched login fail could be passing on a broken login."""
    register(signup, signup.test_client())
    signup.test_client().get(confirmation_link(mailbox), follow_redirects=True)
    client = signup.test_client()
    client.post("/login", data={"email": NEWCOMER, "password": PASSWORD}, follow_redirects=True)
    assert signed_in(client), "a confirmed account could not sign in"


def test_a_forged_token_confirms_nothing(signup, mailbox):
    """Control of the mailbox is the whole gate, so the token must be the only
    way through it -- not a value a stranger can compose."""
    register(signup, signup.test_client())
    signup.test_client().get("/confirm/not-a-real-token", follow_redirects=True)
    with signup.app_context():
        user = user_datastore.find_user(email=NEWCOMER)
    assert user.confirmed_at is None, "a forged token confirmed the account"
