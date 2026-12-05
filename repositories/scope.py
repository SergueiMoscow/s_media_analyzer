"""Область видимости по хранилищам (shared-users, contracts/shared-users.md §5.1).

`Scope` — список `storage_id`, которые видит пользователь, или `None` (без фильтра).
Пустой список — пользователь не видит ничего.
"""
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from db.models import Face, ScannedFile

Scope = list[UUID] | None


def files_in_scope(scope: list[UUID]):
    """Подзапрос id файлов области."""
    return select(ScannedFile.id).where(ScannedFile.storage_id.in_(scope))


def face_in_scope_condition(scope: list[UUID]):
    """Условие на Face: лицо на файле из области."""
    return Face.file_id.in_(files_in_scope(scope))


def scanned_in_scope(scanned: ScannedFile | None, scope: Scope) -> bool:
    if scanned is None:
        return False
    return scope is None or scanned.storage_id in scope


async def cluster_in_scope(session: AsyncSession, cluster_id: int, scope: Scope) -> bool:
    """В кластере есть хотя бы одно лицо области (без фильтра — всегда True)."""
    if scope is None:
        return True
    stmt = (
        select(Face.id)
        .where(Face.cluster_id == cluster_id, face_in_scope_condition(scope))
        .limit(1)
    )
    return await session.scalar(stmt) is not None


async def person_in_scope(session: AsyncSession, person_id: UUID, scope: Scope) -> bool:
    """У человека есть хотя бы одно (не rejected) лицо области."""
    if scope is None:
        return True
    stmt = (
        select(Face.id)
        .where(
            Face.person_id == person_id,
            Face.status != 'rejected',
            face_in_scope_condition(scope),
        )
        .limit(1)
    )
    return await session.scalar(stmt) is not None


async def face_in_scope(session: AsyncSession, face: Face | None, scope: Scope) -> bool:
    if face is None:
        return False
    if scope is None:
        return True
    storage_id = await session.scalar(
        select(ScannedFile.storage_id).where(ScannedFile.id == face.file_id)
    )
    return storage_id in scope
