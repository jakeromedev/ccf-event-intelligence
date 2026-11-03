"""Store volunteer snapshots in the database for portable backups."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

revision = "a3d6f9b2c705"
down_revision = "f2c5e8a1b704"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "volunteer_snapshots",
        sa.Column("event_id", mysql.BIGINT(unsigned=True).with_variant(sa.Integer(), "sqlite"),
                  sa.ForeignKey("events.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("kind", sa.String(16), primary_key=True),
        sa.Column("payload", mysql.LONGTEXT().with_variant(sa.Text(), "sqlite"), nullable=False),
        sa.CheckConstraint("kind IN ('roster','registrations')", name="ck_volunteer_snapshot_kind"),
        mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_unicode_ci",
    )


def downgrade():
    op.drop_table("volunteer_snapshots")
