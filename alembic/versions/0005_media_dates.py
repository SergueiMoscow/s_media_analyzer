"""media_dates: дата съёмки (EXIF / имя файла / папка / вручную)

Revision ID: 0005_media_dates
Revises: 0004_places
Create Date: 2026-12-11

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op
from common.settings import settings

# revision identifiers, used by Alembic.
revision: str = '0005_media_dates'
down_revision: Union[str, None] = '0004_places'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _schema() -> str:
    """Схема analysis (под pytest мутирует в уникальную тестовую схему)."""
    return settings.ANALYSIS_SCHEMA


def upgrade() -> None:
    schema = _schema()
    op.create_table(
        'media_dates',
        sa.Column('file_id', sa.BigInteger(), primary_key=True),
        sa.Column('date_from', sa.Date(), nullable=False),
        sa.Column('date_to', sa.Date(), nullable=False),
        # Локальное время съёмки без часового пояса (как в EXIF), если известно.
        sa.Column('taken_at', sa.DateTime(timezone=False), nullable=True),
        sa.Column('precision', sa.String(), nullable=False),
        sa.Column('source', sa.String(), nullable=False),
        sa.Column(
            'updated_at',
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text('now()'),
        ),
        sa.ForeignKeyConstraint(
            ['file_id'],
            [f'{schema}.scanned_files.id'],
            ondelete='CASCADE',
            name='fk_media_dates_file',
        ),
        sa.CheckConstraint('date_to >= date_from', name='ck_media_dates_range'),
        sa.CheckConstraint(
            "precision IN ('datetime', 'day', 'month', 'year', 'years')",
            name='ck_media_dates_precision',
        ),
        sa.CheckConstraint(
            "source IN ('manual', 'exif', 'filename', 'folder')", name='ck_media_dates_source'
        ),
        schema=schema,
    )
    op.create_index('ix_media_dates_from', 'media_dates', ['date_from'], schema=schema)

    op.drop_constraint('ck_media_analysis_kind', 'media_analysis', schema=schema)
    op.create_check_constraint(
        'ck_media_analysis_kind',
        'media_analysis',
        "kind IN ('faces', 'geo', 'places', 'dates')",
        schema=schema,
    )


def downgrade() -> None:
    schema = _schema()
    op.execute(f"DELETE FROM {schema}.media_analysis WHERE kind = 'dates'")
    op.drop_constraint('ck_media_analysis_kind', 'media_analysis', schema=schema)
    op.create_check_constraint(
        'ck_media_analysis_kind',
        'media_analysis',
        "kind IN ('faces', 'geo', 'places')",
        schema=schema,
    )
    op.drop_index('ix_media_dates_from', table_name='media_dates', schema=schema)
    op.drop_table('media_dates', schema=schema)
