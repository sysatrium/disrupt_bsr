"""Persist open questions and their links to project tasks."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0008_project_questions"
down_revision = "0007_demo_team"
branch_labels = None
depends_on = None

STEPS = "'history', 'repeats', 'tasks', 'claims', 'claim_board', 'task_schedule'"


def constraint(steps):
    op.drop_constraint("ck_analysis_job_target", "analysis_jobs", type_="check")
    op.create_check_constraint(
        "ck_analysis_job_target", "analysis_jobs",
        "(step = 'source' AND document_id IS NOT NULL AND project_id IS NULL AND review_id IS NULL "
        "AND history_version IS NULL AND snapshot IS NULL) OR "
        f"(step IN ({steps}) AND document_id IS NULL AND project_id IS NOT NULL AND review_id IS NULL "
        "AND history_version IS NOT NULL AND snapshot IS NOT NULL) OR "
        "(step IN ('minutes_generate', 'minutes_check') AND document_id IS NULL AND project_id IS NOT NULL "
        "AND review_id IS NOT NULL AND history_version IS NULL AND snapshot IS NULL)",
    )


def upgrade():
    op.create_table(
        "project_questions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("task_id", sa.Uuid(), sa.ForeignKey("project_tasks.id", ondelete="SET NULL")),
        sa.Column("data", JSONB, nullable=False),
        sa.Column("confirmed_answer", JSONB),
    )
    op.create_index("ix_project_questions_project_id", "project_questions", ["project_id"])
    constraint(STEPS + ", 'questions'")


def downgrade():
    op.execute("DELETE FROM analysis_jobs WHERE step = 'questions'")
    constraint(STEPS)
    op.drop_table("project_questions")
