"""Allow durable project snapshots for task and claim checks."""

from alembic import op

revision = "0004_project_checks"
down_revision = "0003_meeting_review"
branch_labels = None
depends_on = None


def change_constraint(project_steps: str) -> None:
    op.drop_constraint("ck_analysis_job_target", "analysis_jobs", type_="check")
    op.create_check_constraint(
        "ck_analysis_job_target", "analysis_jobs",
        "(step = 'source' AND document_id IS NOT NULL AND project_id IS NULL AND review_id IS NULL "
        "AND history_version IS NULL AND snapshot IS NULL) OR "
        f"(step IN ({project_steps}) AND document_id IS NULL AND project_id IS NOT NULL AND review_id IS NULL "
        "AND history_version IS NOT NULL AND snapshot IS NOT NULL) OR "
        "(step IN ('minutes_generate', 'minutes_check') AND document_id IS NULL AND project_id IS NOT NULL "
        "AND review_id IS NOT NULL AND history_version IS NULL AND snapshot IS NULL)",
    )


def upgrade():
    change_constraint("'history', 'repeats', 'tasks', 'claims'")


def downgrade():
    op.execute("DELETE FROM analysis_jobs WHERE step IN ('tasks', 'claims')")
    change_constraint("'history', 'repeats'")
