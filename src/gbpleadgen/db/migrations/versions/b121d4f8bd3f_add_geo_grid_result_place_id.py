"""add geo_grid_results.place_id

Revision ID: b121d4f8bd3f
Revises: d4e8645f725e
Create Date: 2026-07-02 12:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'b121d4f8bd3f'
down_revision = 'd4e8645f725e'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('geo_grid_results', sa.Column('place_id', sa.String(length=255), nullable=True))
    op.create_index(
        'ix_geo_grid_results_scan_place_id', 'geo_grid_results', ['geo_grid_scan_id', 'place_id'], unique=False
    )


def downgrade() -> None:
    op.drop_index('ix_geo_grid_results_scan_place_id', table_name='geo_grid_results')
    op.drop_column('geo_grid_results', 'place_id')
