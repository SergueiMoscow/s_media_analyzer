"""Общие зависимости FastAPI."""
import hmac
from uuid import UUID

from fastapi import Header, Query

from common.exceptions import BadRequest, NotAllowed, NotFound
from common.settings import settings
from db.connector import AsyncSession
from db.models import ScannedFile
from repositories.scanned_files import get_by_catalog_id, get_by_id
from repositories.scope import Scope, scanned_in_scope


async def get_session():
    """Асинхронная сессия БД (схема analysis)."""
    async with AsyncSession() as session:
        yield session


async def require_api_key(x_api_key: str | None = Header(default=None)) -> None:
    """Проверяет заголовок X-API-Key (если API_KEY задан в настройках).

    Сравнение через ``hmac.compare_digest`` — устойчиво к тайминг-атаке.
    """
    if settings.API_KEY and (
        x_api_key is None or not hmac.compare_digest(x_api_key, settings.API_KEY)
    ):
        raise NotAllowed(error_code='invalid_key', error_message='Invalid API key')


async def get_scanned_file_or_404(session, file_id: int) -> ScannedFile:
    scanned = await get_by_id(session, file_id)
    if scanned is None:
        raise NotFound(error_code='not_found', error_message='File not found')
    return scanned


async def get_scanned_by_catalog_or_404(session, catalog_file_id: UUID) -> ScannedFile:
    scanned = await get_by_catalog_id(session, catalog_file_id)
    if scanned is None:
        raise NotFound(error_code='not_found', error_message='Catalog file not linked')
    return scanned


async def get_scope(storage_ids: str | None = Query(default=None)) -> Scope:
    """Область по хранилищам: `storage_ids=<uuid>,<uuid>`.

    Параметра нет — без фильтра (None). Параметр есть, но пустой — пустая область
    (ничего не видно). Невалидный uuid — 400.
    """
    if storage_ids is None:
        return None
    scope = []
    for raw in storage_ids.split(','):
        raw = raw.strip()
        if not raw:
            continue
        try:
            scope.append(UUID(raw))
        except ValueError:
            raise BadRequest(
                error_code='incorrect_data', error_message=f'invalid storage_ids: {raw}'
            ) from None
    return scope


async def get_scanned_in_scope_or_404(session, file_id: int, scope: Scope) -> ScannedFile:
    scanned = await get_by_id(session, file_id)
    if not scanned_in_scope(scanned, scope):
        raise NotFound(error_code='not_found', error_message='File not found')
    return scanned


async def get_scanned_by_catalog_in_scope_or_404(
    session, catalog_file_id: UUID, scope: Scope
) -> ScannedFile:
    scanned = await get_by_catalog_id(session, catalog_file_id)
    if not scanned_in_scope(scanned, scope):
        raise NotFound(error_code='not_found', error_message='Catalog file not linked')
    return scanned
