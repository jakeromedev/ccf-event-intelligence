"""Keep optional carpool remarks across registration imports."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

revision = "b4e7a0c3d816"
down_revision = "a3d6f9b2c705"
branch_labels = None
depends_on = None


def upgrade():
    key = mysql.BIGINT(unsigned=True).with_variant(sa.Integer(), "sqlite")
    op.create_table(
        "participant_carpool_remarks",
        sa.Column("event_id", key, primary_key=True),
        sa.Column("attestation_participant_id", key, primary_key=True),
        sa.Column("remarks", sa.String(2000), nullable=False),
        sa.ForeignKeyConstraint(["event_id", "attestation_participant_id"],
                                ["attestation_participants.event_id", "attestation_participants.id"], ondelete="CASCADE"),
        mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_unicode_ci",
    )


def downgrade():
    op.drop_table("participant_carpool_remarks")
