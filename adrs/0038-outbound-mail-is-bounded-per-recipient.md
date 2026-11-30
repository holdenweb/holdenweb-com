# HW-0038: Outbound mail is bounded per recipient, at the one place every message passes

**Status:** Accepted

**Date:** 2026-11-30

## Context

A third party complained of being mail-bombed by this site.

HW-0015 opened registration and paired it with confirmation, on the reasoning
that a registrant gets no session until they follow a mailed link. That
reasoning holds and is not what failed. What it never considered is the other
direction: not what a registrant can reach, but what a *stranger* can make the
site do to somebody else's inbox. The threat HW-0015 addressed was privilege
escalation. This one is using the site as a mail relay aimed at a victim, and
registration confers no privilege either way.

Three endpoints each turned one unauthenticated request into one message
through the site's real Opalstack SMTP account:

| Endpoint | Bound before this record | Reaches |
| --- | --- | --- |
| `POST /register` | one per *distinct* address | anybody |
| `POST /confirm` | **none** | any unconfirmed address |
| `POST /reset` | **none** | registered *and confirmed* addresses |

`/register`'s bound was weaker than it looked. `unique_user_email` rejects an
exact repeat — and `SECURITY_USER_IDENTITY_ATTRIBUTES` defaults to
case-insensitive, so `Victim@` does not get past it either — but
`victim+1@gmail.com`, `victim+2@gmail.com` and `v.i.c.t.i.m@gmail.com` are
three distinct addresses to that validator and one inbox to Gmail. Nothing
normalised them.

A grep of the whole estate for
`limiter|ratelimit|throttle|cooldown|fail2ban|captcha|turnstile|limit_req`
across every `.py`, `.toml`, `.conf`, `.yaml` and `.sh` returned no hit in any
application or configuration file. There was no rate limiting anywhere, of
anything.

**And the damage does not stop at the inbox.** `/register` creates the `user`
row *before* the mail goes, and `confirmed_at` stays `NULL` if the link is
never followed. Because `user.email` is unique, somebody registering a
stranger's address squats it permanently, and leaves `/confirm` alive as an
unbounded amplifier aimed at that inbox. Meanwhile the mail leaves on the
site's own credential at a mailbox that is Opalstack's infrastructure: a
recipient who reports it trains a filter against this domain, and one who
complains to Opalstack opens an abuse ticket. That half does not heal when the
hole closes.

flask-security knows about this. `registerable.py:92-94` says the mitigation is
"to use signals and add specific application code" — though the note sits in
`register_existing`, which needs `SECURITY_RETURN_GENERIC_RESPONSES` and so
never runs here.

### The question that prompted it, and why the answer is no

The proposal on the table was `social-app-flask`, to authenticate through
Google and GitHub instead. Rejected as a fix for *this*, on four grounds:

1. **It addresses one of the three amplifiers.** Federated sign-in removes the
   registration amplifier, because the provider vouches for the address. It
   does nothing for `/confirm` or `/reset`, which were the two with no bound at
   all. While `SECURITY_RECOVERABLE` is on, a per-recipient throttle is needed
   regardless — so the throttle is unavoidable and social login is optional.
2. **Maintenance-only, by its own README**: "Only the core and Django modules
   are currently in development. All others are in maintenance only mode." No
   GitHub releases; twelve open pull requests. `social-core` itself is active
   (7.3.0, 2026-11-27); the Flask shim is not.
3. **It would be a second identity system in one app** — its own blueprint, the
   current user expected at `g.user`, and a default pipeline calling
   `create_user`, which would make rows violating podpack's `password` and
   `fs_uniquifier` `NOT NULL`.
4. **flask-security-too 5.9.2 already ships OAuth**, in `oauth_glue.py` over
   Authlib, with Google and GitHub providers. Adding a less maintained library
   to do what the installed one already does is the part that cannot be
   justified.

Federated sign-in remains worth having on its own merits, and the things it
needs — Authlib, which is not in `uv.lock`; a nullable `password`, which is a
podpack release; and a linking policy that requires both a verified-email claim
and `confirmed_at`, because otherwise a squat row becomes an account takeover —
are recorded as a separate strand rather than decided here.

## Decision

**Outbound mail is bounded per recipient, in `ReportingMailUtil`, and the bound
is a database constraint rather than a counted check.**

**Keyed on the recipient, not the client address.** The attacker's IP rotates
and the victim's inbox does not. It is also what OWASP's forgot-password cheat
sheet means by rate limiting "on a per-account basis".

