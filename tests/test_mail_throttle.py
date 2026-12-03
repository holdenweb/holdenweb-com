"""The mail throttle, driven rather than read off the config.

HW-0038. A third party complained of being mail-bombed: `/register`,
`/confirm` and `/reset` each turned one unauthenticated request into one
message, and nothing bounded any of them.

Every test here is paired with the mechanism that makes it fail, named in its
docstring, and each of those was disabled once and watched go red -- podpack
CLAUDE.md §8, because a test that cannot fail is not evidence. The falsification
runs are recorded in HW-0038.

Note what the existing suites already prove on the way past: `mailbox` here and
in `test_signup_confirmation.py` patches `MailUtil.send_mail`, the *parent*, and
`ReportingMailUtil` reaches it only after the throttle has allowed the message.
So a throttle that dropped everything would empty those mailboxes and fail them,
rather than letting them pass having attempted no send.
"""

import os
from datetime import timedelta
from pathlib import Path

import pytest
from flask_security.mail_util import MailUtil
from flask_security.utils import naive_utcnow

from proof_of_work import solved
from holdenweb import create_app, mail_util
from holdenweb.models import MailSendLog
from holdenweb.throttle import (
    _bucket,
    current_bucket,
    normalise,
    permitted,
    reserve,
)
from podpack import db
from podpack.auth import user_datastore

CONFIG = Path(__file__).parents[1] / "config" / "app.toml"
"""The shipped config, as conftest and test_mail.py both use. `tests/` is not
a package, so it is named here rather than imported."""

PASSWORD = "a-long-enough-password"
VICTIM = "victim@example.com"


@pytest.fixture
def signup(app):
    """The site with address deliverability checking off, and no cooldown.

    `example.com` is reserved for documentation and has no MX record, so with
    `check_deliverability` left on every registration below fails the form and
    the suite passes for the wrong reason -- the same trap
    `test_signup_confirmation.py` documents.

    The cooldown is separately switched off here so that the tests about the
    *window* are about the window. It has tests of its own below.
    """
    app.config["SECURITY_EMAIL_VALIDATOR_ARGS"] = {"check_deliverability": False}
    app.config["MAIL_THROTTLE_COOLDOWN_SECONDS"] = 0
    return app


@pytest.fixture
def mailbox(monkeypatch):
    """Every message that got past the throttle, captured where delivery would be."""
    sent: list[dict] = []

    def capture(self, template, subject, recipient, sender, body, html, **kwargs):
        sent.append({"template": template, "recipient": recipient})

    monkeypatch.setattr(MailUtil, "send_mail", capture)
    return sent


def register(client, email, password=PASSWORD):
    """A registration that gets as far as the throttle.

    The `altcha` payload is not optional furniture: the proof of work runs
    before flask-security writes anything, so a post without one is refused by
    the form and never reaches the budget these tests are about. It would
    leave every assertion below passing against a site that had sent no mail
    for the wrong reason -- the trap this file's docstring names twice."""
    return client.post(
        "/register",
        data={
            "email": email,
            "password": password,
            "password_confirm": password,
            "altcha": solved(client),
        },
    )


# --- the key, and what shares one -------------------------------------------


@pytest.mark.parametrize(
    "variant",
    [
        "victim+1@gmail.com",
        "victim+anything@gmail.com",
        "v.i.c.t.i.m@gmail.com",
        "victim@googlemail.com",
        "VICTIM@GMAIL.COM",
        " victim@gmail.com ",
    ],
)
def test_the_variants_that_reach_one_inbox_share_one_key(variant):
    """Falsified by replacing the normaliser with `str.lower`: each variant
    then gets a budget of its own, which is the hole plus-addressing walked
    through in the first place."""
    assert normalise(variant) == "victim@gmail.com"


def test_a_dot_matters_where_the_provider_says_it_does():
    """Gmail's dot rule is Gmail's. Applying it everywhere would merge
    strangers into one budget, which is a worse failure than missing a
    variant: it would silently stop one person's mail because of another's."""
    assert normalise("v.i.p@example.com") == "v.i.p@example.com"
    assert normalise("v.i.p@gmail.com") == "vip@gmail.com"


