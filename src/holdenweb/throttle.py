"""Per-recipient bounds on outbound mail, so the site cannot be aimed at an inbox.

HW-0038. A third party complained of being mail-bombed. `POST /register`,
`POST /confirm` and `POST /reset` each turned one unauthenticated request into
one message through the site's real SMTP account, and nothing bounded any of
them: `/register` was limited only by address uniqueness, which plus-tags walk
straight through, and the other two were not limited at all.

Keyed on the *recipient*, not the client address. The attacker's IP rotates and
the victim's inbox does not, which is also what OWASP's forgot-password cheat
sheet means by rate limiting "on a per-account basis".

Two entry points, because the damage has two halves:

* `permitted()` answers a form validator, so an over-budget request is refused
  before flask-security creates a `user` row and before it spends a password
  hash. Read-only, and the cheaper half -- a refused registration leaves no
  litter and squats nobody's address.
* `reserve()` answers `send_mail`, and is the authority. Every message
  flask-security sends passes through it, including whatever mailing feature a
  future release adds, which is why the backstop is here rather than in the
  three views.

`permitted()` deliberately does not consume a slot. Two layers spending one
budget would mean nothing was ever sent.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from flask_security.utils import naive_utcnow
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from podpack import db

from .models import MailSendLog

logger = logging.getLogger(__name__)

SITE_WINDOW_SECONDS = 3600
"""The window the site-wide cap is expressed over. An hour, so the number in
`config/app.toml` reads as "mail per hour" and needs no arithmetic to sanity
check against what the mail provider will tolerate."""

GMAIL_DOMAINS = frozenset({"gmail.com", "googlemail.com"})
"""Domains that ignore dots in the local part, and so deliver every dotted
variant to one inbox. Gmail is the one worth handling: it is the provider most
of these addresses are at, and the dot rule is documented rather than guessed."""

DEFAULTS: dict[str, int] = {
    "MAIL_THROTTLE_WINDOW_SECONDS": 900,
    "MAIL_THROTTLE_WINDOW_MAX": 1,
    "MAIL_THROTTLE_COOLDOWN_SECONDS": 300,
    "MAIL_THROTTLE_SITE_PER_HOUR_MAX": 10,
}
"""What the throttle does when the host config says nothing.

Defaults rather than required settings, so that a deployment whose `app.toml`
predates this cannot silently run unthrottled -- which is the failure mode the
whole change exists to remove. Required settings are not available even in
principle: `app.toml` is the site's own file and not substrate-managed, so
podpack has no way to deliver a new key to an existing deployment, and when
this moves into the framework (HW-0038, podpack backlog 44) a required setting
would turn every existing site's next upgrade into a boot failure.

