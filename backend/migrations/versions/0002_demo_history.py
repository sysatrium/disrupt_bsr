"""Add versioned demo imports and project decision history jobs."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0002_demo_history"
down_revision = "0001_workspace"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("projects", sa.Column("demo_package", sa.String(80)))
    op.add_column("projects", sa.Column("demo_version", sa.String(24)))
    op.add_column("projects", sa.Column("demo_request_key", sa.Uuid()))
    op.add_column("projects", sa.Column("timezone", sa.String(60), server_default="Europe/Moscow", nullable=False))
    op.add_column("projects", sa.Column("stale_after_days", sa.Integer(), server_default="7", nullable=False))
    op.create_unique_constraint("uq_projects_demo_request", "projects", ["owner_id", "demo_request_key"])

    op.add_column("documents", sa.Column("kind", sa.String(20), server_default="note", nullable=False))
    op.add_column("documents", sa.Column("meeting_date", sa.Date()))

    op.alter_column("analysis_jobs", "document_id", nullable=True)
    op.add_column("analysis_jobs", sa.Column("project_id", sa.Uuid()))
    op.add_column("analysis_jobs", sa.Column("history_version", sa.Integer()))
    op.add_column("analysis_jobs", sa.Column("snapshot", JSONB(none_as_null=True)))
    op.create_foreign_key("fk_analysis_history_project", "analysis_jobs", "projects", ["project_id"], ["id"], ondelete="CASCADE")
    op.create_unique_constraint("uq_analysis_history_version", "analysis_jobs", ["project_id", "history_version"])
    op.create_check_constraint(
        "ck_analysis_job_target", "analysis_jobs",
        "(document_id IS NOT NULL AND project_id IS NULL AND history_version IS NULL AND snapshot IS NULL) OR "
        "(document_id IS NULL AND project_id IS NOT NULL AND history_version IS NOT NULL AND snapshot IS NOT NULL)",
    )


def downgrade():
    op.execute("DELETE FROM analysis_jobs WHERE document_id IS NULL")
    op.drop_constraint("ck_analysis_job_target", "analysis_jobs", type_="check")
    op.drop_constraint("uq_analysis_history_version", "analysis_jobs", type_="unique")
    op.drop_constraint("fk_analysis_history_project", "analysis_jobs", type_="foreignkey")
    for column in ("snapshot", "history_version", "project_id"):
        op.drop_column("analysis_jobs", column)
    op.alter_column("analysis_jobs", "document_id", nullable=False)
    for column in ("meeting_date", "kind"):
        op.drop_column("documents", column)
    op.drop_constraint("uq_projects_demo_request", "projects", type_="unique")
    for column in ("stale_after_days", "timezone", "demo_request_key", "demo_version", "demo_package"):
        op.drop_column("projects", column)
