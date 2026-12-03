"""Password-gated public bus embarkation verification."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

revision = "d1e3f5a7b902"
down_revision = "c7d9e1f3a502"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("events", sa.Column("public_bus_password_hash", sa.String(512)))
    op.add_column("events", sa.Column("public_bus_access_version", sa.Integer(), nullable=False, server_default=sa.text("1")))
    with op.batch_alter_table("bus_embarkations") as batch:
        batch.add_column(sa.Column("verification_status", sa.String(16), nullable=False, server_default=sa.text("'pending'")))
        batch.add_column(sa.Column("verification_revision", sa.Integer(), nullable=False, server_default=sa.text("0")))
        batch.add_column(sa.Column("verified_at", sa.DateTime()))
        batch.create_check_constraint("ck_bus_embarkation_verification_status", "verification_status IN ('pending','verified','not_verified')")
    key = mysql.BIGINT(unsigned=True).with_variant(sa.Integer(), "sqlite")
    op.create_table(
        "bus_embarkation_verification_history",
        sa.Column("id", key, primary_key=True, autoincrement=True),
        sa.Column("embarkation_id", key, sa.ForeignKey("bus_embarkations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("previous_status", sa.String(16), nullable=False),
        sa.Column("new_status", sa.String(16), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("access_version", sa.Integer()),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_unicode_ci",
    )


def downgrade():
    op.drop_table("bus_embarkation_verification_history")
    with op.batch_alter_table("bus_embarkations") as batch:
        batch.drop_constraint("ck_bus_embarkation_verification_status", type_="check")
        batch.drop_column("verified_at")
        batch.drop_column("verification_revision")
        batch.drop_column("verification_status")
    with op.batch_alter_table("events") as batch:
        batch.drop_column("public_bus_access_version")
        batch.drop_column("public_bus_password_hash")
