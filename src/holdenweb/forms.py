"""The site's two public forms, with the proof of work on them.

`/register` and `/reset` are the only pages on this site a stranger can make
it send mail from, and HW-0015 wants sign-up public, so neither can simply be
closed. What has bounded them since HW-0038 is the mail throttle, which is a
real defence and a blunt one: it works by refusing to send, so an attacker
spending the hour's budget also spends an honest visitor's, and the honest
visitor sees a page that says their mail is on its way.

Proof of work moves the refusal earlier. A request that has not solved a
challenge is rejected by the form, before flask-security writes a user row or
asks the throttle for a slot, so the budget is spent on people. The work is
done in the visitor's browser and verified in this process: no API call, no
third party, nothing to be down (podpack-altcha, and `~/sites/altcha-plan.md`
§1 for what else was on the table).

Two classes and nothing else, because podpack ADR-0043 lets a site name the
classes login builds these forms from, and podpack-altcha's field renders
itself through `hidden_tag()` -- which both of flask-security's templates
already call. So neither template is forked, which is what HW-0013 asks for,
and an upgrade of flask-security has no site-local copy of its markup to
diverge from.

The one cost of going through `hidden_tag()` is placement: it is called at the
top of both forms, so the widget appears above the email field rather than
beside the submit button where these things usually sit. With the widget's
default `auto="onsubmit"` there is nothing there to interact with until the
form is submitted, which is why that is worth less than a forked template.
"""

from flask_security import ForgotPasswordForm, RegisterFormV2
from podpack_altcha import AltchaField

# `RegisterFormV2`, not `RegisterForm`: flask-security 5.6 deprecated the older
# class and the `confirm_register_form` option with it, and warns if either is
# subclassed. SECURITY_CONFIRMABLE is on here, which used to mean the register
# view built `ConfirmRegisterForm` instead -- it no longer does. 5.9.2 picks
# `confirm_register_form` only when that class is set, and under the default
# SECURITY_USE_REGISTER_V2 it is left as None, so `register_form` is the one
# key that reaches this page. Turning SECURITY_USE_REGISTER_V2 off would hand
# the view `ConfirmRegisterForm` and leave this subclass unused, with the form
# rendering and accepting as it did before: there would be no field, no error,
# and nothing to say the check had gone.


class GuardedRegisterForm(RegisterFormV2):
    """Registration, behind a proof of work."""

    altcha = AltchaField()


class GuardedForgotPasswordForm(ForgotPasswordForm):
    """"Send me a reset link", behind a proof of work."""

    altcha = AltchaField()


# The attribute name is load-bearing in both classes. The widget posts under
# `guard.field_name`, which is podpack_altcha.FIELD_NAME, and a field named
# anything else receives nothing and refuses every submission -- including
# every honest one. It is spelled out rather than built from the constant
# because a class attribute needs a literal; what catches a rename is the
# suite, where a solved payload posted to each form has to be accepted.
