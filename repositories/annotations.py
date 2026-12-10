"""Батч-аннотации файлов (места + лица) для карточек каталога/хранилища."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from db.models import Face, MediaPlace, Place, ScannedFile
from repositories.places import LEVELS


async def get_file_annotations(session: AsyncSession, file_ids: list[int]) -> list[dict]:
    """По каждому файлу: scanned_file, места [(Place, source)] и лица [Face] (без rejected)."""
    if not file_ids:
        return []
    files = (
        (await session.execute(select(ScannedFile).where(ScannedFile.id.in_(file_ids))))
        .scalars()
        .all()
    )

    place_rows = (
        await session.execute(
            select(MediaPlace.file_id, Place, MediaPlace.source)
            .join(Place, Place.id == MediaPlace.place_id)
            .where(MediaPlace.file_id.in_(file_ids))
        )
    ).all()
    order = {level: idx for idx, level in enumerate(LEVELS)}
    places_by_file: dict[int, list[tuple[Place, str]]] = {}
    for file_id, place, source in place_rows:
        places_by_file.setdefault(file_id, []).append((place, source))
    for items in places_by_file.values():
        items.sort(key=lambda ps: order.get(ps[0].level, len(LEVELS)))

    faces = (
        (
            await session.execute(
                select(Face)
                .where(Face.file_id.in_(file_ids), Face.status != 'rejected')
                .order_by(Face.file_id, Face.id)
            )
        )
        .scalars()
        .all()
    )
    faces_by_file: dict[int, list[Face]] = {}
    for face in faces:
        faces_by_file.setdefault(face.file_id, []).append(face)

    return [
        {
            'scanned_file': scanned,
            'places': places_by_file.get(scanned.id, []),
            'faces': faces_by_file.get(scanned.id, []),
        }
        for scanned in sorted(files, key=lambda s: s.id)
    ]
