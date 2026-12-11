"""create workspace_retention table

Revision ID: 9c1e7a4b2d10
Revises: 6afbb870915e
Create Date: 2026-12-07 12:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '9c1e7a4b2d10'
down_revision = '6afbb870915e'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('workspace_retention',
    sa.Column('user_id', sa.Integer(), nullable=False),
    sa.Column('ended_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('first_reminder_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('last_reminder_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_workspace_retention_user_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('user_id', name=op.f('pk_workspace_retention'))
    )


def downgrade():
    op.drop_table('workspace_retention')
