"""index latest chapter release per book and book cover

Revision ID: 7fc4b265e3fd
Revises: 74a8285c913a
Create Date: 2026-11-11 19:51:20.248571

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '7fc4b265e3fd'
down_revision: Union[str, Sequence[str], None] = '74a8285c913a'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