def test_a_name_and_address_pair_is_accepted():
    """flask-security types `recipient` as `str | tuple[str, str]`. Falsified by
    dropping the tuple branch: `.lower()` on a tuple raises inside `send_mail`,
    which is the 500 on /reset that ReportingMailUtil exists to prevent."""
    assert normalise(("Victim", "VICTIM@example.com")) == "victim@example.com"


# --- the bound itself -------------------------------------------------------


def test_the_window_admits_its_limit_and_no_more(signup):
    """Falsified by raising MAIL_THROTTLE_WINDOW_MAX to 1000."""
    signup.config["MAIL_THROTTLE_WINDOW_MAX"] = 2
    assert reserve(VICTIM) is None
    assert reserve(VICTIM) is None
    assert reserve(VICTIM) == "window"


def test_the_constraint_is_the_authority_not_the_count(signup):
    """What makes the bound hold at any worker count.

    Simulates the race the design has to survive: our peek says yes, another
    worker takes the slot, and only then do we try to insert. The refusal must
    come from the unique constraint, not from a count we took earlier.

    Falsified by dropping the IntegrityError branch from `reserve`'s slot loop:
    the insert then raises out of `send_mail` instead of returning "window".
    """
    signup.config["MAIL_THROTTLE_WINDOW_MAX"] = 1
    assert permitted(VICTIM) is True

    # The other worker, winning the race after our peek.
    db.session.add(
        MailSendLog(
            recipient_key=normalise(VICTIM),
            bucket=current_bucket(),
            slot=0,
            sent_at=naive_utcnow(),
        )
    )
    db.session.commit()

    assert reserve(VICTIM) == "window"


def test_the_window_expiring_lets_the_next_message_through(signup):
    """Falsified by dropping `bucket` from the slot key: the first send then
    occupies the only slot there will ever be, and the recipient is silenced
    for good rather than for a quarter of an hour."""
    window = signup.config["MAIL_THROTTLE_WINDOW_SECONDS"]
    now = naive_utcnow()
    assert reserve(VICTIM, now=now) is None
    assert reserve(VICTIM, now=now) == "window"
    assert reserve(VICTIM, now=now + timedelta(seconds=window)) is None


def test_the_cooldown_spaces_sends_out_inside_a_window(app):
    """A cap alone is not enough: five an hour still permits five in one
    second, which is what an inbox experiences as a bombing.

    Falsified by dropping the `MAX(sent_at)` clause from `_cooling_down`.
    """
    app.config["MAIL_THROTTLE_WINDOW_MAX"] = 5
    app.config["MAIL_THROTTLE_COOLDOWN_SECONDS"] = 300
    now = naive_utcnow()
    assert reserve(VICTIM, now=now) is None
    assert reserve(VICTIM, now=now + timedelta(seconds=60)) == "cooldown"
    assert reserve(VICTIM, now=now + timedelta(seconds=301)) is None


def test_the_site_cap_bounds_the_total_across_distinct_recipients(signup):
    """The per-recipient cap bounds one victim; nothing in it bounds the total,
    and per-key limits times unbounded keys is unbounded. A thousand real
    addresses at one message each is how a sending reputation goes.

    Falsified by removing the keyless COUNT(*) from `_site_cap_reached`.
    """
    signup.config["MAIL_THROTTLE_SITE_PER_HOUR_MAX"] = 3
    for n in range(3):
        assert reserve(f"person{n}@example.com") is None
    assert reserve("person4@example.com") == "site"
    assert permitted("person5@example.com") is False


# --- the three amplifiers, driven through HTTP -------------------------------


def test_register_mails_a_victim_once_however_many_variants_are_tried(signup, mailbox):
    """The original complaint, driven. Six addresses, one inbox, one message.

    Falsified by raising MAIL_THROTTLE_WINDOW_MAX to 1000.
    """
    client = signup.test_client()
    for n in range(6):
        register(client, f"victim+{n}@gmail.com")
    assert [m["recipient"] for m in mailbox] == ["victim+0@gmail.com"]


