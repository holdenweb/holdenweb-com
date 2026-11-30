"""Mail delivery that reports a failure instead of becoming one, and bounds itself.

flask-security calls `send_mail` from inside its own views and catches nothing
the mail backend raises. `forgot_password` is the one that matters: an expired
SMTP credential turned "reset my password" into a 500 with a traceback, which
told the visitor nothing they could act on and the operator nothing the log
would not have said better.

Named for flask-security's own `mail_util` module, and wired the way its
documentation says to -- `mail_util_cls` at init -- rather than by wrapping the
view or catching SMTPException in an error handler. The extension point exists;
a site that needs it should use it.

Since HW-0038 it carries the mail throttle as well, and for the same reason:
this class is the one place every message flask-security sends passes through,
so a bound written here covers `/register`, `/confirm`, `/reset` and whatever
mailing feature a future release adds -- podpack keeps `MAILING_FEATURES` by
hand precisely because that list grows. The two hooks do different jobs:

* `validate` is reached by the register, confirm and reset forms and by nothing
  else -- `EmailValidation` calls it only when its `verify` flag is set, and
  `LoginForm` does not set it. So a refusal there costs the attacker a form
  error and costs this site nothing: no `user` row, no password hash, no mail.
* `send_mail` is the authority, and is what actually spends the budget.
"""

from flask import current_app, flash, has_request_context
from flask_security import MailUtil
from flask_security.mail_util import EmailValidateException

from .throttle import current_bucket, normalise, note_drop, permitted, reserve

THROTTLED = (
    "That address has already been sent mail very recently. Please check your "
    "inbox, including anything your provider has filed as spam, and try again "
    "in a few minutes."
)


class ReportingMailUtil(MailUtil):
    """Log a delivery failure, tell the visitor, and let the request finish."""

    def validate(self, email: str) -> str:
        """Refuse an over-budget address before anything has been spent on it.

        Returns `super()`'s normalised address unchanged. The throttle's own
        normalisation is a key and must never reach here:
        `flask_security.forms.EmailValidation` assigns whatever this returns
        back to `field.data`, and that is what gets stored -- so canonicalising
        here would rewrite users' addresses and make two legitimately distinct
        mailboxes unregisterable.
        """
        address = super().validate(email)
        if current_app.config.get("SECURITY_RETURN_GENERIC_RESPONSES"):
            # Stand aside, and leave the bound to `send_mail`, which drops
            # silently. A refusal here is a *form error*, and a form error is
            # an outcome an attacker can tell apart from a success -- which is
            # the single thing that setting exists to prevent. It would leak a
            # narrower fact than account existence (that this address was
            # mailed recently, by anyone), but "narrower" is not "nothing", and
            # the setting's whole promise is that every registration looks
            # identical.
            #
            # The cost is the half `validate` was added for: under generic
            # responses an over-budget registration still creates its row and
            # still spends a password hash. That is the trade the setting
            # already makes everywhere else -- it mails an existing address a
            # "you are already registered" message for the same reason -- and
            # this site has it off, so the live path keeps both layers. The
            # guard is here so that turning it on does not quietly reopen the
            # enumeration hole, which is exactly what `_tell_the_visitor`
            # below is guarding against one layer down.
            return address
        if not _throttle_permits(address):
            raise EmailValidateException(THROTTLED)
        return address

    def send_mail(  # type: ignore[no-untyped-def]
        self, template, subject, recipient, sender, body, html, **kwargs
    ):
        try:
            reason = reserve(recipient)
        except Exception as exc:  # noqa: BLE001
            # Fail closed. podpack's own `is_operator` sets the precedent --
            # "a guard that fails open is not a guard" -- and by the time
            # `/confirm` or `/reset` reaches here the database has already
            # answered several queries, so an error is a reason for suspicion
            # rather than a reason to send. Caught, because letting it out of
            # `forgot_password` is the 500 this class exists to prevent.
            current_app.logger.error(
                "mail throttle failed, so the %r message was not sent: %s: %s",
                template,
                type(exc).__name__,
                exc,
            )
            return
        if reason is not None:
            note_drop(normalise(recipient), reason, current_bucket())
            _tell_the_visitor(THROTTLED)
            return
        try:
            super().send_mail(template, subject, recipient, sender, body, html, **kwargs)
        except Exception as exc:  # noqa: BLE001
            # Every mail backend raises its own family -- smtplib, ssl and
            # socket at least -- and the useful distinction here is not which
            # one but that the message did not go. The type is in the log.
            current_app.logger.error(
                "could not send the %r email to %s: %s: %s",
                template,
                recipient,
                type(exc).__name__,
                exc,
            )
            _tell_the_visitor(
                "That email could not be sent just now -- a problem at our end, "
                "not with your account. Please try again shortly."
            )


def _throttle_permits(address: str) -> bool:
    """Whether the throttle would let a message to `address` through.

    Closed on error, like `send_mail` above, and for the same reason. The cost
    is that a database the site cannot read refuses registrations and password
    resets rather than queueing them -- which is the right way round, and is
    not a new exposure: `/register` cannot work without the database anyway.

    The one ordering this depends on is that the table exists by the time the
    site serves. It does: the substrate gates `web` on `migrate` completing
    (`compose.yaml`), so a deployment cannot reach a request with the migration
    unapplied.
    """
    try:
        return permitted(address)
    except Exception as exc:  # noqa: BLE001
        current_app.logger.error(
            "mail throttle failed, so %s was refused: %s: %s",
            address,
            type(exc).__name__,
            exc,
        )
        return False


def _tell_the_visitor(message: str) -> None:
    """Say what happened, when saying so gives nothing away.

    flask-security flashes its own cheerful "instructions have been sent"
    immediately after this returns, and leaving that as the only message means
    somebody waits for an email that was never going to arrive. That is as true
    of a throttled message as of a failed one: silence would leave a legitimate
    registrant whose address collides with an attacker's key waiting for ever,
    with nothing on screen and nothing for support to go on.

    Held back when the site has asked for generic responses. `send_mail` is
    only reached for an address that *does* have an account, so under
    `SECURITY_RETURN_GENERIC_RESPONSES` the mere presence of this message would
    distinguish a registered address from an unregistered one -- which is the
    single thing that setting exists to prevent. This site has it off, so the
    form already answers that question outright and there is nothing left to
    protect; the guard is here so that turning it on does not quietly reopen
    the hole.
    """
    if not has_request_context():
        return
    if current_app.config.get("SECURITY_RETURN_GENERIC_RESPONSES"):
        return
    flash(message, "error")