**At `MailUtil`, because that is the one funnel.** Every `send_mail` call site
in flask-security goes through the module-level helper, which calls
`_security.mail_util.send_mail`. One override therefore covers `/register`,
`/confirm`, `/reset` and whatever mailing feature a release adds next — which
matters, because podpack maintains `MAILING_FEATURES` by hand precisely because
that list grows. The class already existed for HW-0014 and its docstring
already argued the point: the extension point exists, and a site that needs it
should use it.

**Two layers, because the damage has two halves.** `MailUtil.validate` is
reached by the register, confirm and reset forms and by nothing else —
`EmailValidation` calls it only when its `verify` flag is set, and `LoginForm`
does not set it — so a refusal there costs an attacker a form error and costs
this site no row, no password hash and no mail. `send_mail` is the authority and
is what spends the budget. `validate` deliberately does not consume: two layers
spending one budget would mean nothing was ever sent.

**The cap is `UNIQUE (recipient_key, bucket, slot)`.** Taking a slot is an
INSERT that either succeeds or raises `IntegrityError`, so "at most so many
messages to one recipient per window" is a property of the schema. The first
draft counted and then inserted, and its worst case was `limit +
concurrent_requests` — a bound that scaled with `GUNICORN_WORKERS`, which is a
line in `.env`. A bound that holds only at the worker count it was measured at
is not a bound.

**Normalisation is a key and never an identity.** Lowercased, `+tag` stripped,
dots stripped at Gmail only. `flask_security.forms.EmailValidation` assigns
whatever `validate` returns back to `field.data`, and *that is what gets
stored* — so a canonicalising validator would rewrite users' addresses and make
two legitimately distinct mailboxes unregisterable. `validate` returns
`super()`'s value untouched.

**A site-wide cap as well.** Per-recipient limits times unbounded recipients is
unbounded; a thousand distinct real addresses at one message each is how a
sending reputation goes, and the mailbox is somebody else's.

**It says so, when saying so gives nothing away.** Silence would leave a
legitimate registrant whose address shares a key with an attacker's waiting for
ever with nothing on screen. Held back under
`SECURITY_RETURN_GENERIC_RESPONSES`, reusing HW-0014's guard — and under that
setting `validate` stands aside entirely, because a form error is an outcome an
attacker can tell apart from a success, which is the one thing that setting
exists to prevent.

**It fails closed.** On podpack's own precedent that a guard which fails open is
not a guard — and caught, because letting an exception out of `forgot_password`
is the 500 HW-0014 exists to prevent.

**It reports itself to `/_status`**, read off the table so the numbers are the
deployment's rather than one worker's. A stranger had to tell us this was
happening.

**The settings live in `[limits]`** beside `max_upload_bytes`, which already
frames itself as what a request may cost this site. Not `app_config()`: that
reads `[apps.<name>]` keyed on `request.blueprint`, which during `POST
/register` is `security`, so it would have answered `{}` in silence.

**The squat rows are a command, not a cron.** `flask --app holdenweb main
prune-unconfirmed` lists by default and deletes only with `--delete`.

**This is the site's, for now.** Every podpack site that opens registration has
this hole, so the throttle belongs in the framework — but the API is being
guessed from one example. So: smallest local version now, the gap filed against
podpack as backlog item 44, and the local copy deleted and the version floor
moved when podpack ships it. The HW-0032 pattern; the floor is the receipt. The
table name is unprefixed so that move is an attribution change and not a
rename, and `main`'s `needs_tables` names it, which is what podpack's registry
asks for in place of the prefix.

## Consequences

**A targeted victim still gets one message per window.** This is a cooldown,
not a block. No design both lets a stranger register and never mails a stranger.

**An over-budget legitimate registrant waits.** Their address shares a
normalised key with an attacker's, and the only alternative is leaking which
addresses have been mailed. They are told, and the first drop per key per
window is logged — not every drop: backlog item 9 is that nothing rotates the
app logs, so a line per POST would turn a mail-bomb into a disk-fill on the one
host where that is unrecoverable.

**A failed delivery spends the budget.** The reservation is taken before
`super().send_mail`, because the job is to bound outbound work and a message
that raised halfway may still have been delivered. The cost is that an SMTP
outage spends a real user's allowance. Stated here rather than discovered during
the next outage.

**Under generic responses the row is still created.** `validate` stands aside,
so that half of the protection is traded for the enumeration guarantee. The
setting already makes that trade elsewhere — it mails an existing address a
"you are already registered" message for the same reason. This site has it off,
so the live path keeps both layers; a test pins the trade so it is not read as
an oversight.