def test_an_over_budget_registration_creates_no_user_row(signup, mailbox):
    """The half a `send_mail` throttle cannot fix: the row is created and
    committed before the mail is attempted, so a refusal has to happen in the
    form. Without it an attacker still squats addresses -- `user.email` is
    unique -- and still spends a password hash per request.

    Falsified by removing `ReportingMailUtil.validate`: the rows appear.
    """
    client = signup.test_client()
    register(client, "victim+0@gmail.com")
    register(client, "victim+1@gmail.com")
    assert user_datastore.find_user(email="victim+0@gmail.com") is not None
    assert user_datastore.find_user(email="victim+1@gmail.com") is None


def test_confirm_resends_are_throttled(signup, mailbox):
    """The test that earns its keep.

    `/confirm` re-sends to any unconfirmed address without limit, and it is
    the endpoint the squat rows keep alive, so this is the amplifier that most
    needed closing.

    What it does *not* prove is the commit `reserve` does -- on SQLite the
    savepoint release commits anyway, so this passes with that line deleted.
    `test_the_reservation_survives_a_rollback` is where that lives, and it
    needs PostgreSQL.

    Falsified by making `reserve` return None unconditionally.
    """
    client = signup.test_client()
    register(client, VICTIM)
    mailbox.clear()
    for _ in range(5):
        client.post("/confirm", data={"email": VICTIM})
    assert mailbox == []


POSTGRES = os.environ.get("HW_TEST_POSTGRES_URI")


@pytest.mark.skipif(
    not POSTGRES,
    reason=(
        "needs a PostgreSQL to be meaningful -- pysqlite does not nest "
        "SAVEPOINT, so releasing one commits and this cannot fail on SQLite. "
        "Run with HW_TEST_POSTGRES_URI=postgresql+psycopg2://localhost:5432/<scratch db>"
    ),
)
def test_the_reservation_survives_a_rollback(monkeypatch, tmp_path):
    """`reserve`'s own commit, on the engine that can tell.

    The one test here that the unit suite cannot run, and the reason is worth
    knowing rather than working around. `reserve` takes its slot inside
    `db.session.begin_nested()`, which it needs: on PostgreSQL a failed
    statement aborts the whole transaction unless it sits in a savepoint, and
    recovering from the IntegrityError is the entire mechanism. But pysqlite
    does not implement SAVEPOINT nesting, so on SQLite *releasing* the
    savepoint commits -- measured, and the reason the first version of this
    test passed with `reserve`'s commit deleted.

    On PostgreSQL the semantics are the real ones, and so is the stake:
    `/confirm` and `/reset` register no `_view_commit`, and flask-sqlalchemy's
    teardown is `session.remove()`, which rolls back. Without the explicit
    commit the throttle would record nothing on exactly the two endpoints that
    had no bound.

    Measured on PostgreSQL 2026-11-30 with a temp table: savepoint released
    and no commit, a rollback left 0 rows; with the commit, 1. HW-0038.
    """
    monkeypatch.setenv("SECRET_KEY", "test-secret-key")
    monkeypatch.setenv("SQLALCHEMY_DATABASE_URI", POSTGRES)
    monkeypatch.setenv("SECURITY_PASSWORD_SALT", "test-password-salt")
    monkeypatch.setenv("MAIL_PASSWORD", "test-mail-password")
    app = create_app(
        {"TESTING": True, "MAIL_BACKEND": "dummy"},
        config_path=CONFIG,
        data_root=tmp_path / "data",
        log_root=tmp_path / "logs",
    )
    with app.app_context():
        # Dropped first: unlike the in-memory SQLite the rest of the suite
        # uses, this database outlives the process, so a run that died leaves
        # its table and its rows behind -- and a leftover row makes `reserve`
        # answer "cooldown" instead of taking a slot. Met once, as a failure
        # that went away on the next run.
        db.drop_all()
        db.create_all()
        try:
            assert reserve(VICTIM) is None
            db.session.rollback()
            surviving = db.session.scalar(
                db.select(db.func.count()).select_from(MailSendLog)
            )
            assert surviving == 1, (
                "the reservation did not survive a rollback, so nothing would "
                "be recorded on /confirm or /reset"
            )
        finally:
            # Close the session before dropping. The count above left a read
            # transaction open, and on PostgreSQL `drop_all` takes its own
            # connection and blocks for ever on that transaction's locks --
            # measured, as a hung test run. conftest gets away with the same
            # order only because StaticPool hands SQLite one shared connection.
            db.session.remove()
            db.drop_all()


