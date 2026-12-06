"""Persist task workflow, project members and claim verdicts."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0005_project_boards"
down_revision = "0004_project_checks"
branch_labels = None
depends_on = None


def change_constraint(steps):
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
        "team_members",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("guest_id", sa.Uuid(), sa.ForeignKey("guest_sessions.id", ondelete="SET NULL")),
        sa.Column("invitation_hash", sa.String(64), unique=True),
        sa.Column("invitation_expires_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("project_id", "guest_id"),
    )
    op.create_index("ix_team_members_project_id", "team_members", ["project_id"])
    op.create_table(
        "project_tasks",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("state", sa.String(16), nullable=False, server_default="new"),
        sa.Column("member_id", sa.Uuid(), sa.ForeignKey("team_members.id", ondelete="SET NULL")),
        sa.Column("data", JSONB, nullable=False),
        sa.CheckConstraint("state IN ('new', 'in_progress', 'done', 'cancelled')", name="ck_project_task_state"),
    )
    op.create_index("ix_project_tasks_project_id", "project_tasks", ["project_id"])
    op.create_index("ix_project_tasks_member_id", "project_tasks", ["member_id"])
    op.create_table(
        "project_claims",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("data", JSONB, nullable=False),
        sa.Column("history", JSONB, nullable=False),
    )
    op.create_index("ix_project_claims_project_id", "project_claims", ["project_id"])
    change_constraint("'history', 'repeats', 'tasks', 'claims', 'claim_board', 'task_schedule'")


def downgrade():
    op.execute("DELETE FROM analysis_jobs WHERE step IN ('claim_board', 'task_schedule')")
    change_constraint("'history', 'repeats', 'tasks', 'claims'")
    op.drop_table("project_claims")
    op.drop_table("project_tasks")
    op.drop_table("team_members")
