"""person_ref_embeddings: источник эталонного эмбеддинга (лицо / кластер)

Revision ID: 0003_person_ref_embedding_source
Revises: 0002_face_cluster_rejections
Create Date: 2026-11-27

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from common.settings import settings

# revision identifiers, used by Alembic.
revision: str = '0003_person_ref_embedding_source'
down_revision: Union[str, None] = '0002_face_cluster_rejections'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _schema() -> str:
    """Схема analysis (под pytest мутирует в уникальную тестовую схему)."""
    return settings.ANALYSIS_SCHEMA


def upgrade() -> None:
    op.add_column(
        'person_ref_embeddings',
        sa.Column('source_cluster_id', sa.BigInteger(), nullable=True),
        schema=_schema(),
    )
    op.add_column(
        'person_ref_embeddings',
        sa.Column('source_face_id', sa.BigInteger(), nullable=True),
        schema=_schema(),
    )
    op.create_foreign_key(
        'fk_person_ref_embeddings_source_cluster',
        'person_ref_embeddings',
        'face_clusters',
        ['source_cluster_id'],
        ['id'],
        source_schema=_schema(),
        referent_schema=_schema(),
        ondelete='SET NULL',
    )
    op.create_foreign_key(
        'fk_person_ref_embeddings_source_face',
        'person_ref_embeddings',
        'faces',
        ['source_face_id'],
        ['id'],
        source_schema=_schema(),
        referent_schema=_schema(),
        ondelete='CASCADE',
    )
    op.create_index(
        'uq_person_ref_embeddings_source_face',
        'person_ref_embeddings',
        ['source_face_id'],
        schema=_schema(),
        unique=True,
        postgresql_where=sa.text('source_face_id IS NOT NULL'),
    )
    op.create_index(
        'uq_person_ref_embeddings_source_cluster',
        'person_ref_embeddings',
        ['source_cluster_id'],
        schema=_schema(),
        unique=True,
        postgresql_where=sa.text('source_cluster_id IS NOT NULL'),
    )


def downgrade() -> None:
    op.drop_index(
        'uq_person_ref_embeddings_source_cluster',
        table_name='person_ref_embeddings',
        schema=_schema(),
    )
    op.drop_index(
        'uq_person_ref_embeddings_source_face',
        table_name='person_ref_embeddings',
        schema=_schema(),
    )
    op.drop_constraint(
        'fk_person_ref_embeddings_source_cluster',
        'person_ref_embeddings',
        type_='foreignkey',
        schema=_schema(),
    )
    op.drop_constraint(
        'fk_person_ref_embeddings_source_face',
        'person_ref_embeddings',
        type_='foreignkey',
        schema=_schema(),
    )
    op.drop_column('person_ref_embeddings', 'source_face_id', schema=_schema())
    op.drop_column('person_ref_embeddings', 'source_cluster_id', schema=_schema())