def test_reset_shares_the_budget_with_register_and_confirm(signup, mailbox):
    """One recipient, one budget, whatever endpoint spends it. Falsified by
    keying the throttle on `(template, recipient)`, which gives each message
    kind a budget of its own and multiplies what one inbox can be sent."""
    client = signup.test_client()
    register(client, VICTIM)
    user = user_datastore.find_user(email=VICTIM)
    user.confirmed_at = naive_utcnow()
    db.session.commit()
    mailbox.clear()

    client.post("/reset", data={"email": VICTIM, "altcha": solved(client)})
    assert mailbox == []


# --- failure modes ----------------------------------------------------------


def test_a_broken_throttle_is_not_a_500(signup, mailbox, monkeypatch, caplog):
    """HW-0014's rule, which this change must not undo: nothing here may turn a
    mail problem into a traceback in front of a visitor.

    Falsified by moving the throttle call outside `send_mail`'s try.
    """
    def explode(*args, **kwargs):
        raise RuntimeError("the database went away")

    # Only the reservation. Breaking the peek as well would have `validate`
    # refuse the form, and `send_mail` -- the guard actually under test --
    # would never be reached: this test passed with that guard removed until
    # the falsification run caught it.
    monkeypatch.setattr(mail_util, "reserve", explode)
    response = register(signup.test_client(), VICTIM)
    assert response.status_code in (200, 302), response.status_code
    assert mailbox == [], "a throttle that cannot answer must not send"
    assert "mail throttle failed" in caplog.text


def test_a_broken_throttle_refuses_rather_than_sends(signup, mailbox, monkeypatch):
    """Closed, not open, on podpack's own precedent that a guard which fails
    open is not a guard. Falsified by returning True from `_throttle_permits`'s
    except branch."""
    monkeypatch.setattr(
        mail_util, "permitted", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x"))
    )
    register(signup.test_client(), VICTIM)
    assert user_datastore.find_user(email=VICTIM) is None


def test_nothing_is_said_under_generic_responses(signup, mailbox):
    """`send_mail` is reached only for an address that has an account, so a
    throttle message would distinguish a registered address from an
    unregistered one -- the single thing that setting exists to prevent.

    Falsified by removing the guard from `_tell_the_visitor`.
    """
    signup.config["SECURITY_RETURN_GENERIC_RESPONSES"] = True
    client = signup.test_client()
    register(client, VICTIM)
    # Followed, and that is the whole reason this test works: registration
    # succeeds and redirects, so an unguarded flash lands on the *next* page.
    # Asserting on the 302 passed with the guard removed, which is how this
    # test was caught not testing anything.
    response = client.post(
        "/register",
        data={
            "email": "victim+2@example.com",
            "password": PASSWORD,
            "password_confirm": PASSWORD,
        },
        follow_redirects=True,
    )
    assert mail_util.THROTTLED not in response.get_data(as_text=True)


def test_generic_responses_cost_a_row_and_still_bound_the_mail(signup, mailbox):
    """The trade `validate` makes when it stands aside, pinned so that nobody
    reads the guard above as an oversight and removes it.

    With generic responses on, an over-budget registration *does* create its
    row -- a refusal at the form would be an outcome an attacker could tell
    apart from a success. What must still hold is that no second message goes.

    Falsified by removing the `send_mail` layer: the mail then follows the row.
    """
    signup.config["SECURITY_RETURN_GENERIC_RESPONSES"] = True
    client = signup.test_client()
    register(client, "victim+0@gmail.com")
    mailbox.clear()
    register(client, "victim+1@gmail.com")

    assert user_datastore.find_user(email="victim+1@gmail.com") is not None, (
        "the row is the documented cost of not leaking here"
    )
    assert mailbox == [], "the budget must still be enforced, just silently"


def test_the_visitor_is_told_when_telling_them_gives_nothing_away(signup, mailbox):
    """Silence would leave a legitimate registrant whose address shares a key
    with an attacker's waiting for ever, with nothing on screen.

    Falsified by returning early from `_tell_the_visitor` unconditionally.
    """
    client = signup.test_client()
    register(client, "victim+0@gmail.com")
    response = register(client, "victim+1@gmail.com", PASSWORD)
    assert mail_util.THROTTLED in response.get_data(as_text=True)


