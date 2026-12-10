"""Дата съёмки (contracts/places.md §10). Требуется БД с PostGIS (миграция places)."""

import asyncio
import uuid
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from api.app import app
from common.settings import settings
from db.connector import AsyncSession
from db.models import MediaAnalysis, MediaDate, ScannedFile
from repositories.analysis import claim_tasks
from repositories.dates import requeue_all_dates
from services.scanner import scan_folder
from worker.processors import dates as dates_processor

MINE = uuid.UUID('00000000-0000-0000-0000-00000000000a')
FOREIGN = uuid.UUID('00000000-0000-0000-0000-00000000000b')
SCOPE = {'storage_ids': str(MINE)}


@pytest.fixture
def client():
    return TestClient(app, headers={'X-API-Key': settings.API_KEY or ''})


@pytest.fixture
def no_exif(monkeypatch):
    calls = []

    def fake(path):
        calls.append(path)
        return None

    monkeypatch.setattr(dates_processor, 'run_exiftool_dates', fake)
    return calls


async def _process_dates():
    async with AsyncSession() as session:
        tasks = await claim_tasks(session, 'dates', 100, settings.LOCK_TIMEOUT_SEC)
    for task in tasks:
        await dates_processor.process_dates_task(task)
    return tasks


async def _date(file_id):
    async with AsyncSession() as session:
        return await session.get(MediaDate, file_id)


@pytest.fixture
async def files(apply_migrations):
    async with AsyncSession() as session:
        made = {}
        for key, storage, folder, name in (
            ('named', MINE, 'Фото', '20230501_123456.jpg'),
            ('folder', MINE, 'Фото/2019/07', 'DSC_1.jpg'),
            ('none', MINE, 'Фото', 'DSC_2.jpg'),
            ('foreign', FOREIGN, '', 'f.jpg'),
        ):
            scanned = ScannedFile(
                storage_id=storage,
                folder_path=folder,
                filename=name,
                kind='image',
                status='present',
                catalog_file_id=uuid.uuid4(),
            )
            session.add(scanned)
            await session.flush()
            made[key] = scanned
        queued = await requeue_all_dates(session)
        await session.commit()
    assert queued == 4
    return {key: (s.id, s.catalog_file_id) for key, s in made.items()}


async def test_dates_processor_sources(files, no_exif):
    await _process_dates()
    named = await _date(files['named'][0])
    assert (named.source, named.precision) == ('filename', 'datetime')
    folder = await _date(files['folder'][0])
    assert (folder.source, folder.date_from, folder.date_to) == (
        'folder',
        date(2019, 7, 1),
        date(2019, 7, 31),
    )
    assert await _date(files['none'][0]) is None
    async with AsyncSession() as session:
        status = await session.scalar(
            select(MediaAnalysis.status).where(
                MediaAnalysis.file_id == files['none'][0], MediaAnalysis.kind == 'dates'
            )
        )
    assert status == 'skipped'


@pytest.mark.usefixtures('apply_migrations')
async def test_scan_queues_dates(scan_dirs):
    storage_id, photos, _ = scan_dirs
    (photos / 'a.jpg').write_bytes(b'fake')
    (photos / 'b.mp4').write_bytes(b'fake')
    async with AsyncSession() as session:
        await scan_folder(session, storage_id)
        rows = await session.execute(
            select(MediaAnalysis.kind).where(MediaAnalysis.kind == 'dates')
        )
        assert len(rows.all()) == 2


@pytest.mark.usefixtures('apply_migrations')
def test_manual_date_and_reset(client, files, no_exif):
    asyncio.run(_process_dates())
    fid, catalog_id = files['named']
    body = {'catalog_file_ids': [str(catalog_id)], 'date': '2019-2021'}
    assert client.put('/scanned-files/dates', params=SCOPE, json=body).json() == {
        'updated': 1,
        'skipped': 0,
    }
    manual = asyncio.run(_date(fid))
    assert (manual.source, manual.precision, manual.taken_at) == ('manual', 'years', None)

    # Авторасчёт ручную дату не трогает.
    client.post(f'/scanned-files/{fid}/rescan', json={'kinds': ['dates']})
    asyncio.run(_process_dates())
    assert asyncio.run(_date(fid)).source == 'manual'

    annotations = client.post(
        '/scanned-files/annotations', params=SCOPE, json={'scanned_file_ids': [fid]}
    ).json()['items'][0]
    assert annotations['date'] == {
        'date_from': '2019-01-01',
        'date_to': '2021-12-31',
        'taken_at': None,
        'precision': 'years',
        'source': 'manual',
    }

    reset = {'scanned_file_ids': [fid], 'date': None}
    assert client.put('/scanned-files/dates', json=reset).status_code == 200
    asyncio.run(_process_dates())
    assert asyncio.run(_date(fid)).source == 'filename'


@pytest.mark.usefixtures('apply_migrations')
def test_manual_date_validation_and_scope(client, files):
    fid = files['named'][0]
    for bad in ('2025-13', '01.07.2025', '2021-2019'):
        body = {'scanned_file_ids': [fid], 'date': bad}
        assert client.put('/scanned-files/dates', json=body).status_code == 400, bad
    # Поле date обязательно (явный null для сброса).
    assert client.put('/scanned-files/dates', json={'scanned_file_ids': [fid]}).status_code == 400
    foreign = {'scanned_file_ids': [files['foreign'][0]], 'date': '2020'}
    assert client.put('/scanned-files/dates', params=SCOPE, json=foreign).status_code == 404
    by_path = {
        'storage_id': str(MINE),
        'folder_path': '/Фото/',
        'filenames': ['DSC_2.jpg', 'x.jpg'],
        'date': '2020-05',
    }
    assert client.put('/scanned-files/dates', params=SCOPE, json=by_path).json() == {
        'updated': 1,
        'skipped': 1,
    }