**Normalisation is permanently incomplete**, and survivable only because it is
a key. A catch-all domain delivers every local part to one inbox; an attacker
with a domain of their own defeats the idea outright. Only `+` is treated as a
sub-address separator: other providers use other characters, Fastmail's `-`
among them, but hyphens are ordinary in real local parts and stripping them
would merge strangers into one budget, which is the worse failure.

**No cost is added for the attacker.** No captcha, no proof of work, no per-IP
limit. Turnstile on the register form is the control for bot-driven signup
across many addresses, and is deliberately not here: the complaint describes one
victim, which is the targeted case.

**The throttle is per deployment.** Staging and production bound separately.

**Pruning frees a squat address for the attacker as readily as for its owner**,
so it is maintenance rather than a fix, and it runs after the throttle is
deployed rather than before.

## What was falsified, and the two tests that were not evidence

Every mechanism was disabled in turn and the named test watched go red. Three
did not go red the first time, and each was a test that was not testing
anything:

- **The generic-responses guard.** The test asserted on a 302. Registration
  succeeds and redirects, so an unguarded flash lands on the *next* page and the
  assertion never saw it. It passed with the guard deleted. Now followed.
- **The guard around the throttle call in `send_mail`.** The test broke both
  `permitted` and `reserve`, so `validate` refused the form and `send_mail` —
  the guard actually under test — was never reached. Now breaks only `reserve`.
- **`reserve`'s own commit**, which is the sharper finding and is engine-shaped.
  `reserve` takes its slot inside `begin_nested()`, which it needs: on
  PostgreSQL a failed statement aborts the whole transaction unless it sits in a
  savepoint, and recovering from the `IntegrityError` is the entire mechanism.
  But **pysqlite does not nest SAVEPOINT**, so on SQLite *releasing* the
  savepoint commits — measured, not inferred. Every SQLite-based test therefore
  passes with the commit deleted, including a test written specifically to catch
  it by rolling back.

  Measured on PostgreSQL 17 on 2026-11-30, with a temp table in the maintenance
  database: savepoint released and no commit, a rollback left **0** rows; with
  the explicit commit, **1**. So the commit is load-bearing, and what it bears
  is `/confirm` and `/reset`, which register no `_view_commit` and whose
  teardown is `session.remove()` — a rollback. Without it the throttle would
  record nothing on exactly the two endpoints that had no bound, while passing
  every `/register` test.

  `test_the_reservation_survives_a_rollback` therefore needs PostgreSQL and
  skips without `HW_TEST_POSTGRES_URI`. A skip is not evidence, which is why the
  measurement above is recorded here and the test names what it would prove.
  This is HW-0027's split showing its edge: the fast loop cannot check
  everything the serving engine does.

The prune command's predicate was falsified the same way, clause by clause:
the grace window, the role check, the has-signed-in check, `confirmed_at IS
NULL` in the query, the dry-run default, and the grace period being read off
`SECURITY_CONFIRM_EMAIL_WITHIN` rather than hard-coded. Each one, disabled,
turned its test red.

**The lablog `RESTRICT` needed PostgreSQL too**, which makes the paragraph
above a pattern rather than a coincidence. `podpack_lablog` puts
`ON DELETE RESTRICT` on every `user.id` it references, and the prune turns the
resulting `IntegrityError` into a `ClickException` naming the row, leaving the
database untouched. SQLite cannot reach that branch at all: foreign keys are
off unless `PRAGMA foreign_keys` says otherwise and nothing sets it, so a
SQLite `--delete` deleted a lablog project's owner, left
`lablog_project.created_by_id` pointing at nothing, and reported success —
measured, which is how the gap was found.

`test_prune_abandons_the_whole_delete_when_lablog_holds_a_row` therefore skips
without `HW_TEST_POSTGRES_URI` as well. It seeds two prunable rows and holds
only one of them with a lablog reference, because the refused row surviving
says nothing about the transaction — the deletable row beside it surviving is
what separates "rolled back" from "stopped when it got there".

Falsified by deleting the `except IntegrityError` clause: red at
`assert "nothing was deleted" in result.output`, and **not** at
`assert result.exit_code != 0`, which the run passed on its way there. Without
the branch the error still ends the run non-zero and PostgreSQL still aborts the
transaction, so nothing is deleted either way; the only thing lost is the
explanation, and only the output assertion sees it. An exit-code assertion
added later would quietly stop testing anything, so the test says so in a
comment.

So HW-0027's split has now shown its edge twice in one change, at two different
layers. The fast loop is still worth having; what it cannot check is anything
whose mechanism is the serving engine's integrity enforcement.