# --- what the operator sees -------------------------------------------------


def test_the_table_is_attributed_to_this_app(operator_app):
    """A table podpack cannot attribute is reported in `unclaimed.tables`.
    Falsified by moving the model out of the `holdenweb` package, which is
    what attribution keys on."""
    body = operator_app.test_client().get("/_status").get_json()
    assert "mail_send_log" in body["apps"]["main"]["defines_tables"]
    assert "mail_send_log" not in body["unclaimed"]["tables"]


def test_status_shows_a_flood_in_progress(operator_app):
    """The throttle silences the symptom; without this the site stays as blind
    as it was when a stranger had to report it.

    Read through `/_status` rather than by calling `report()`, because the
    wiring is half the claim: a report nothing publishes is not a report.
    Falsified by removing `MainApp.status`, which drops `reported` entirely.
    """
    operator_app.config["MAIL_THROTTLE_WINDOW_MAX"] = 1
    operator_app.config["MAIL_THROTTLE_COOLDOWN_SECONDS"] = 0
    reserve(VICTIM)

    shown = operator_app.test_client().get("/_status").get_json()
    throttle_status = shown["apps"]["main"]["reported"]["mail_throttle"]
    assert throttle_status["sent_last_hour"] == 1
    assert throttle_status["at_cap_this_window"] == 1
    assert throttle_status["last_sent_at"] is not None


def test_status_says_which_numbers_the_deployment_did_not_choose(operator_app):
    """podpack ADR-0021's trap, closed where it can be seen: from inside the
    application a value the site chose and one `DEFAULTS` supplied are
    indistinguishable, and they are not equally considered. The floor sits
    deliberately below any value a site would pick, so a deployment running on
    it is a finding rather than a tuning -- a `[limits]` key that never
    arrived, or an `app.toml` predating the setting.

    Read through `/_status` rather than by calling `report()`, because the
    wiring is half the claim: a report nothing publishes is not a report.

    Falsified by hard-coding `"defaulted": []`, which satisfies the first
    assertion and fails the second.
    """
    client = operator_app.test_client()

    def defaulted():
        shown = client.get("/_status").get_json()
        return shown["apps"]["main"]["reported"]["mail_throttle"]["defaulted"]

    # The shipped `config/app.toml` names all four, and both deployments
    # should read this way.
    assert defaulted() == []

    operator_app.config.pop("MAIL_THROTTLE_SITE_PER_HOUR_MAX")
    assert defaulted() == ["MAIL_THROTTLE_SITE_PER_HOUR_MAX"]


def test_the_visitor_is_told_when_a_race_loses_at_the_send(signup, mailbox, monkeypatch):
    """The other message path: `validate` let it through and `reserve` refused.

    Reachable in production when two requests race, and for any message that
    does not pass a form at all. Forced here, because a race is not a thing a
    test can schedule. Falsified by dropping `_tell_the_visitor` from
    `send_mail`'s throttled branch, which leaves flask-security's cheerful
    "instructions have been sent" as the only thing on the page.
    """
    client = signup.test_client()
    register(client, "victim+0@gmail.com")
    # The peek now always agrees, so only the reservation can refuse.
    monkeypatch.setattr(mail_util, "permitted", lambda *a, **k: True)
    mailbox.clear()

    # Followed, because the registration itself succeeds and redirects: the
    # flash is read on the page the visitor actually lands on.
    response = client.post(
        "/register",
        data={
            "email": "victim+1@gmail.com",
            "password": PASSWORD,
            "password_confirm": PASSWORD,
            "altcha": solved(client),
        },
        follow_redirects=True,
    )
    assert mailbox == []
    assert mail_util.THROTTLED in response.get_data(as_text=True)


