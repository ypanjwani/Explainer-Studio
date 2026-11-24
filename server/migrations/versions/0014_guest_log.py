"""guest_log: one row per guest (guest mode), kept after the guest is merged, cleared or pruned, for the guest-mode numbers

Revision ID: 0014
Revises: 0013
Create Date: 2026-11-23

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0014"
down_revision: Union[str, Sequence[str], None] = "0013"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('guest_log',
        sa.Column('guest_id', sa.String(length=32), nullable=False),
        sa.Column('created_at', sa.BigInteger(), nullable=False),
        sa.Column('net', sa.String(length=64), nullable=True),
        sa.Column('ended_at', sa.BigInteger(), nullable=True),
        sa.Column('outcome', sa.String(length=20), nullable=True),
        sa.Column('account_id', sa.String(length=32), nullable=True),
        sa.Column('explainers', sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint('guest_id'),
    )
    op.create_index('ix_guest_log_created', 'guest_log', ['created_at'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_guest_log_created', table_name='guest_log')
    op.drop_table('guest_log')
