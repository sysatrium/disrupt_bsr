"""Persist minutes approval and one revocable viewing link per review."""

import sqlalchemy as sa
from alembic import op

revision = "0011_minutes_delivery"
down_revision = "0010_source_delete"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("minutes_reviews", sa.Column("finalized_at", sa.DateTime(timezone=True), nullable=True))
    op.create_table(
        "minutes_shares",
        sa.Column("review_id", sa.Uuid(), sa.ForeignKey("minutes_reviews.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
    )


def downgrade():
    op.drop_table("minutes_shares")
    op.drop_column("minutes_reviews", "finalized_at")
