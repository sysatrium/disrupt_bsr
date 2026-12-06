"""Add the pilot team to existing demo copies."""

from uuid import uuid4

import sqlalchemy as sa
from alembic import op

revision = "0007_demo_team"
down_revision = "0006_demo_reset"
branch_labels = None
depends_on = None


def upgrade():
    db = op.get_bind()
    projects = sa.table("projects", sa.column("id", sa.Uuid), sa.column("owner_id", sa.Uuid),
                        sa.column("demo_package", sa.String), sa.column("demo_version", sa.String))
    members = sa.table("team_members", sa.column("id", sa.Uuid), sa.column("project_id", sa.Uuid),
                       sa.column("guest_id", sa.Uuid), sa.column("name", sa.String))
    copies = db.execute(sa.select(projects.c.id, projects.c.owner_id).where(
        projects.c.demo_package == "pilot-launch", projects.c.demo_version == "1.0.0",
    ).order_by(projects.c.id).with_for_update()).all()
    for project_id, owner_id in copies:
        existing = db.execute(sa.select(members.c.name, members.c.guest_id)
                              .where(members.c.project_id == project_id)).all()
        names = {name.casefold() for name, _ in existing}
        added = []
        if not any(guest_id == owner_id for _, guest_id in existing):
            label = "Вы (владелец)"
            suffix = 2
            while label.casefold() in names:
                label = f"Вы (владелец) {suffix}"
                suffix += 1
            added.append({"id": uuid4(), "project_id": project_id, "guest_id": owner_id, "name": label})
        for name in ("Ирина", "Олег", "Вера", "Марина", "Денис"):
            if name.casefold() not in names:
                added.append({"id": uuid4(), "project_id": project_id, "guest_id": None, "name": name})
        if added:
            db.execute(sa.insert(members), added)


def downgrade():
    # Seeded members may already have invitations or task assignments.
    pass
