"""Процессор даты съёмки (вид 'dates', contracts/places.md §10)."""

import asyncio
import logging
import os

from db.connector import AsyncSession
from repositories.analysis import complete_task, record_error
from repositories.dates import has_manual_date, set_auto_date
from repositories.scanned_files import full_path, get_by_id
from services.date_service import resolve_date, run_exiftool_dates

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3


async def process_dates_task(task) -> None:
    """Дата съёмки: EXIF → имя файла → папка (ручная дата не трогается)."""
    file_id = task.file_id
    task_id = task.id
    attempts = task.attempts or 0
    try:
        async with AsyncSession() as session:
            scanned = await get_by_id(session, file_id)
            if scanned is None:
                await complete_task(session, task_id, 'skipped', 'file not found in DB')
                return
            if await has_manual_date(session, file_id):
                await complete_task(session, task_id, 'done')
                return

            try:
                path = full_path(scanned.storage_id, scanned.folder_path, scanned.filename)
            except KeyError:
                path = None

            def load_exif():
                if path is None or not os.path.exists(path):
                    return None
                return run_exiftool_dates(path)

            resolved = await asyncio.to_thread(
                resolve_date, scanned.filename, scanned.folder_path, load_exif
            )
            await set_auto_date(session, file_id, resolved)
            await session.commit()
            await complete_task(session, task_id, 'done' if resolved else 'skipped')
    except Exception as exc:  # pylint: disable=broad-exception-caught
        logger.exception('dates task %s failed', task_id)
        async with AsyncSession() as session:
            if attempts >= MAX_ATTEMPTS:
                await complete_task(session, task_id, 'failed', str(exc))
            else:
                await record_error(session, task_id, str(exc))
