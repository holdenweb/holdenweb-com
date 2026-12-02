# HW-0039: A code default is a floor, not a copy of the config

**Status:** Accepted — extends
[HW-0038](0038-outbound-mail-is-bounded-per-recipient.md), which created
`throttle.DEFAULTS`

**Date:** 2026-12-02

## Context

HW-0038 gave the mail throttle four settings in `[limits]` and a `DEFAULTS`
dict in `throttle.py` behind them. Its reason for defaults rather than required
settings was narrow and good: a deployment whose `app.toml` predated the
feature must not silently run unthrottled.

What it did not settle is what the two values should be *relative to each
other*, and on 2026-12-02 that became a live question. Under abuse,
`mail_site_per_hour_max` was cut from 200 to 20 in `config/app.toml` on both
deployments, and `DEFAULTS` was cut with it. For a few hours both read the same
number, and the obvious tidying suggested itself: derive one from the other so
they cannot drift.

Two things make that the wrong instinct.

**They answer different questions.** `[limits]` is what *this site* allows —
reviewable, in version control, and different per deployment, which is the
whole of ADR-0018 and HW-0038's own reason for putting it there rather than in
`app_config()`. `DEFAULTS` is what the *code* does for a site that has said
nothing, and HW-0038 has already decided that this code is a draft of
podpack's: the throttle belongs in the framework, it is filed as podpack
backlog 44, and the local copy is to be deleted when podpack ships it. At that
point the two values live in different repositories and a derivation is not
untidy but impossible.

**Equal values are the one combination that costs something.** podpack
ADR-0021 recorded this trap in its own Consequences, about engine options:
"an option left out is silently the driver's default rather than a considered
one — from inside the application the two are indistinguishable." With both
numbers at 20, a deployment that lost its `[limits]` key would have gone on
sending 20 an hour and read exactly like a deployment that had chosen to.

A third option — require the setting and refuse to boot without it, which is
podpack's pattern for secrets and for the config file itself — is not available
even in principle. `config/app.toml` is the site's own file and is not
substrate-managed: the substrate ships `pg_hba.conf`, `pg_ident.conf` and
`postgresql.conf`, and neither manifest lists `app.toml`. podpack has no way to
deliver a new key to an existing deployment, so a required setting would turn
every site's next upgrade into a boot failure.

## Decision

The two are independent, and deliberately unequal. `DEFAULTS` is a **floor**,
set below any value a site would choose on purpose —
`MAIL_THROTTLE_SITE_PER_HOUR_MAX` is 10 against this site's 20 — so that a
deployment running on it is throttled visibly rather than plausibly. Neither
value is derived from the other, now or when the throttle moves into podpack.
And `report()` publishes a `defaulted` list naming the settings this deployment
did not choose, so that the difference ADR-0021 called indistinguishable is
visible in `/_status`, where HW-0038 already sends everything else about this
mechanism.

## Consequences

**Two numbers that must not be synchronised**, which is the opposite of how
duplicated constants normally want handling, and someone will reach for the
sync. The `DEFAULTS` docstring says why not, and this record is what it points
at.

**A lost config key is now a finding rather than a silence.** It shows up twice
— in behaviour, because the floor is tighter than anything a site would pick,
and by name in `/_status`. `defaulted` reading `[]` is the healthy answer and is
what both deployments show.

**The floor's value is a judgement, not a measurement.** 10 an hour is chosen to
be clearly under a considered value while still letting a small site function;
nothing measured it, and no test asserts the number, only the mechanism. If a
site ever legitimately wants fewer than 10, the floor stops being a floor and
this record needs revisiting.

**It is the shape that survives the move to podpack.** Backlog 44 can lift
`throttle.py` with its `DEFAULTS` into the framework and leave `[limits]` where
it is, with no value to re-derive and no import to break — which is also why
`DEFAULTS` is permanent rather than scaffolding.

**`/_status` grows a field.** It is operator-only (HW-0016), so this publishes
nothing to anyone else.

## Alternatives considered

**Drop the key from `app.toml` and let `DEFAULTS` rule.** It loses the comment
block in `[limits]` that explains the four numbers, loses the ability for
staging and production to differ, and turns the one dial an operator reaches
for mid-attack into a code change and an image rebuild rather than a
mounted-config edit and a restart (podpack gotcha 15). The December incident was
settled by editing that file on both hosts; this alternative would have made
that impossible.

**Read `app.toml` in `throttle.py` so the default is the configured value.**
`throttle.py` is package code and `app.toml` is the host's mounted file, which
does not exist at import time and whose location the package deliberately does
not know. It would also break the property podpack protects in ADR-0010 — a
module that reads host config on import cannot be imported without a
deployment, and migrations are supposed to need no Flask app.

**Keep them equal and rely on review to keep them in step.** ADR-0021's
recorded trap, reproduced on purpose.

**Require the setting and refuse to boot.** Not available: `app.toml` is not
substrate-managed, so there is no mechanism to deliver the key to a deployment
that lacks it. See Context.

**Report the full provenance of all four settings rather than a list of
fallbacks.** More informative and less pointed. `unclaimed.tables` is the house
precedent: list the findings, not the healthy cases.

---

## Addendum, 2026-12-02

Consequences above says that `defaulted` reading `[]` "is what both deployments
show". The field did not exist outside the working tree when that was written,
so it was a claim about live hosts that nothing had run -- the failure HW-0025
exists to catch, in a record accepted the same afternoon.

It is true in the future tense, and derivable rather than observed:
`config/app.toml` names all four settings on both deployments, so `[]` is what
each will report once the code reaches it -- on a release and a rebuild, not a
restart (podpack gotcha 15).

An addendum rather than a correction in place, because the record was accepted
and committed before this was noticed, and the template is explicit that an
accepted record is not rewritten. A dated note leaves the over-claim and its
correction both legible, which is more use than a file that has quietly always
been right.
