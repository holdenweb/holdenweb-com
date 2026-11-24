"""lablog: app schema

Revision ID: 13dfa53f7829
Revises: d63cab7e83fd
Create Date: 2026-11-23 19:54:26.191475

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# Unconditional, and needed more often than it looks. Autogenerate renders the
# `permissions` column of the login tables as
# `flask_security.datastore.AsaList()` and does *not* emit an import for it, so
# a revision touching those tables dies with `NameError: name 'flask_security'
# is not defined` -- at migrate time, on a deployment, rather than when it was
# written. Every podpack site has those tables since ADR-0033 and every one has
# the dependency, so the honest fix is to import it always and let the noqa
# carry the revisions that do not need it.
import flask_security.datastore  # noqa: F401


# revision identifiers, used by Alembic.
revision: str = '13dfa53f7829'
down_revision: Union[str, Sequence[str], None] = 'd63cab7e83fd'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # Batch mode, which is what "please adjust!" meant here. Autogenerate wrote
    # these as two bare `op.` calls, and the second one cannot run on SQLite:
    # `No support for ALTER of constraints in SQLite dialect`. Worse than a
    # clean failure, because alembic treats SQLite DDL as non-transactional --
    # the ADD COLUMN above had already landed, the version stayed at
    # d63cab7e83fd, and the next `alembic upgrade head` died on `duplicate
    # column name: home_directory` with the database needing a hand to get out.
    # PostgreSQL never saw it: staging and production migrated cleanly, and the
    # test suite builds its schema with `db.create_all()` and never runs this
    # file at all, so the first thing to meet it was a laptop.
    #
    # Batch mode is the engine-neutral spelling. On SQLite it rebuilds the
    # table by copy-and-move; on PostgreSQL it emits the same two ALTER TABLE
    # statements this revision always emitted, byte for byte -- checked with
    # `alembic upgrade d63cab7e83fd:13dfa53f7829 --sql` against a postgresql
    # URL -- which is why this is a safe change to a revision the deployments
    # have already applied.
    with op.batch_alter_table('lablog_project') as batch_op:
        batch_op.add_column(sa.Column('home_directory', sa.String(length=1024), nullable=True))
        batch_op.create_unique_constraint('uq_lablog_project_home_directory', ['home_directory'])


def downgrade() -> None:
    """Downgrade schema."""
    # Batch mode for the same reason as the upgrade: dropping a constraint is
    # the other half of what SQLite will not ALTER.
    with op.batch_alter_table('lablog_project') as batch_op:
        batch_op.drop_constraint('uq_lablog_project_home_directory', type_='unique')
        batch_op.drop_column('home_directory')
