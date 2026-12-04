"""paper import marking

The marking scheme a teacher set for an imported paper (marks for a correct, wrong and blank
answer). Null means: use what the paper's instructions print, else the blueprint's marking.

Revision ID: c4e8a2d6f9b1
Revises: b7d2e4f6a8c1
Create Date: 2026-12-04 11:30:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = 'c4e8a2d6f9b1'
down_revision: Union[str, Sequence[str], None] = 'b7d2e4f6a8c1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('paper_imports', schema=None) as batch_op:
        batch_op.add_column(sa.Column('marking', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()),
                                                                        'postgresql'), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('paper_imports', schema=None) as batch_op:
        batch_op.drop_column('marking')
