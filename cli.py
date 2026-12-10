# flake8: noqa: T201
"""CLI: analyze, reconcile, cleanup-crops, recrop, places import|requeue, dates requeue."""
import argparse
import asyncio
import logging
import os
from uuid import UUID

from common.settings import settings
from db.connector import AsyncSession
from repositories.analysis import claim_tasks
from repositories.faces import get_faces_for_file
from repositories.scanned_files import list_files
from services.crops import cleanup_orphan_crops
from services.reconcile import reconcile_catalog
from services.scanner import file_kind, scan_folder
from worker.processors import faces as faces_proc
from worker.processors.faces import process_faces_task
from worker.processors.geo import process_geo_task
from worker.processors.dates import process_dates_task
from worker.processors.places import process_places_task

PROCESSORS = {
    'geo': process_geo_task,
    'places': process_places_task,
    'dates': process_dates_task,
    'faces': process_faces_task,
}


async def _drain_queue(kinds: list[str]) -> int:
    processed = 0
    while True:
        claimed = 0
        for kind in kinds:
            async with AsyncSession() as session:
                tasks = await claim_tasks(
                    session, kind, settings.WORKER_CONCURRENCY, settings.LOCK_TIMEOUT_SEC
                )
            for task in tasks:
                await PROCESSORS[kind](task)
                processed += 1
                claimed += 1
        if claimed == 0:
            break
    return processed


async def _analyze(args) -> None:
    settings.validate_paths()
    root = settings.scan_roots.get(str(args.storage))
    base = os.path.join(root, args.path)

    if args.dry_run:
        count = 0
        for _, _, filenames in os.walk(base):
            count += sum(1 for f in filenames if file_kind(f) != 'other')
        print(f'dry-run: файлов для анализа: {count}')
        return

    async with AsyncSession() as session:
        result = await scan_folder(
            session,
            args.storage,
            args.path,
            recursive=True,
            kinds=args.kinds,
            limit=args.limit,
        )
    print(
        f'зарегистрировано={result.registered} обновлено={result.updated} '
        f'отсутствуют={result.marked_missing} задач={result.queued}'
    )

    processed = await _drain_queue(args.kinds)
    print(f'обработано задач: {processed}')

    if 'faces' in args.kinds:
        async with AsyncSession() as session:
            files, _ = await list_files(session, has_faces=True, limit=100000)
            total_faces = 0
            for scanned in files:
                total_faces += len(await get_faces_for_file(session, scanned.id))
        print(f'лиц найдено: {total_faces}')


async def _reconcile(args) -> None:
    async with AsyncSession() as session:
        linked = await reconcile_catalog(session)
    print(f'связано с каталогом: {linked}')


async def _cleanup_crops(args) -> None:
    from sqlalchemy import select

    from db.models import Face

    async with AsyncSession() as session:
        result = await session.execute(
            select(Face.crop_path).where(Face.crop_path.is_not(None))
        )
        valid = {row[0] for row in result.all()}
    removed = cleanup_orphan_crops(valid)
    print(f'удалено осиротевших вырезок: {removed}')


async def _recrop(args) -> None:
    """Пересоздаёт вырезки лиц через исправленный make_crop_bytes."""
    from sqlalchemy import select

    from db.models import Face, ScannedFile
    from repositories.faces import set_face_crop_path
    from repositories.scanned_files import full_path
    from services.crops import make_crop_bytes, write_crop

    settings.validate_paths()

    async with AsyncSession() as session:
        if args.face_id is not None:
            face = await session.get(Face, args.face_id)
            faces = [face] if face is not None else []
        else:
            result = await session.execute(select(Face).order_by(Face.id))
            faces = list(result.scalars().all())

        recropped = 0
        failed = 0
        for face in faces:
            scanned = await session.get(ScannedFile, face.file_id)
            if scanned is None:
                failed += 1
                continue
            try:
                path = full_path(scanned.storage_id, scanned.folder_path, scanned.filename)
                data = await asyncio.to_thread(make_crop_bytes, path, face.bbox)
                rel_path = write_crop(face.id, data)
                await set_face_crop_path(session, face.id, rel_path)
                recropped += 1
            except Exception as exc:  # pylint: disable=broad-exception-caught
                logging.warning('recrop face %s: %s', face.id, exc)
                failed += 1

        await session.commit()

    print(f'пересоздано вырезок: {recropped}, ошибок: {failed}')


async def _places_requeue() -> int:
    from repositories.places import requeue_all_places

    async with AsyncSession() as session:
        queued = await requeue_all_places(session)
        await session.commit()
    return queued


async def _places(args) -> None:
    """Справочник мест: импорт (contracts/places.md §6) и пересчёт привязок."""
    if args.action == 'import':
        from db.connector import Session
        from services.places_import import import_gazetteer

        data_dir = args.dir or settings.PLACES_DATA_DIR
        if not data_dir:
            raise SystemExit('Укажите --dir или PLACES_DATA_DIR')
        with Session() as session:
            result = await asyncio.to_thread(import_gazetteer, session, data_dir)
            session.commit()
        print(
            f'страны={result.countries} регионы={result.regions} '
            f'города={result.cities} имена_ru={result.names}'
        )
        if args.no_requeue:
            return
    queued = await _places_requeue()
    print(f'поставлено задач places: {queued}')


async def _dates(args) -> None:  # pylint: disable=unused-argument
    """Пересчёт даты съёмки всех фото/видео (contracts/places.md §10)."""
    from repositories.dates import requeue_all_dates

    async with AsyncSession() as session:
        queued = await requeue_all_dates(session)
        await session.commit()
    print(f'поставлено задач dates: {queued}')


def main() -> None:
    parser = argparse.ArgumentParser(prog='s_media_analyzer')
    sub = parser.add_subparsers(dest='cmd', required=True)

    p = sub.add_parser('analyze')
    p.add_argument('--storage', required=True)
    p.add_argument('--path', default='')
    p.add_argument('--no-save-crops', action='store_true')
    p.add_argument('--limit', type=int, default=None)
    p.add_argument('--kinds', default='faces,geo,dates')
    p.add_argument('--dry-run', action='store_true')
    p.set_defaults(func=_analyze)

    p = sub.add_parser('reconcile')
    p.set_defaults(func=_reconcile)

    p = sub.add_parser('cleanup-crops')
    p.set_defaults(func=_cleanup_crops)

    p = sub.add_parser('recrop')
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument('--face-id', type=int, default=None)
    g.add_argument('--all', action='store_true')
    p.set_defaults(func=_recrop)

    p = sub.add_parser('places')
    p.add_argument('action', choices=['import', 'requeue'])
    p.add_argument('--dir', default=None, help='каталог файлов справочника (PLACES_DATA_DIR)')
    p.add_argument('--no-requeue', action='store_true', help='не ставить пересчёт после импорта')
    p.set_defaults(func=_places)

    p = sub.add_parser('dates')
    p.add_argument('action', choices=['requeue'])
    p.set_defaults(func=_dates)

    args = parser.parse_args()
    if args.cmd == 'analyze':
        args.storage = UUID(args.storage)
        args.path = args.path.strip('/')
        args.kinds = [k.strip() for k in args.kinds.split(',')]
        faces_proc.SAVE_CROPS = not args.no_save_crops

    logging.basicConfig(level=logging.INFO)
    asyncio.run(args.func(args))


if __name__ == '__main__':
    main()
