"""Процессор мест (вид 'places', contracts/places.md §4)."""

import logging

from db.connector import AsyncSession
from repositories.analysis import complete_task, get_media_geo, record_error
from repositories.places import gazetteer_is_empty, resolve_places, set_auto_places

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3


async def process_places_task(task) -> None:
    """Определяет места файла по media_geo и пишет auto-привязки."""
    file_id = task.file_id
    task_id = task.id
    attempts = task.attempts or 0
    try:
        async with AsyncSession() as session:
            geo = await get_media_geo(session, file_id)
            if geo is None:
                await complete_task(session, task_id, 'skipped', None)
                return
            if await gazetteer_is_empty(session):
                await complete_task(session, task_id, 'skipped', 'gazetteer empty')
                return
            place_ids = await resolve_places(session, geo.lat, geo.lon)
            await set_auto_places(session, file_id, place_ids)
            await session.commit()
            await complete_task(session, task_id, 'done')
    except Exception as exc:  # pylint: disable=broad-exception-caught
        logger.exception('places task %s failed', task_id)
        async with AsyncSession() as session:
            if attempts >= MAX_ATTEMPTS:
                await complete_task(session, task_id, 'failed', str(exc))
            else:
                await record_error(session, task_id, str(exc))
