"""Persist the latest pre-event ticket upload summary for each event."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

revision = "c5f8b1d4e927"
down_revision = "b4e7a0c3d816"
branch_labels = None
depends_on = None


def upgrade():
    key = mysql.BIGINT(unsigned=True).with_variant(sa.Integer(), "sqlite")
    op.create_table(
        "pre_event_snapshots",
        sa.Column("event_id", key, sa.ForeignKey("events.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("uploaded_at", sa.DateTime(), nullable=False),
        sa.Column("total", key, nullable=False),
        sa.Column("checked_in", key, nullable=False),
        sa.CheckConstraint("total > 0 AND checked_in >= 0 AND checked_in <= total",
                           name="ck_pre_event_snapshot_counts"),
        mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_unicode_ci",
    )


def downgrade():
    op.drop_table("pre_event_snapshots")
