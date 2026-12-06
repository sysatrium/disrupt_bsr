"""Record creation times for future tasks and questions."""

from alembic import op
import sqlalchemy as sa

revision = "0009_board_creation_dates"
down_revision = "0008_project_questions"
branch_labels = None
depends_on = None


def upgrade():
    for table in ("project_tasks", "project_questions"):
        op.add_column(table, sa.Column("created_at", sa.DateTime(timezone=True)))
        op.alter_column(table, "created_at", server_default=sa.func.now())


def downgrade():
    for table in ("project_tasks", "project_questions"):
        op.drop_column(table, "created_at")
