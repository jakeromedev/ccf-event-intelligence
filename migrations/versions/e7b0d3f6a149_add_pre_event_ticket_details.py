"""Retain latest pre-event ticket identities and check-in flags for color attendance."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

revision = "e7b0d3f6a149"
down_revision = "d6a9c2e5f038"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("pre_event_snapshots", sa.Column(
        "tickets_json", mysql.LONGTEXT().with_variant(sa.Text(), "sqlite"), nullable=True))


def downgrade():
    op.drop_column("pre_event_snapshots", "tickets_json")
