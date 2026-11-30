"""The site's own routes, packaged as its in-repo podpack app.

Content and QR codes moved out to `podpack-pages` and `podpack-qrcode`; what
stays here is the front page, the odd utility route, and permanent redirects
teaching the old content URLs their new addresses.
"""

from datetime import timedelta

import click
from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)

from flask_security.utils import naive_utcnow
from sqlalchemy.exc import IntegrityError

from podpack import Section, SiteApp, db, operator_required
from podpack.auth import user_datastore

from .throttle import report as throttle_report
from .version import __version__

blueprint = Blueprint("main", __name__)


def has_no_empty_params(rule):
    defaults = rule.defaults if rule.defaults is not None else ()
    arguments = rule.arguments if rule.arguments is not None else ()
    return len(defaults) >= len(arguments)


def site_map(app):
    links = []
    for rule in app.url_map.iter_rules():
        # Filter out rules we can't navigate to in a browser
        # and rules that require parameters
        if "GET" in rule.methods and has_no_empty_params(rule):
            url = url_for(rule.endpoint, **(rule.defaults or {}))
            links.append({
                "url": url,
                "rule": rule.endpoint,
            })
    return links


######## / ########
@blueprint.route("/")
def home_page():
    "Serve home page from index.html."
    return render_template("index.html")


######## /config ########
# Config keys whose *value* is a secret: any name carrying one of these markers,
# plus the database URI, whose name does not advertise the password embedded in
# it. Reported as shape, never value -- the house rule for secrets everywhere.
_SECRET_MARKERS = ("SECRET", "PASSWORD", "SALT", "TOKEN", "KEY")


def _redacted(key, value):
    name = key.upper()
    if name == "SQLALCHEMY_DATABASE_URI" or any(m in name for m in _SECRET_MARKERS):
        return f"<redacted, {len(str(value))} chars>"
    return str(value)


@blueprint.route("/config")
@operator_required
def get_version():
    # Operator-only. The guard is podpack's since 0.9.3: it asks this site's
    # configured admin predicate (ADR-0033, defaulting to membership of the
    # `admin` role), treats a raising predicate as a refusal, and answers 404
    # rather than 403 -- a 403 would confirm the route exists. It was written
    # out here for as long as podpack had none to share (backlog 30).
    #
    # The secret *values* are redacted below regardless -- SECRET_KEY, the
    # database URI, MAIL_PASSWORD and friends -- so a slip in that guard, of
    # which there has been one, cannot leak them: the guard defends the
    # config's shape, the redaction defends its secrets.
    return {
        "server_version": __version__,
        "site_map": site_map(current_app),
        "config": {k: _redacted(k, v) for (k, v) in current_app.config.items()},
    }


######## /ip ########
@blueprint.route("/ip", methods=["GET"])
def get_my_ip():
    return jsonify({'ip': request.remote_addr}), 200


######## /parts/xxxxxxx ########
@blueprint.route("/parts/<number>")
def parts_demo(number: str):
    if number != "demo":
        flash("Sorry, we only do demos at present!")
        abort(404)
    return redirect(url_for("pages.page", name="parts_demo"))


######## /python -> the pybooks app ########
# The Python course content now lives in the pybooks app at /pybooks (it moved
# out of the retired static tree, briefly through the pages app, and now stands
# as its own app). This is a permanent redirect for old /python bookmarks -- the
# nav's "Python" entry is pybooks' own now, not this route. Every old sub-path
# collapses onto the pybooks root; deep links that named a specific page are
# caught by the /pages/python-classes route below instead.
@blueprint.route("/python/", defaults={"path": ""})
@blueprint.route("/python/<path:path>")
def python_docs(path: str):
    return redirect(url_for("pybooks.page"), 301)


