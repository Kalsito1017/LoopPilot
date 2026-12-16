"""human input requests

Revision ID: 0002_human_input_requests
Revises: a73e30341b0a
Create Date: 2026-12-15 23:15:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '0002_human_input_requests'
down_revision: Union[str, Sequence[str], None] = 'a73e30341b0a'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'human_input_requests',
        sa.Column('id', sa.String(length=64), nullable=False),
        sa.Column('task_id', sa.String(length=64), nullable=False),
        sa.Column('reason', sa.Text(), nullable=False),
        sa.Column(
            'context',
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'),
            nullable=False,
        ),
        sa.Column('status', sa.String(length=32), nullable=False),
        sa.Column('guidance', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('resolved_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['task_id'], ['tasks.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('human_input_requests', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_human_input_requests_status'), ['status'], unique=False)
        batch_op.create_index(batch_op.f('ix_human_input_requests_task_id'), ['task_id'], unique=False)


def downgrade() -> None:
    with op.batch_alter_table('human_input_requests', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_human_input_requests_task_id'))
        batch_op.drop_index(batch_op.f('ix_human_input_requests_status'))
    op.drop_table('human_input_requests')
