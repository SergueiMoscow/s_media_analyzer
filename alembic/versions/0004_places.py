"""places: справочник мест (страна/регион/город) и привязка файлов к местам

Revision ID: 0004_places
Revises: 0003_person_ref_embedding_source
Create Date: 2026-12-10

Требует расширений PostGIS и pg_trgm. На проде их заранее создаёт суперпользователь
(``docs/db-role.sql``); здесь ``CREATE EXTENSION IF NOT EXISTS`` — как для pgvector
в 0001 (для dev/тестов под суперпользователем).
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op
from common.settings import settings

# revision identifiers, used by Alembic.
revision: str = '0004_places'
down_revision: Union[str, None] = '0003_person_ref_embedding_source'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

EXTENSIONS = ('postgis', 'pg_trgm')


def _schema() -> str:
    """Схема analysis (под pytest мутирует в уникальную тестовую схему)."""
    return settings.ANALYSIS_SCHEMA


def _ensure_extensions() -> None:
    """Создаёт расширения (autocommit) или падает с понятной ошибкой."""
    bind = op.get_bind()
    engine = getattr(bind, 'engine', None)
    if engine is not None:
        with engine.connect().execution_options(isolation_level='AUTOCOMMIT') as conn:
            for ext in EXTENSIONS:
                try:
                    conn.execute(sa.text(f'CREATE EXTENSION IF NOT EXISTS {ext}'))
                except sa.exc.DBAPIError:
                    pass  # нет прав — проверка ниже даст понятную ошибку
    installed = {
        row[0]
        for row in bind.execute(
            sa.text('SELECT extname FROM pg_extension WHERE extname = ANY(:names)'),
            {'names': list(EXTENSIONS)},
        )
    }
    missing = [ext for ext in EXTENSIONS if ext not in installed]
    if missing:
        raise RuntimeError(
            f'Не установлены расширения PostgreSQL: {", ".join(missing)}. '
            f'Выполните docs/db-role.sql суперпользователем.'
        )


def upgrade() -> None:
    _ensure_extensions()
    schema = _schema()

    op.create_table(
        'places',
        sa.Column('id', sa.BigInteger(), primary_key=True),
        sa.Column('level', sa.String(), nullable=False),
        sa.Column('parent_id', sa.BigInteger(), nullable=True),
        sa.Column('country_id', sa.BigInteger(), nullable=True),
        sa.Column('name_ru', sa.String(), nullable=True),
        sa.Column('name_en', sa.String(), nullable=False),
        sa.Column('country_code', sa.String(), nullable=False),
        sa.Column('source', sa.String(), nullable=False),
        sa.Column('external_id', sa.String(), nullable=False),
        sa.Column('geonames_id', sa.BigInteger(), nullable=True),
        sa.Column('population', sa.BigInteger(), nullable=True),
        sa.CheckConstraint("level IN ('country', 'region', 'city')", name='ck_places_level'),
        sa.CheckConstraint("source IN ('naturalearth', 'geonames')", name='ck_places_source'),
        sa.ForeignKeyConstraint(
            ['parent_id'],
            [f'{schema}.places.id'],
            ondelete='CASCADE',
            name='fk_places_parent',
        ),
        sa.ForeignKeyConstraint(
            ['country_id'],
            [f'{schema}.places.id'],
            ondelete='CASCADE',
            name='fk_places_country',
        ),
        sa.UniqueConstraint('source', 'external_id', name='uq_places_source_external'),
        schema=schema,
    )
    # Геометрия — типы PostGIS (search_path миграций содержит public).
    op.execute(f'ALTER TABLE {schema}.places ADD COLUMN geom geometry(MultiPolygon, 4326)')
    op.execute(f'ALTER TABLE {schema}.places ADD COLUMN point geometry(Point, 4326)')
    op.execute(f'CREATE INDEX ix_places_geom ON {schema}.places USING gist (geom)')
    op.execute(f'CREATE INDEX ix_places_point ON {schema}.places USING gist (point)')
    op.execute(
        f'CREATE INDEX ix_places_name_ru_trgm ON {schema}.places '
        f'USING gin (lower(name_ru) gin_trgm_ops)'
    )
    op.execute(
        f'CREATE INDEX ix_places_name_en_trgm ON {schema}.places '
        f'USING gin (lower(name_en) gin_trgm_ops)'
    )
    op.create_index('ix_places_level_country', 'places', ['level', 'country_id'], schema=schema)
    op.create_index('ix_places_parent', 'places', ['parent_id'], schema=schema)

    op.create_table(
        'media_places',
        sa.Column('file_id', sa.BigInteger(), nullable=False),
        sa.Column('place_id', sa.BigInteger(), nullable=False),
        sa.Column('source', sa.String(), nullable=False),
        sa.Column(
            'created_at',
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text('now()'),
        ),
        sa.PrimaryKeyConstraint('file_id', 'place_id', name='pk_media_places'),
        sa.CheckConstraint("source IN ('auto', 'manual')", name='ck_media_places_source'),
        sa.ForeignKeyConstraint(
            ['file_id'],
            [f'{schema}.scanned_files.id'],
            ondelete='CASCADE',
            name='fk_media_places_file',
        ),
        sa.ForeignKeyConstraint(
            ['place_id'],
            [f'{schema}.places.id'],
            ondelete='CASCADE',
            name='fk_media_places_place',
        ),
        schema=schema,
    )
    op.create_index('ix_media_places_place', 'media_places', ['place_id'], schema=schema)

    op.drop_constraint('ck_media_analysis_kind', 'media_analysis', schema=schema)
    op.create_check_constraint(
        'ck_media_analysis_kind',
        'media_analysis',
        "kind IN ('faces', 'geo', 'places')",
        schema=schema,
    )


def downgrade() -> None:
    schema = _schema()
    op.execute(f"DELETE FROM {schema}.media_analysis WHERE kind = 'places'")
    op.drop_constraint('ck_media_analysis_kind', 'media_analysis', schema=schema)
    op.create_check_constraint(
        'ck_media_analysis_kind',
        'media_analysis',
        "kind IN ('faces', 'geo')",
        schema=schema,
    )
    op.drop_index('ix_media_places_place', table_name='media_places', schema=schema)
    op.drop_table('media_places', schema=schema)
    op.drop_table('places', schema=schema)