######## /pages/python-classes/... -> pybooks (old deep links) ########
# The course books moved out of the pages app into pybooks, so a bookmark to a
# page under /pages/python-classes follows to the same path under /pybooks. This
# has more static segments than the pages app's own /<path:name> catch-all, so
# Flask routes it here first -- a fact pinned by
# test_old_python_classes_urls_redirect_to_pybooks, since the route depends on
# exactly that precedence.
@blueprint.route("/pages/python-classes", defaults={"rest": ""})
@blueprint.route("/pages/python-classes/", defaults={"rest": ""})
@blueprint.route("/pages/python-classes/<path:rest>")
def legacy_python_classes(rest: str):
    return redirect(url_for("pybooks.page", name=rest), 301)


######## Legacy content URLs ########
# /note/, /page/ and /asset/ belong to the pages app now, which serves one
# name space instead of two. Old addresses are taught the new ones, so
# bookmarks and search engines follow.

@blueprint.route("/note/<name>")
def legacy_note(name: str):
    return redirect(url_for("pages.page", name=name), 301)


@blueprint.route("/page/<path:name>/")
def legacy_page(name: str):
    return redirect(url_for("pages.page", name=name), 301)


@blueprint.route("/asset/<path:path>")
def legacy_asset(path: str):
    # Old asset paths carried the tree name ("html/..." or "md/..."); the
    # unified space drops it.
    head, _, tail = path.partition("/")
    if head in ("html", "md") and tail:
        path = tail
    return redirect(url_for("pages.asset", path=path), 301)


@blueprint.cli.command("prune-unconfirmed")
@click.option(
    "--delete",
    is_flag=True,
    help="Actually delete. Without it, the candidates are only listed.",
)
@click.option(
    "--older-than",
    type=int,
    metavar="HOURS",
    help="Override the grace period, which defaults to SECURITY_CONFIRM_EMAIL_WITHIN.",
)
def prune_unconfirmed(delete: bool, older_than: int | None) -> None:
    """Remove accounts registered to addresses nobody ever verified.

    HW-0038. `/register` creates the row before the mail goes, and
    `confirmed_at` stays NULL if the link is never followed -- so somebody
    registering a stranger's address leaves a row that squats it for good,
    because `user.email` is unique, and that keeps `/confirm` alive as an
    amplifier aimed at that inbox. The throttle stops the mail; it cannot
    unmake the rows already there.

    Listing is the default and deleting takes a flag, because this runs against
    production and the first thing an operator wants is to see what it would
    take. §12 of operations.md learned that the slow way.

    Run it *after* the throttle is deployed. Freeing an address while the
    attacker is still active just lets them squat it again.
    """
    grace = (
        timedelta(hours=older_than)
        if older_than is not None
        else current_app.config["SECURITY_CONFIRM_EMAIL_WITHIN"]
    )
    cutoff = naive_utcnow() - grace

    # Unconfirmed and old enough is the query; the rest is read off each row,
    # because "holds no role" and "never logged in" are cheaper to state in
    # Python than to join for, and this command is not on a hot path.
    unconfirmed = (
        db.session.execute(
            db.select(user_datastore.user_model)
            .where(user_datastore.user_model.confirmed_at.is_(None))
            .order_by(user_datastore.user_model.create_datetime)
        )
        .scalars()
        .all()
    )

    candidates, refused = [], []
    for user in unconfirmed:
        if user.create_datetime is None or user.create_datetime > cutoff:
            # Inside the grace window the mailed link still works, so this may
            # be a real registrant who has not reached their inbox yet. The
            # number comes from the config that governs the token rather than
            # from a guess here, so the two cannot drift apart.
            refused.append((user.email, "still within the confirmation window"))
        elif user.roles:
            # The half-finished admin bootstrap of operations.md §12:
            # `users create` then `roles add` then `users confirm`. Deleting
            # one of these locks the operator out of /_status.
            refused.append((user.email, f"holds {', '.join(r.name for r in user.roles)}"))
        elif user.last_login_at is not None or (user.login_count or 0) > 0:
            # Possible if SECURITY_LOGIN_WITHOUT_CONFIRMATION was ever on.
            # Whatever the gate says now, somebody has used this account.
            refused.append((user.email, "has signed in before"))
        else:
            candidates.append(user)

    for email, why in refused:
        click.echo(f"  keeping {email}: {why}")
    for user in candidates:
        age = naive_utcnow() - user.create_datetime
        click.echo(f"  {'deleting' if delete else 'would delete'} {user.email}"
                   f" (unconfirmed for {age.days}d)")

    click.echo(
        f"{len(candidates)} unconfirmed account(s) past the grace period, "
        f"{len(refused)} kept."
    )
    if not delete:
        if candidates:
            click.echo("Nothing deleted. Pass --delete to act on this list.")
        return
    if not candidates:
        return

    # Through the ORM, not DELETE FROM "user" -- but not for the reason first
    # recorded here. `roles_users.user_id` has a foreign key with no ON DELETE
    # clause, and NO ACTION refuses the delete rather than permitting a
    # dangling row: on PostgreSQL a raw delete of a role-holder fails with
    # roles_users_user_id_fkey, and an orphan cannot even be inserted.
    # `db.session.delete` clears the association first -- measured as
    # DELETE FROM roles_users, then DELETE FROM user -- so it succeeds where
    # raw SQL would be refused. The orphan is real only on SQLite, where
    # foreign keys are off unless PRAGMA foreign_keys says otherwise, which
    # the suite does not.
    #
    # Unreachable from here on either engine: the role clause above excludes
    # every row that could have an association. A test asserting the orphan
    # rows was written, found to pass with a raw delete for that reason, and
    # deleted rather than kept as evidence of something it could not see. The
    # ORM delete stays as the safe default, so that relaxing the role clause
    # does not also require remembering this.
    for user in candidates:
        db.session.delete(user)
    try:
        db.session.commit()
    except IntegrityError as exc:
        # podpack_lablog puts ON DELETE RESTRICT on every user.id it
        # references, which is the right backstop with the wrong error message.
        # The whole transaction goes back rather than leaving a half-done
        # prune: a partial delete is the one outcome nobody can reason about.
        db.session.rollback()
        raise click.ClickException(
            "a candidate is still referenced -- probably by lablog -- so "
            f"nothing was deleted: {exc.orig}"
        ) from exc
    click.secho(f"Deleted {len(candidates)} unconfirmed account(s).", fg="green")