def test_the_bucket_is_computed_in_utc():
    """A naive datetime's `.timestamp()` reads it as *local* time, so a bucket
    taken without saying so is wrong by the host's offset -- and right on a
    laptop at UTC, which is how it would have survived every test here.

    Falsified by dropping the `tzinfo` from `_bucket`, which fails wherever the
    machine is not at UTC.
    """
    midnight = naive_utcnow().replace(
        year=2026, month=7, day=1, hour=0, minute=0, second=0, microsecond=0
    )
    assert _bucket(midnight, 3600) == int(
        midnight.replace(tzinfo=__import__("datetime").timezone.utc).timestamp() // 3600
    )


# --- the prune command ------------------------------------------------------


def make_user(app, email, *, confirmed=False, age_days=10, role=None, logged_in=False):
    """A `user` row with the one attribute each prune clause looks at."""
    user = user_datastore.create_user(email=email, password="x", active=True)
    db.session.flush()
    user.create_datetime = naive_utcnow() - timedelta(days=age_days)
    if confirmed:
        user.confirmed_at = naive_utcnow()
    if logged_in:
        user.last_login_at = naive_utcnow()
        user.login_count = 1
    if role:
        user_datastore.add_role_to_user(user, user_datastore.find_or_create_role(role))
    db.session.commit()
    return user


def prune(app, *args):
    return app.test_cli_runner().invoke(args=["main", "prune-unconfirmed", *args])


def test_prune_lists_without_deleting(app):
    """Listing is the default because this runs against production.

    Falsified by making `--delete` the default: the row goes on the first run.
    """
    make_user(app, "squatted@example.com")
    result = prune(app)
    assert result.exit_code == 0, result.output
    assert "would delete squatted@example.com" in result.output
    assert "Nothing deleted" in result.output
    assert user_datastore.find_user(email="squatted@example.com") is not None


def test_prune_deletes_only_with_the_flag(app):
    """Falsified by ignoring `--delete`."""
    make_user(app, "squatted@example.com")
    result = prune(app, "--delete")
    assert result.exit_code == 0, result.output
    assert user_datastore.find_user(email="squatted@example.com") is None


@pytest.mark.parametrize(
    "kwargs, why",
    [
        ({"age_days": 0}, "inside the grace window the mailed link still works"),
        ({"role": "admin"}, "the half-finished admin bootstrap of operations.md 12"),
        ({"logged_in": True}, "something has used this account"),
    ],
)
def test_prune_keeps_and_says_why(app, kwargs, why):
    """Each clause the command reports on, one at a time.

    These rows *are* candidates by the SQL -- unconfirmed -- and are refused on
    something read off the row, so the operator is told which and why.

    Falsified by dropping that clause: the row is deleted and the reason for
    keeping it disappears from the output.
    """
    make_user(app, "keepme@example.com", **kwargs)
    result = prune(app, "--delete")
    assert result.exit_code == 0, result.output
    assert user_datastore.find_user(email="keepme@example.com") is not None, why
    assert "keeping keepme@example.com" in result.output


def test_prune_does_not_consider_a_confirmed_account_at_all(app):
    """A confirmed account is not a candidate it declines; it is not a
    candidate. `confirmed_at IS NULL` is in the query, so such a row is never
    fetched and never mentioned -- which is the right amount of noise, and
    worth pinning so the silence is not read as a miss.

    Falsified by dropping `confirmed_at.is_(None)` from the select: the account
    appears in the output, and with the other clauses gone too it is deleted.
    """
    make_user(app, "mine@example.com", confirmed=True)
    result = prune(app, "--delete")
    assert result.exit_code == 0, result.output
    assert user_datastore.find_user(email="mine@example.com") is not None
    assert "mine@example.com" not in result.output
    assert "0 unconfirmed account(s)" in result.output


def test_prune_grace_period_comes_from_the_confirmation_window(app):
    """The number is read off `SECURITY_CONFIRM_EMAIL_WITHIN` rather than
    invented, so the two cannot drift. flask-security normalises that setting
    to a timedelta at init whatever the site wrote, which is what makes this
    safe to use directly.

    Falsified by hard-coding two days: the row below then survives.
    """
    app.config["SECURITY_CONFIRM_EMAIL_WITHIN"] = timedelta(hours=1)
    make_user(app, "squatted@example.com", age_days=0)
    # Two hours old: inside the shipped two days, outside the hour set here.
    user = user_datastore.find_user(email="squatted@example.com")
    user.create_datetime = naive_utcnow() - timedelta(hours=2)
    db.session.commit()

    prune(app, "--delete")
    assert user_datastore.find_user(email="squatted@example.com") is None


