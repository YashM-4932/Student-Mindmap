"""paper import blueprint mode

"fixed": the import uses the blueprint it was created with (e.g. JEE Main, 75 questions).
"from_paper": the blueprint is rebuilt from the sections printed on the paper after every read,
so a paper whose sections differ from JEE Main (e.g. a 55-question practice set) keeps its own
section sizes and question numbers.

Revision ID: b7d2e4f6a8c1
Revises: a3e9c7b1d5f2
Create Date: 2026-12-04 07:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b7d2e4f6a8c1'
down_revision: Union[str, Sequence[str], None] = 'a3e9c7b1d5f2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('paper_imports', schema=None) as batch_op:
        batch_op.add_column(sa.Column('blueprint_mode', sa.String(length=20), nullable=False,
                                      server_default='fixed'))


def downgrade() -> None:
    with op.batch_alter_table('paper_imports', schema=None) as batch_op:
        batch_op.drop_column('blueprint_mode')
