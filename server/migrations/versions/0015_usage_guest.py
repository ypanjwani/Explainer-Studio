"""usage_events.guest: spend made by a guest, marked when written, so the all-guests daily cap (GUEST_GLOBAL_DAILY_USD) keeps
counting it after the guest is deleted, pruned or signs in

Revision ID: 0015
Revises: 0014
Create Date: 2026-11-24

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0015"
down_revision: Union[str, Sequence[str], None] = "0014"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('usage_events') as batch:
        batch.add_column(sa.Column('guest', sa.Boolean(), nullable=False, server_default=sa.false()))
    # Rows of guests that still exist. Rows of guests already deleted or merged can't be told apart any more.
    usage = sa.table('usage_events', sa.column('user_id', sa.String), sa.column('guest', sa.Boolean))
    users = sa.table('users', sa.column('id', sa.String), sa.column('is_guest', sa.Boolean))
    op.execute(usage.update().where(usage.c.user_id.in_(sa.select(users.c.id).where(users.c.is_guest.is_(True))))
               .values(guest=True))


def downgrade() -> None:
    with op.batch_alter_table('usage_events') as batch:
        batch.drop_column('guest')
