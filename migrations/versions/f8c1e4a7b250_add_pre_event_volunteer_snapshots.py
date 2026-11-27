"""Keep volunteer pre-event ticket uploads separate from participant tickets."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

revision = "f8c1e4a7b250"
down_revision = "e7b0d3f6a149"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "pre_event_volunteer_snapshots",
        sa.Column("event_id", mysql.BIGINT(unsigned=True).with_variant(sa.Integer(), "sqlite"),
                  sa.ForeignKey("events.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("payload", mysql.LONGTEXT().with_variant(sa.Text(), "sqlite"), nullable=False),
        mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_unicode_ci",
    )


def downgrade():
    op.drop_table("pre_event_volunteer_snapshots")
