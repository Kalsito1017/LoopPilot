"""approval request kind

Revision ID: 0003_approval_kind
Revises: 0002_human_input_requests
Create Date: 2026-12-16 00:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = '0003_approval_kind'
down_revision: Union[str, Sequence[str], None] = '0002_human_input_requests'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('approval_requests', schema=None) as batch_op:
        batch_op.add_column(
            sa.Column('kind', sa.String(length=32), nullable=False, server_default='action')
        )


def downgrade() -> None:
    with op.batch_alter_table('approval_requests', schema=None) as batch_op:
        batch_op.drop_column('kind')
