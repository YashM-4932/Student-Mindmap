"""insight card misses

Counts the later tests that showed no sign of a candidate (seen-once) insight card, so cards
that are never confirmed expire instead of staying forever.

Revision ID: a3e9c7b1d5f2
Revises: f1c3a9d2b7e4
Create Date: 2026-12-03 01:30:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a3e9c7b1d5f2'
down_revision: Union[str, Sequence[str], None] = 'f1c3a9d2b7e4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('insight_cards', schema=None) as batch_op:
        batch_op.add_column(sa.Column('misses', sa.Integer(), nullable=False, server_default='0'))


def downgrade() -> None:
    with op.batch_alter_table('insight_cards', schema=None) as batch_op:
        batch_op.drop_column('misses')
