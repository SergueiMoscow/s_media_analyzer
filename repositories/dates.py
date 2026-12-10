"""Дата съёмки файлов (media_dates, contracts/places.md §10)."""

from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from common.settings import settings
from db.models import MediaDate
from repositories.analysis import queue_tasks
from services.date_service import DateInfo


def _schema() -> str:
    return settings.ANALYSIS_SCHEMA


async def get_media_date(session: AsyncSession, file_id: int) -> MediaDate | None:
    return await session.get(MediaDate, file_id)


async def dates_by_files(session: AsyncSession, file_ids: list[int]) -> dict[int, MediaDate]:
    if not file_ids:
        return {}
    rows = await session.execute(select(MediaDate).where(MediaDate.file_id.in_(file_ids)))
    return {row.file_id: row for row in rows.scalars().all()}


async def _upsert(
    session: AsyncSession, file_id: int, info: DateInfo, source: str, keep_manual: bool
) -> None:
    keep = f"WHERE {_schema()}.media_dates.source <> 'manual'" if keep_manual else ''
    await session.execute(
        text(
            f"""
            INSERT INTO {_schema()}.media_dates
                (file_id, date_from, date_to, taken_at, precision, source)
            VALUES (:file_id, :date_from, :date_to, :taken_at, :precision, :source)
            ON CONFLICT (file_id) DO UPDATE SET
                date_from = EXCLUDED.date_from, date_to = EXCLUDED.date_to,
                taken_at = EXCLUDED.taken_at, precision = EXCLUDED.precision,
                source = EXCLUDED.source, updated_at = now()
            {keep}
            """
        ),
        {
            'file_id': file_id,
            'date_from': info.date_from,
            'date_to': info.date_to,
            'taken_at': info.taken_at,
            'precision': info.precision,
            'source': source,
        },
    )


async def set_auto_date(
    session: AsyncSession, file_id: int, resolved: tuple[DateInfo, str] | None
) -> None:
    """Авто-дата (ручная не перезаписывается); None — удалить авто-дату."""
    if resolved is None:
        await session.execute(
            delete(MediaDate).where(MediaDate.file_id == file_id, MediaDate.source != 'manual')
        )
        return
    info, source = resolved
    await _upsert(session, file_id, info, source, keep_manual=True)


async def has_manual_date(session: AsyncSession, file_id: int) -> bool:
    stmt = select(MediaDate.file_id).where(
        MediaDate.file_id == file_id, MediaDate.source == 'manual'
    )
    return await session.scalar(stmt) is not None


async def set_manual_dates(
    session: AsyncSession, file_ids: list[int], info: DateInfo | None
) -> None:
    """Ручная дата файлов; None — сброс на авторасчёт (задача dates)."""
    if info is None:
        await session.execute(
            delete(MediaDate).where(MediaDate.file_id.in_(file_ids), MediaDate.source == 'manual')
        )
        for file_id in file_ids:
            await queue_tasks(session, file_id, ['dates'])
        return
    for file_id in file_ids:
        await _upsert(session, file_id, info, 'manual', keep_manual=False)


async def requeue_all_dates(session: AsyncSession) -> int:
    """Задача dates всем фото/видео (первичное заполнение, смена правил)."""
    result = await session.execute(
        text(
            f"""
            INSERT INTO {_schema()}.media_analysis (file_id, kind)
            SELECT id, 'dates' FROM {_schema()}.scanned_files
            WHERE kind IN ('image', 'video') AND status = 'present'
            ON CONFLICT (file_id, kind) DO UPDATE SET status = 'pending', error = NULL
            """
        )
    )
    return result.rowcount
