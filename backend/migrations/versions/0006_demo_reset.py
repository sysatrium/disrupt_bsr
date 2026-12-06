"""Track demo generations and keep the latest usage when resetting a copy."""

import sqlalchemy as sa
from alembic import op

revision = "0006_demo_reset"
down_revision = "0005_project_boards"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("projects", sa.Column("generation", sa.Integer(), server_default="1", nullable=False))
    op.create_table(
        "reset_analysis_usage",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("owner_id", sa.Uuid(), sa.ForeignKey("guest_sessions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_reset_analysis_usage_created_at", "reset_analysis_usage", ["created_at"])


def downgrade():
    op.drop_table("reset_analysis_usage")
    op.drop_column("projects", "generation")