class MainApp(SiteApp):
    """The site's own app, which reports the mail throttle to `/_status`.

    A stranger had to tell us the site was being used to flood an inbox. The
    throttle silences that without making it visible, so the numbers go where
    the operator already looks. Health is deliberately not reported: a throttle
    doing its job is not an unhealthy site, and `/healthz` runs every ten
    seconds.
    """

    def status(self) -> dict[str, object]:
        return {"mail_throttle": throttle_report()}


site_app = MainApp(
    blueprint=blueprint,
    url_prefix=None,          # the site root: the front page is this app's
    nav=(
        # "Python" is the pybooks app's nav entry now (podpack_pages.pybooks);
        # this app must not contribute it too, or the nav lists it twice.
        Section("Home", "main.home_page"),
    ),
    # `user`, `role` and `roles_users` became podpack's when login did
    # (ADR-0033), and podpack records itself as their owner; claiming them here
    # too would be this app asserting ownership of the framework's tables,
    # which is the collision `defines_tables` exists to make visible rather
    # than a use of it.
    #
    # `mail_send_log` is different and is named here on purpose. The mapper
    # registry already attributes it to this app -- it is declared in
    # `holdenweb.models` -- so this is not a claim of ownership; it is the
    # registry's own answer to the warning about a table name the app's name
    # does not prefix. The name is unprefixed because this moves into podpack
    # when a second site takes registrations (HW-0038), and a name podpack can
    # keep makes that an attribution change rather than a rename.
    needs_tables=frozenset({"mail_send_log"}),
)
