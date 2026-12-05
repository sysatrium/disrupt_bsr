"""Add durable repeat analysis, minutes reviews and user revisions."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0003_meeting_review"
down_revision = "0002_demo_history"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "minutes_reviews",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("transcript_id", sa.Uuid(), sa.ForeignKey("documents.id", ondelete="CASCADE"), nullable=False),
        sa.Column("draft_document_id", sa.Uuid(), sa.ForeignKey("documents.id", ondelete="CASCADE")),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("draft", JSONB(none_as_null=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_minutes_reviews_project_id", "minutes_reviews", ["project_id"])
    op.create_table(
        "minutes_actions",
        sa.Column("review_id", sa.Uuid(), sa.ForeignKey("minutes_reviews.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("change_index", sa.Integer(), primary_key=True),
        sa.Column("decision", sa.String(12), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("revision", JSONB(none_as_null=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )

    op.add_column("analysis_jobs", sa.Column("step", sa.String(20), server_default="source", nullable=False))
    op.add_column("analysis_jobs", sa.Column("review_id", sa.Uuid()))
    op.create_foreign_key("fk_analysis_minutes_review", "analysis_jobs", "minutes_reviews", ["review_id"], ["id"], ondelete="CASCADE")
    op.execute("UPDATE analysis_jobs SET step = 'history' WHERE project_id IS NOT NULL")
    op.drop_constraint("uq_analysis_history_version", "analysis_jobs", type_="unique")
    op.drop_constraint("ck_analysis_job_target", "analysis_jobs", type_="check")
    op.create_unique_constraint("uq_analysis_snapshot_version", "analysis_jobs", ["project_id", "step", "history_version"])
    op.create_unique_constraint("uq_analysis_minutes_step", "analysis_jobs", ["review_id", "step"])
    op.create_check_constraint(
        "ck_analysis_job_target", "analysis_jobs",
        "(step = 'source' AND document_id IS NOT NULL AND project_id IS NULL AND review_id IS NULL "
        "AND history_version IS NULL AND snapshot IS NULL) OR "
        "(step IN ('history', 'repeats') AND document_id IS NULL AND project_id IS NOT NULL AND review_id IS NULL "
        "AND history_version IS NOT NULL AND snapshot IS NOT NULL) OR "
        "(step IN ('minutes_generate', 'minutes_check') AND document_id IS NULL AND project_id IS NOT NULL "
        "AND review_id IS NOT NULL AND history_version IS NULL AND snapshot IS NULL)",
    )


def downgrade():
    op.execute("DELETE FROM analysis_jobs WHERE step IN ('repeats', 'minutes_generate', 'minutes_check')")
    op.drop_constraint("ck_analysis_job_target", "analysis_jobs", type_="check")
    op.drop_constraint("uq_analysis_snapshot_version", "analysis_jobs", type_="unique")
    op.drop_constraint("uq_analysis_minutes_step", "analysis_jobs", type_="unique")
    op.drop_constraint("fk_analysis_minutes_review", "analysis_jobs", type_="foreignkey")
    op.create_unique_constraint("uq_analysis_history_version", "analysis_jobs", ["project_id", "history_version"])
    op.create_check_constraint(
        "ck_analysis_job_target", "analysis_jobs",
        "(document_id IS NOT NULL AND project_id IS NULL AND history_version IS NULL AND snapshot IS NULL) OR "
        "(document_id IS NULL AND project_id IS NOT NULL AND history_version IS NOT NULL AND snapshot IS NOT NULL)",
    )
    op.drop_column("analysis_jobs", "review_id")
    op.drop_column("analysis_jobs", "step")
    op.drop_table("minutes_actions")
    op.drop_table("minutes_reviews")
