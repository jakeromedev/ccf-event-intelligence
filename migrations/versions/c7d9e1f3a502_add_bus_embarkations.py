"""Store event bus embarkation uploads and matched boarding records."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

revision = "c7d9e1f3a502"
down_revision = "f8c1e4a7b250"
branch_labels = None
depends_on = None


def upgrade():
    key = mysql.BIGINT(unsigned=True).with_variant(sa.Integer(), "sqlite")
    long_text = mysql.LONGTEXT().with_variant(sa.Text(), "sqlite")
    options = dict(mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_unicode_ci")
    op.create_table(
        "bus_embarkation_imports",
        sa.Column("id", key, primary_key=True, autoincrement=True),
        sa.Column("event_id", key, sa.ForeignKey("events.id", ondelete="CASCADE"), nullable=False),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("report_json", long_text, nullable=False),
        sa.Column("created_by_user_id", key, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        **options,
    )
    op.create_table(
        "bus_embarkations",
        sa.Column("id", key, primary_key=True, autoincrement=True),
        sa.Column("event_id", key, nullable=False),
        sa.Column("source_id", sa.String(100), nullable=False),
        sa.Column("attestation_participant_id", key, nullable=False),
        sa.Column("import_id", key, sa.ForeignKey("bus_embarkation_imports.id", ondelete="CASCADE"), nullable=False),
        sa.Column("embarkation_date", sa.Date(), nullable=False),
        sa.Column("bus_name", sa.String(255), nullable=False),
        sa.Column("checked_in_at", sa.DateTime()),
        sa.Column("source_data_json", long_text, nullable=False),
        sa.ForeignKeyConstraint(["event_id", "attestation_participant_id"],
                                ["attestation_participants.event_id", "attestation_participants.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("event_id", "source_id", name="uq_bus_embarkation_source"),
        **options,
    )


def downgrade():
    op.drop_table("bus_embarkations")
    op.drop_table("bus_embarkation_imports")