@pytest.mark.skipif(
    not POSTGRES,
    reason=(
        "needs a PostgreSQL to be meaningful -- SQLite leaves foreign keys off "
        "unless PRAGMA foreign_keys says otherwise, which flask-sqlalchemy does "
        "not, so the RESTRICT this test is about cannot fire. Run with "
        "HW_TEST_POSTGRES_URI=postgresql+psycopg2://localhost:5432/<scratch db>"
    ),
)
def test_prune_abandons_the_whole_delete_when_lablog_holds_a_row(monkeypatch, tmp_path):
    """The `except IntegrityError` branch, on the only engine that reaches it.

    `podpack_lablog` puts `ON DELETE RESTRICT` on every `user.id` it
    references, which is the backstop for a candidate the prune's own clauses
    do not exclude: somebody who registered, never confirmed, holds no role,
    has never signed in, and yet owns part of the lab record. The command has
    to turn that into something an operator can read, and has to leave the
    database alone -- a half-done prune is the one outcome nobody can reason
    about afterwards.

    The second row is the point of the test. Proving the refused row survives
    proves nothing about the transaction; proving a perfectly deletable row
    beside it *also* survives is what distinguishes "rolled back" from "stopped
    when it got there".

    Gated rather than written into the suite proper because SQLite ignores
    foreign keys unless `PRAGMA foreign_keys` is set, and nothing sets it:
    measured, a SQLite `--delete` deleted a lablog project's owner, left
    `lablog_project.created_by_id` pointing at nothing, and reported success.
    The same blind spot as `test_the_reservation_survives_a_rollback` above --
    the engine the unit tests run on lacks the behaviour the code depends on.

    Falsified by deleting the `except IntegrityError` clause from
    `prune_unconfirmed`: the error escapes as a traceback, the command prints
    no explanation, and the "nothing was deleted" assertion below goes red.
    HW-0038.
    """
    from podpack_lablog.models import Project

    monkeypatch.setenv("SECRET_KEY", "test-secret-key")
    monkeypatch.setenv("SQLALCHEMY_DATABASE_URI", POSTGRES)
    monkeypatch.setenv("SECURITY_PASSWORD_SALT", "test-password-salt")
    monkeypatch.setenv("MAIL_PASSWORD", "test-mail-password")
    app = create_app(
        {"TESTING": True, "MAIL_BACKEND": "dummy"},
        config_path=CONFIG,
        data_root=tmp_path / "data",
        log_root=tmp_path / "logs",
    )
    with app.app_context():
        # Dropped first for the reason the savepoint test gives: this database
        # outlives the process, so a run that died leaves its rows behind.
        db.drop_all()
        db.create_all()
        try:
            held = make_user(app, "lab-owner@example.com", age_days=40)
            make_user(app, "squatted@example.com", age_days=40)
            db.session.add(
                Project(
                    slug="demo",
                    name="Demo",
                    description="",
                    home_directory="/srv/demo",
                    created_by_id=held.id,
                )
            )
            db.session.commit()

            result = prune(app, "--delete")

            assert result.exit_code != 0, result.output
            # The command's own sentence, which only the except branch writes.
            # Exit code alone does not discriminate: without the branch the
            # IntegrityError still ends the run non-zero, and PostgreSQL still
            # aborts the transaction, so nothing is deleted either way. What is
            # lost is the explanation.
            assert "nothing was deleted" in result.output
            assert "fk_lablog_project_created_by_id_user" in result.output, (
                "the IntegrityError reported was not the lablog RESTRICT"
            )

            db.session.rollback()
            assert user_datastore.find_user(email="lab-owner@example.com") is not None
            assert user_datastore.find_user(email="squatted@example.com") is not None, (
                "the deletable row went, so the prune stopped part-way through "
                "instead of rolling back"
            )
        finally:
            # Before `drop_all`, and for the reason the savepoint test records:
            # the reads above leave a transaction open, and on PostgreSQL
            # `drop_all` takes its own connection and blocks on its locks.
            db.session.remove()
            db.drop_all()
