"""The site's own tables. One, so far.

podpack imports `<app>.models` at install time, and defining a `db.Model`
subclass registers it on `db.metadata` as an import side effect -- which is the
whole of model registration. Nothing else imports this module.
"""

from podpack import db


class MailSendLog(db.Model):  # type: ignore[name-defined]
    """One row per message this site has sent, and the cap that bounds them.

    HW-0038. The table exists for its unique constraint at least as much as for
    its rows: `(recipient_key, bucket, slot)` makes "at most so many messages
    to one recipient per window" a property of the schema, so the bound holds
    whatever the worker count. A budget that was counted and then inserted
    would hold only at the concurrency it was measured at -- the check and the
    insert are two statements, and `GUNICORN_WORKERS` is a line in `.env`.

    Unprefixed by the app's name on purpose. This moves into podpack when a
    second site takes registrations (HW-0038, and the HW-0032 pattern), and a
    name podpack can keep makes that an attribution change rather than a
    rename. `main`'s `needs_tables` names it, which is what the registry asks
    for in place of the prefix.
    """

    __tablename__ = "mail_send_log"

    __table_args__ = (
        # The cap itself. A slot is one place in one recipient's budget for one
        # window; taking it is an INSERT that either succeeds or raises
        # IntegrityError, and there is no third answer for two workers to
        # disagree about.
        db.UniqueConstraint(
            "recipient_key", "bucket", "slot", name="uq_mail_send_log_slot"
        ),
        # Key first: every read filters it for equality and `sent_at` by range.
        db.Index(
            "ix_mail_send_log_recipient_key_sent_at", "recipient_key", "sent_at"
        ),
    )

    id = db.Column(db.Integer, primary_key=True)

    recipient_key = db.Column(db.String(255), nullable=False)
    """The *normalised* address -- never the one the visitor typed.

    Normalisation collapses the variants that reach one inbox, so `victim+1@`
    and `victim+2@` share a budget instead of buying one each. It is a throttle
    key and nothing else: never stored on a user, never compared for identity,
    never written back to a form field. See `throttle.normalise`."""

    bucket = db.Column(db.BigInteger, nullable=False)
    """Which window: `floor(epoch_seconds / window_seconds)`.

    Fixed windows rather than sliding ones, because a sliding window cannot be
    expressed as a unique constraint and the constraint is the point. The cost
    is that a window boundary admits two windows' worth across it; the cooldown
    is what covers that."""

    slot = db.Column(db.Integer, nullable=False)
    """Which place in that window's budget: `0 .. window_max - 1`."""

    sent_at = db.Column(db.DateTime, nullable=False)
    """Naive UTC, matching flask-security's own datetime columns.

    Written from `naive_utcnow()` rather than `datetime.now()`: the `user`
    table's `create_datetime` is a naive TIMESTAMP that is UTC only because
    `config/postgresql.conf` sets `timezone = 'UTC'`, and a throttle comparing
    local time against it would be wrong by the offset -- silently, and only
    off the laptop."""