`MAIL_THROTTLE_SITE_PER_HOUR_MAX` is deliberately **below** anything a site
would choose on purpose -- 10 against the 20 in this site's `[limits]`. Equal
values would be the one combination that costs something: podpack ADR-0021
recorded the trap already, that "an option left out is silently the driver's
default rather than a considered one -- from inside the application the two are
indistinguishable". A floor set under every considered value makes a lost
config key show up in behaviour, and `report()` names it outright."""


@dataclass(frozen=True)
class Limits:
    """The four numbers, read once per decision from app config."""

    window_seconds: int
    window_max: int
    cooldown_seconds: int
    site_per_hour_max: int

    @classmethod
    def from_config(cls, config: Any) -> Limits:
        def value(name: str) -> int:
            return int(config.get(name, DEFAULTS[name]))

        return cls(
            window_seconds=value("MAIL_THROTTLE_WINDOW_SECONDS"),
            window_max=value("MAIL_THROTTLE_WINDOW_MAX"),
            cooldown_seconds=value("MAIL_THROTTLE_COOLDOWN_SECONDS"),
            site_per_hour_max=value("MAIL_THROTTLE_SITE_PER_HOUR_MAX"),
        )


def normalise(recipient: str | tuple[str, str]) -> str:
    """The throttle key for an address: the variants that share an inbox collapse.

    Never used as an identity and never written back to a form field. The
    distinction matters: `flask_security.forms.EmailValidation` assigns whatever
    `MailUtil.validate` returns back to `field.data`, and that is what gets
    stored -- so a canonicalising validator would rewrite users' addresses and
    make two legitimately distinct mailboxes unregisterable.

    Only `+` is treated as a sub-address separator. Other providers use other
    characters, Fastmail's `-` among them, but hyphens are ordinary in real
    local parts and stripping them would merge strangers into one budget.

    Deliberately incomplete, and that is survivable precisely because it is only
    a key: a catch-all domain delivers every local part to one inbox, and an
    attacker with a domain of their own defeats the idea outright. This is a
    mitigation for the lazy case, which is the case that turned up.
    """
    if isinstance(recipient, tuple):
        # flask-security types `recipient` as `str | tuple[str, str]`. Every
        # 5.9.2 call site passes a plain str, but the contract allows the pair,
        # and a `.lower()` on a tuple here would be a 500 on /reset -- the
        # exact failure ReportingMailUtil exists to prevent.
        recipient = recipient[1]
    address = str(recipient).strip().lower()
    local, at, domain = address.rpartition("@")
    if not at:
        return address
    local = local.partition("+")[0]
    if domain in GMAIL_DOMAINS:
        local = local.replace(".", "")
        domain = "gmail.com"
    return f"{local}@{domain}"


def permitted(recipient: str | tuple[str, str], *, now: datetime | None = None) -> bool:
    """Whether a message to `recipient` would be sent, reserving nothing.

    For the form validator, which runs before any row exists. Racing `reserve`
    is harmless: `reserve` is the authority, and the worst this can do is let a
    request through that the send then drops.
    """
    limits = _limits()
    key = normalise(recipient)
    at = now or naive_utcnow()
    if limits.window_max <= 0:
        return False
    if _cooling_down(key, at, limits) or _site_cap_reached(at, limits):
        return False
    return _taken(key, at, limits) < limits.window_max


def reserve(recipient: str | tuple[str, str], *, now: datetime | None = None) -> str | None:
    """Take a slot in this recipient's budget. `None` means send it.

    Anything else is the reason it was refused, for the log and for `/_status`.

    The slot loop *is* the cap. Each attempt is an INSERT against
    `uq_mail_send_log_slot`: it either takes that place in the window or raises
    IntegrityError because another request already has it. Fifteen workers
    cannot between them take a sixteenth slot that does not exist, which is the
    property a counted-then-inserted budget does not have at any worker count
    it was not measured at.
    """
    limits = _limits()
    key = normalise(recipient)
    at = now or naive_utcnow()
    if limits.window_max <= 0:
        return "disabled"
    if _cooling_down(key, at, limits):
        return "cooldown"
    if _site_cap_reached(at, limits):
        return "site"

    # Settle whatever the request already had pending, so that an
    # IntegrityError inside the savepoint below is unambiguously this table's
    # and not, say, a duplicate address. On /register the pending work is the
    # new user row, which flask-security was about to commit anyway.
    db.session.flush()

    bucket = _bucket(at, limits.window_seconds)
    for slot in range(limits.window_max):
        try:
            with db.session.begin_nested():
                db.session.add(
                    MailSendLog(
                        recipient_key=key, bucket=bucket, slot=slot, sent_at=at
                    )
                )
        except IntegrityError:
            # That slot is taken. The context manager has already rolled the
            # savepoint back, so the session is usable; try the next one.
            continue
        # Committed here rather than left to the request, and this is the line
        # the design turned on. `register()` registers `after_this_request`
        # `_view_commit`, but `send_confirmation` and `forgot_password` do not,
        # and flask-sqlalchemy's teardown is `session.remove()`, which rolls
        # back -- so a throttle that left the commit to the request would
        # record nothing on exactly the two endpoints that had no bound, pass
        # its /register test, and do nothing in production.
        #
        # `db.engine.begin()` would be tidier and is unusable here:
        # flask-sqlalchemy forces StaticPool for `sqlite:///:memory:`, so in
        # the unit suite a second connection is the *same* connection and its
        # COMMIT would end the session's transaction underneath the test.
        db.session.commit()
        _prune(at, limits)
        return None
    return "window"


def report() -> dict[str, Any]:
    """What `/_status` says about outbound mail.

    Read off the table rather than from counters, so the numbers are the
    deployment's and not this worker's. A flood shows up as `at_cap` above zero
    and `sent_last_hour` at the ceiling -- which is the difference between
    finding out from your own site and finding out from a stranger, and a
    stranger is how this one was found out.
    """
    from flask import current_app

    limits = _limits()
    config = current_app.config
    now = naive_utcnow()
    since = now - timedelta(seconds=SITE_WINDOW_SECONDS)
    sent = db.session.scalar(
        select(func.count())
        .select_from(MailSendLog)
        .where(MailSendLog.sent_at >= since)
    )
    recipients = db.session.scalar(
        select(func.count(func.distinct(MailSendLog.recipient_key))).where(
            MailSendLog.sent_at >= since
        )
    )
    at_cap = db.session.scalar(
        select(func.count()).select_from(
            select(MailSendLog.recipient_key)
            .where(MailSendLog.bucket == _bucket(now, limits.window_seconds))
            .group_by(MailSendLog.recipient_key)
            .having(func.count() >= limits.window_max)
            .subquery()
        )
    )
    last = db.session.scalar(select(func.max(MailSendLog.sent_at)))
    return {
        "per_recipient": f"{limits.window_max} per {limits.window_seconds}s",
        "cooldown_seconds": limits.cooldown_seconds,
        "site_per_hour_max": limits.site_per_hour_max,
        "sent_last_hour": sent or 0,
        "recipients_last_hour": recipients or 0,
        "at_cap_this_window": at_cap or 0,
        "last_sent_at": last.isoformat() if last else None,
        # Which of the four this deployment did not choose. podpack ADR-0021
        # recorded the trap this closes: from inside the application a value
        # the site chose and one the code supplied are indistinguishable, and
        # they are not equally considered. A name here means a `[limits]` key
        # that never arrived, or an `app.toml` predating the setting; an empty
        # list is the healthy answer, and is what both deployments should show.
        "defaulted": sorted(name for name in DEFAULTS if name not in config),
        # Per worker, and said so: a drop is counted where it happened, and
        # there is more than one process. The table-derived numbers above are
        # the ones to reason from.
        "dropped_this_worker": _dropped_total,
    }


def current_bucket() -> int:
    """Which window we are in now, for callers that need to name it.

    Public because `mail_util` needs it to suppress repeat log lines, and
    reaching into `_bucket` from outside would make the tz reasoning there
    somebody else's problem.
    """
    return _bucket(naive_utcnow(), _limits().window_seconds)


def note_drop(key: str, reason: str, bucket: int) -> None:
    """Log the first drop for a key in a window, and count the rest.

    Not a line per dropped message. Backlog item 9 is that nothing rotates the
    app logs, so a sustained flood throttled to a few mails an hour would still
    write a line per POST and convert a mail-bomb into a disk-fill on the one
    host where that is unrecoverable.

    The recipient only -- never `send_mail`'s `**kwargs`, which is the whole
    template context and carries live confirmation and reset tokens.
    """
    global _dropped_bucket, _dropped_total
    if bucket != _dropped_bucket:
        _dropped_bucket = bucket
        _dropped_seen.clear()
    _dropped_total += 1
    if key in _dropped_seen:
        _dropped_seen[key] += 1
        return
    _dropped_seen[key] = 1
    logger.warning(
        "mail to %s dropped (%s); further drops for it this window are counted, "
        "not logged",
        key,
        reason,
    )


_dropped_seen: dict[str, int] = {}
_dropped_bucket: int | None = None
_dropped_total = 0


def _limits() -> Limits:
    from flask import current_app

    return Limits.from_config(current_app.config)


def _bucket(now: datetime, window_seconds: int) -> int:
    """Which fixed window `now` falls in.

    The `tzinfo` is stated rather than assumed: `now` is naive UTC, and a naive
    datetime's `.timestamp()` reads it as *local* time. On a host at UTC the two
    agree, which is exactly how this would have passed every test here and been
    wrong by an hour in British summer time.
    """
    epoch = now.replace(tzinfo=timezone.utc).timestamp()
    return int(epoch // window_seconds)


def _taken(key: str, now: datetime, limits: Limits) -> int:
    count = db.session.scalar(
        select(func.count())
        .select_from(MailSendLog)
        .where(
            MailSendLog.recipient_key == key,
            MailSendLog.bucket == _bucket(now, limits.window_seconds),
        )
    )
    return count or 0


def _cooling_down(key: str, now: datetime, limits: Limits) -> bool:
    """Whether this recipient was mailed too recently.

    Advisory, and may be raced: the unique constraint is the hard bound. What
    this adds is spacing -- without it a cap of five an hour still permits five
    messages in one second, which is what an inbox experiences as a bombing.
    """
    if limits.cooldown_seconds <= 0:
        return False
    last = db.session.scalar(
        select(func.max(MailSendLog.sent_at)).where(
            MailSendLog.recipient_key == key
        )
    )
    return last is not None and (now - last) < timedelta(
        seconds=limits.cooldown_seconds
    )


def _site_cap_reached(now: datetime, limits: Limits) -> bool:
    """Whether the site has sent all it may this hour, to anyone.

    The per-recipient cap bounds what one victim receives; nothing in it bounds
    the total, and per-key limits times unbounded keys is unbounded. A thousand
    distinct real addresses at one message each is how a sending reputation goes
    -- and the mailbox is somebody else's infrastructure.
    """
    if limits.site_per_hour_max <= 0:
        return False
    since = now - timedelta(seconds=SITE_WINDOW_SECONDS)
    total = db.session.scalar(
        select(func.count())
        .select_from(MailSendLog)
        .where(MailSendLog.sent_at >= since)
    )
    return (total or 0) >= limits.site_per_hour_max


def _prune(now: datetime, limits: Limits) -> None:
    """Drop rows no live window can still consult.

    Keeps the table bounded by (recipients x window) rather than growing for
    ever. It also keeps the retention honest: these are addresses belonging to
    people who never asked to be here, and most of them never will.
    """
    horizon = now - timedelta(
        seconds=max(limits.window_seconds, SITE_WINDOW_SECONDS) * 2
    )
    db.session.execute(delete(MailSendLog).where(MailSendLog.sent_at < horizon))
    db.session.commit()
