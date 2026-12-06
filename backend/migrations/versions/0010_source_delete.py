"""Include source removals in the project run journal."""

from alembic import op

revision = "0010_source_delete"
down_revision = "0009_board_creation_dates"
branch_labels = None
depends_on = None

CHECK = "ck_analysis_job_target"
STEPS = "'history', 'repeats', 'tasks', 'claims', 'claim_board', 'task_schedule', 'questions'"


def install_constraint(steps):
    op.drop_constraint(CHECK, "analysis_jobs", type_="check")
    op.create_check_constraint(
        CHECK, "analysis_jobs",
        "(step = 'source' AND document_id IS NOT NULL AND project_id IS NULL AND review_id IS NULL "
        "AND history_version IS NULL AND snapshot IS NULL) OR "
        f"(step IN ({steps}) AND document_id IS NULL AND project_id IS NOT NULL AND review_id IS NULL "
        "AND history_version IS NOT NULL AND snapshot IS NOT NULL) OR "
        "(step IN ('minutes_generate', 'minutes_check') AND document_id IS NULL AND project_id IS NOT NULL "
        "AND review_id IS NOT NULL AND history_version IS NULL AND snapshot IS NULL)",
    )


def upgrade():
    install_constraint(STEPS + ", 'source_delete'")


def downgrade():
    op.execute("DELETE FROM analysis_jobs WHERE step = 'source_delete'")
    install_constraint(STEPS)
