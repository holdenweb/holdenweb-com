"""What the suite needs in order to post to a form behind the proof of work.

A module of its own rather than fixtures in `conftest.py`, for a reason worth
writing down: there are two conftest files here, `tests/` and
`tests/integration/`, and neither is a package. Under pytest's default import
mode `from conftest import ...` in a test under `tests/` resolves to whichever
of them is in `sys.modules`, which turned out to be the integration one --
`ImportError: cannot import name 'solved' from
'.../tests/integration/conftest.py'`. A uniquely named module is unambiguous.

Fixtures would also have been the wrong shape. The posts that need a payload
are mostly made by plain helpers -- `register(client, email)` and the like --
which cannot ask for a fixture, so passing one in would have meant changing
their signatures and every call.
"""

from dataclasses import replace

from flask import Flask
from flask.testing import FlaskClient

from podpack_altcha import COST_BAND, solve

CHEAP = COST_BAND[0]
"""The proof-of-work cost the suite runs at: the lowest the app will accept.

Not the shipped 2500, because this is the fast loop (HW-0027) and the work is
real. Measured here, twenty solves at each cost in CPython: 69ms median and
338ms worst at this figure, against 181ms and 1366ms at the shipped one. The
suite solves a challenge for every post to a protected form, so the shipped
cost would add seconds to a run that is meant to take seconds.

What the override does not weaken is what the tests are for. The guard is the
same object with one number changed, so the signing, the verification, the
replay registry, the field and the endpoint are all the shipped code, and no
test asserts a duration. The number this takes out of the picture is put back
by `test_altcha.py`, which builds the site without the override and checks
that `[apps.altcha] cost` is what the guard ends up running.
"""


def cheapen(app: Flask, cost: int = CHEAP) -> None:
    """Swap the guard for the same guard at a cheaper cost.

    `Guard` is a frozen dataclass, so this is `replace` rather than an
    assignment, and what comes back is a guard built the way the app builds
    one -- not a stub. The secret is carried over, which is what lets a
    challenge minted afterwards still verify.
    """
    app.extensions["altcha"] = replace(app.extensions["altcha"], cost=cost)


def solved(client: FlaskClient) -> str:
    """A payload for the `altcha` field, got the way the widget gets one.

    Through the app's own endpoint rather than by calling `guard.challenge()`,
    so that a post from a test travels the path a browser does: the mount
    point, the view, the JSON, then the search for a number that makes the
    hash come out. A challenge is spendable once, so this is called per post
    and never hoisted into a constant.
    """
    return solve(client.get("/altcha/challenge").get_json())