**One mechanism is deliberately untested, and it is recorded rather than
quietly kept.** The deletion goes through the ORM rather than
`DELETE FROM "user"` — though not for the reason first recorded here, which
this paragraph now corrects. `roles_users.user_id` carries a foreign key with
no `ON DELETE` clause, and `NO ACTION` refuses the delete rather than
permitting a dangling row: on PostgreSQL a raw delete of a role-holder fails
with `roles_users_user_id_fkey`, and an orphan cannot even be inserted. What
the ORM buys is that SQLAlchemy clears the association first — measured as
`DELETE FROM roles_users`, then `DELETE FROM user` — so it succeeds where raw
SQL would be refused. The orphan is real only on SQLite, where foreign keys are
off unless `PRAGMA foreign_keys` says otherwise and the suite does not say so.

A test was written for exactly that — and passed with a raw delete
substituted, because the role clause above already excludes every row that
could have an association, so nothing this command deletes can orphan anything
on either engine. The test was deleted rather than kept as evidence of
something it could not see; the ORM delete stays as the safe default, so that
relaxing the role clause does not also require remembering this. The comment in
`views.py` says so.

## Alternatives considered

**Per-IP rate limiting**, with Flask-Limiter. Rejected twice over. It bounds the
wrong thing — the attacker's address, which rotates, rather than the victim's,
which does not — and Flask-Limiter's storage backends do not include
PostgreSQL, so adopting it would have meant adding Redis to a stack whose
ordering gates have already been paid for twice (podpack gotchas 1 and 4), plus
a volume to back up and one more thing to restore.

**A counter row per recipient per window**, upserted. Rejected: the only
safe form is `INSERT … ON CONFLICT DO UPDATE … RETURNING`, whose SQLAlchemy
spelling is dialect-specific, and HW-0027 and `alembic/env.py` both record
engine-neutrality as deliberate here. The slot constraint is a plain INSERT and
a plain unique index, identical on both engines.

**Row locking** — `SELECT … FOR UPDATE`, or `pg_advisory_xact_lock`. Rejected:
there is no row to lock for a first-time key, the advisory lock is
PostgreSQL-only, and a lock on this path is a lock held while SMTP is dialled.
The constraint gives the same guarantee with none of that.

**Closing registration**, as the site did from 2026-09-01 to 2026-09-04.
Rejected again, and for HW-0015's reason: it removes a feature the site wants in
order to fix a hole that needs fixing anyway, and it leaves `/reset` mailing.
`SECURITY_REGISTERABLE=False` in a deployment's `.env` remains the stop-gap
that needs no release, and is recorded in `operations.md` as such.

**Throttling in `send_mail` alone.** Rejected: the row is created and committed
before the mail is attempted, so that stops the mail and leaves the squat, the
address still unregisterable by its owner, and the password hash still spent per
request. `validate` is the half that makes a refused request cheap.

**Flashing nothing at all**, which the first draft of this change did.
Rejected on reading HW-0014's own argument: that guard is about `send_mail`
being reached only for an address that *has* an account, which is a narrower
fact than "this address was mailed recently". Silence has a cost and the guard
is per-setting, not blanket.

---

## Footnote, 2026-11-30: `password` is already nullable

Two places above cost federated sign-in a podpack release it does not need.
"Alternatives considered" has social-app-flask's pipeline making "rows violating
podpack's `password` and `fs_uniquifier` `NOT NULL`", and the Strand 2 paragraph
lists "a nullable `password`, which is a podpack release" among the things that
strand would need. The `fs_uniquifier` half holds. The `password` half does not.

`flask_security.models.fsqla.FsUserMixin` does declare
`password = Column(String(255), nullable=False)`, which is what was read. But
podpack imports `fsqla_v3` (`podpack/auth.py:33`), and `fsqla_v3.FsUserMixin`
overrides it: `password = Column(String(255), nullable=True)`. The running
model agrees -- `User.__table__.columns['password'].nullable` is `True` -- and
so does this site's own schema, where revision `69b5755e12e0` creates the
column `nullable=True`. Nothing needs changing for a user who has no password.

So Strand 2 is cheaper than recorded: Authlib is still absent from `uv.lock`,
and the linking policy still matters most, because a squat row plus
`associate_by_email` is an account takeover. But the column is not in the way,
and the claim that it was the largest hidden cost was simply wrong.

**Read the mixin that is imported, not the one that defines the field first.**
The `fsqla`/`fsqla_v2`/`fsqla_v3`/`fsqla_v4` chain exists so that each version
can change the previous one's columns, which makes a grep for a column name
answer with whichever version happens to come first in the results.
