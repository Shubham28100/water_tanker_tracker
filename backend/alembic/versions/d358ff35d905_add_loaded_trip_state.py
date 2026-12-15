"""add_loaded_trip_state

Revision ID: d358ff35d905
Revises: 4a9d67ef3360
Create Date: 2026-12-15 10:53:47.691009

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd358ff35d905'
down_revision: Union[str, Sequence[str], None] = '4a9d67ef3360'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE fleet.trip_state_status ADD VALUE IF NOT EXISTS 'LOADED'")


def downgrade() -> None:
    """Downgrade schema."""
    # PostgreSQL does not support dropping individual enum values in place.
    pass
