# HW-0015: Sign-up is public, gated by email confirmation, and confers no privilege

**Status:** Accepted

**Date:** 2026-09-22

## Context

On 2026-09-01 the site was found wide open. `SECURITY_REGISTERABLE` was `True`
with `SECURITY_CONFIRMABLE` unset — flask-security defaults it `False` — so
anyone could self-register and land an active session. `/config` sat behind only
`@auth_required('session')`. Together, those two let any anonymous visitor
register an account and read every secret the application holds.

Registration was closed outright the same day, in the same commit that fixed
`/config`. Three days later it was reopened: the site does want an account
feature, and closing registration had only ever addressed one half of a finding
whose other half did not depend on it.

podpack installs flask-security, the models, the datastore and the admin
predicate (ADR-0033). It says nothing about whether a site takes registrations,
on what terms, or what a registered account may reach.

## Decision

The site takes public registrations. `SECURITY_REGISTERABLE` and
`SECURITY_RECOVERABLE` are on, paired with `SECURITY_CONFIRMABLE`, so a
registrant gets no session until they follow a link mailed to the address they
gave. A test asserts both — that `/register` answers 200 and that confirmation
is on — so reopening registration cannot silently drop the gate.

**Privilege attaches only to membership of the `admin` role.** A confirmed
non-admin reaches nothing an anonymous visitor does not, beyond its own identity
in the navigation and eligibility for a password reset. No route anywhere in the
site is guarded by session alone.

## Consequences

**Mail becomes load-bearing for identity.** An SMTP outage stops sign-up and
password reset, not just notifications — which is why HW-0014 exists, and why
the mail check is part of the operator's toolkit rather than a nicety.

**Turning confirmation on made an unconfirmed account unable to sign in**, and
nothing in `flask users create` sets `confirmed_at`: neither flask-security's
datastore nor its CLI ever does, and podpack's `User` is a bare `FsUserMixin`
with no default. That is a hazard the code makes possible, not an incident that
happened — the one time it was checked against the real deployment, every
existing account already carried a `confirmed_at` and there was nothing to
grandfather. `operations.md` §12 carries the check and the fix-up snippet for
the next host, where it may not be true.

**Enabling confirmation changed password reset**, because `send_mail` is now
reached only for a confirmed account — which the reset-failure test fixtures had
to absorb.

**"Reaches nothing extra" is reasoning, not a test.** It rests on there being no
session-only guard anywhere in the site, which is checkable by reading and is
not checked by anything that runs: no fixture stands up a confirmed non-admin.
Worth a test the day a second privilege level appears.

## Alternatives considered

**Closed registration**, which the site actually operated from 2026-09-01 to
2026-09-04. Rejected on reflection: it removed a feature the site wants in order
to fix a hole whose dangerous half — an unguarded `/config` — was closed
independently and would have needed closing anyway.

**Open registration with confirmation off.** That is the instant-account hole
itself.

**`SECURITY_LOGIN_WITHOUT_CONFIRMATION`**, to spare the deploy any risk of
locking existing accounts out. Not taken: it makes the gate ornamental, which is
worse than not having one, because it looks like a gate.

---

## Amendment, 2026-11-25: the gate is driven, not read off the config

Everything above stands. What the Decision claims about the test does not,
any longer, describe what stands behind the gate — and the record is amended
rather than superseded because the decision has not changed, only the evidence
for it.

`assert app.config["SECURITY_CONFIRMABLE"] is True` was true when it was
written and was never enough: it pins the setting, not the behaviour.
`SECURITY_LOGIN_WITHOUT_CONFIRMATION` is a `setdefault` away in the factory and
a line away in a deployment's `.env`, and either leaves that assertion green
while `/register` hands out sessions again. The Alternatives section rejects
that setting as a decision; it did not consider it arriving as a config key
nothing checks, which is the same ornamental gate by a quieter route.

`tests/test_signup_confirmation.py` now drives the flow instead. Registering
leaves `confirmed_at` unset and yields no session; `/login` refuses the account
and leaves none either; exactly one message goes out, to the address on the
form; following its link confirms, after which the password works — so a
refusal is the gate and not a broken login — and a token a stranger composes
confirms nothing. The token is read out of the captured message, so the route
tested is the one a registrant actually walks.

**Falsified rather than asserted.** With `LOGIN_WITHOUT_CONFIRMATION` forced
`True` in the test app, the config assertion above still passed while two of
the new tests failed; with `CONFIRMABLE` forced `False`, four failed.

**And a hazard this turned up.** The first version of those tests passed while
`/register` was rejecting every registration for want of `password_confirm` —
flask-security's `SECURITY_PASSWORD_CONFIRM_REQUIRED` defaults on. No account,
no session, no mail: from outside, indistinguishable from a working gate. The
helper now asserts the account exists, which is the only reason the suite
cannot pass on a form that has stopped accepting registrations at all.

**What is still unchecked by anything that runs.** The suite exercises the
shipped `config/app.toml`, not a host's environment, so a deployment can still
turn the gate off beneath it. `/config` on an operator session reports what the
running site actually holds, and `operations.md` §12 is where the check belongs
the day it is worth automating.
