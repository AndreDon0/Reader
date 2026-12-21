"""Persist device sign-ins and account reading preferences."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "5ea8d0b32bf1"
down_revision = "9b16c27e38f0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '4s'")
    op.add_column("user", sa.Column("reading_preferences", JSONB(), nullable=True))
    op.create_table(
        "reader_session",
        sa.Column("token_hash", sa.String(64), primary_key=True),
        sa.Column("id_user", sa.Uuid(), sa.ForeignKey("user.id_user", ondelete="CASCADE"), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_reader_session_id_user", "reader_session", ["id_user"])
    op.create_index("ix_reader_session_expires_at", "reader_session", ["expires_at"])


def downgrade() -> None:
    op.drop_table("reader_session")
    op.drop_column("user", "reading_preferences")
