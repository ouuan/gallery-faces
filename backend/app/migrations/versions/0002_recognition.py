"""Transient recognition claims and public compute queue."""

from alembic import op
import sqlalchemy as sa


revision = '0002'
down_revision = '0001'


def upgrade():
    op.create_table('recognition_claims',
        sa.Column('digest', sa.Text, primary_key=True), sa.Column('network', sa.Text, nullable=False),
        sa.Column('task_id', sa.BigInteger, sa.ForeignKey('tasks.id', ondelete='CASCADE'), unique=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.text('statement_timestamp()')),
        sa.Column('lease', sa.DateTime(timezone=True), nullable=False))
    op.create_index('public_recognition_queue', 'tasks', ['id'], postgresql_where=sa.text("kind='recognition' AND status='queued'"))


def downgrade():
    op.drop_index('public_recognition_queue', table_name='tasks')
    op.drop_table('recognition_claims')
