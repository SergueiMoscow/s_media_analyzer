"""Интеграционные тесты: ручное имя лица, переименование кластера, sync (требуется БД)."""
import uuid

import pytest
from PIL import Image
from sqlalchemy import select

from common.settings import settings
from db.connector import AsyncSession
from db.models import PersonRefEmbedding
from repositories.analysis import claim_tasks
from repositories.faces import (
    create_cluster,
    get_cluster,
    get_face_by_id,
    get_faces_for_file,
    get_person_candidates,
)
from services.model import Detection
from services.scanner import scan_folder
from worker.processors import faces as faces_processor

EMBEDDING_ONE = [1.0] + [0.0] * 511


async def _make_cluster_with_faces(session, n=1):
    """Создаёт кластер с n auto-лицами (person_id=None); возвращает (cluster_id, face_ids)."""
    from db.models import Face, FaceCluster, ScannedFile

    scanned = ScannedFile(
        storage_id=uuid.uuid4(), folder_path='', filename='a.jpg', kind='image', status='present'
    )
    session.add(scanned)
    await session.flush()
    cluster = FaceCluster(centroid=EMBEDDING_ONE, size=n)
    session.add(cluster)
    await session.flush()
    face_ids = []
    for _ in range(n):
        face = Face(
            file_id=scanned.id,
            bbox_x=0.1,
            bbox_y=0.1,
            bbox_w=0.5,
            bbox_h=0.5,
            embedding=EMBEDDING_ONE,
            det_score=0.9,
            model_name='test',
            analyzer_version=1,
            cluster_id=cluster.id,
            person_id=None,
            status='auto',
        )
        session.add(face)
        await session.flush()
        face_ids.append(face.id)
    await session.commit()
    return cluster.id, face_ids


async def _refs(session, **filters):
    stmt = select(PersonRefEmbedding)
    for key, value in filters.items():
        stmt = stmt.where(getattr(PersonRefEmbedding, key) == value)
    return list((await session.execute(stmt)).scalars().all())


@pytest.mark.usefixtures('apply_migrations')
async def test_patch_face_names_creates_face_ref_once():
    import httpx

    from api.app import app

    person_id = uuid.uuid4()
    async with AsyncSession() as session:
        _, face_ids = await _make_cluster_with_faces(session, n=1)
    face_id = face_ids[0]

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url='http://test') as client:
        headers = {'X-API-Key': settings.API_KEY}

        resp = await client.patch(
            f'/faces/{face_id}', json={'person_id': str(person_id), 'name': 'Аня'}, headers=headers
        )
        assert resp.status_code == 200
        assert resp.json()['face']['status'] == 'confirmed'

        # повторный PATCH не дублирует эталон лица
        resp = await client.patch(
            f'/faces/{face_id}', json={'person_id': str(person_id)}, headers=headers
        )
        assert resp.status_code == 200

    async with AsyncSession() as session:
        rows = await _refs(session, source_face_id=face_id)
        assert len(rows) == 1
        assert rows[0].person_id == person_id


@pytest.mark.usefixtures('apply_migrations')
async def test_patch_face_name_without_name_no_fk_error():
    import httpx

    from api.app import app

    person_id = uuid.uuid4()  # новый человек без имени
    async with AsyncSession() as session:
        _, face_ids = await _make_cluster_with_faces(session, n=1)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url='http://test') as client:
        headers = {'X-API-Key': settings.API_KEY}
        resp = await client.patch(
            f'/faces/{face_ids[0]}', json={'person_id': str(person_id)}, headers=headers
        )
        assert resp.status_code == 200
        assert resp.json()['face']['person_id'] == str(person_id)


@pytest.mark.usefixtures('apply_migrations')
async def test_patch_face_unassign_and_reject_remove_ref():
    import httpx

    from api.app import app

    person_id = uuid.uuid4()
    async with AsyncSession() as session:
        _, face_ids = await _make_cluster_with_faces(session, n=1)
    face_id = face_ids[0]

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url='http://test') as client:
        headers = {'X-API-Key': settings.API_KEY}

        resp = await client.patch(
            f'/faces/{face_id}', json={'person_id': str(person_id), 'name': 'Аня'}, headers=headers
        )
        assert resp.status_code == 200

        # unassign → статус auto, эталона нет
        resp = await client.patch(f'/faces/{face_id}', json={'unassign': True}, headers=headers)
        assert resp.status_code == 200
        assert resp.json()['face']['status'] == 'auto'

    async with AsyncSession() as session:
        assert await _refs(session, source_face_id=face_id) == []

    async with httpx.AsyncClient(transport=transport, base_url='http://test') as client:
        headers = {'X-API-Key': settings.API_KEY}
        resp = await client.patch(
            f'/faces/{face_id}', json={'person_id': str(person_id)}, headers=headers
        )
        assert resp.status_code == 200

        # rejected → эталона нет
        resp = await client.patch(
            f'/faces/{face_id}', json={'status': 'rejected'}, headers=headers
        )
        assert resp.status_code == 200
        assert resp.json()['face']['status'] == 'rejected'

    async with AsyncSession() as session:
        assert await _refs(session, source_face_id=face_id) == []


@pytest.mark.usefixtures('apply_migrations')
async def test_rescan_keeps_confirmed_named_face(scan_dirs, monkeypatch):
    import httpx

    from api.app import app
    from repositories.analysis import queue_tasks

    storage_id, photos, _ = scan_dirs
    Image.new('RGB', (100, 100), (255, 0, 0)).save(photos / 'p.jpg', 'JPEG')
    monkeypatch.setattr(
        faces_processor,
        'detect_and_embed',
        lambda bgr, det_score_min: [
            Detection(bbox=(10.0, 10.0, 60.0, 60.0), det_score=0.9, embedding=EMBEDDING_ONE)
        ],
    )

    async with AsyncSession() as session:
        await scan_folder(session, storage_id)
        tasks = await claim_tasks(session, 'faces', 10, settings.LOCK_TIMEOUT_SEC)
        file_id = tasks[0].file_id
    await faces_processor.process_faces_task(tasks[0])

    async with AsyncSession() as session:
        face_id = (await get_faces_for_file(session, file_id))[0].id

    person_id = uuid.uuid4()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url='http://test') as client:
        headers = {'X-API-Key': settings.API_KEY}
        resp = await client.patch(
            f'/faces/{face_id}', json={'person_id': str(person_id), 'name': 'Аня'}, headers=headers
        )
        assert resp.status_code == 200
        assert resp.json()['face']['status'] == 'confirmed'

    # пересканирование: confirmed-лицо с именем сохраняется
    async with AsyncSession() as session:
        await queue_tasks(session, file_id, ['faces'])
        tasks = await claim_tasks(session, 'faces', 10, settings.LOCK_TIMEOUT_SEC)
    await faces_processor.process_faces_task(tasks[0])

    async with AsyncSession() as session:
        faces = await get_faces_for_file(session, file_id, include_rejected=True)
        assert len(faces) == 1
        assert faces[0].status == 'confirmed'
        assert faces[0].person_id == person_id


@pytest.mark.usefixtures('apply_migrations')
async def test_candidates_for_person_named_only_by_face():
    import httpx

    from api.app import app

    person_id = uuid.uuid4()
    async with AsyncSession() as session:
        _, face_ids = await _make_cluster_with_faces(session, n=1)
        other_cluster = await create_cluster(session, EMBEDDING_ONE)
        await session.commit()

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url='http://test') as client:
        headers = {'X-API-Key': settings.API_KEY}
        resp = await client.patch(
            f'/faces/{face_ids[0]}', json={'person_id': str(person_id)}, headers=headers
        )
        assert resp.status_code == 200

    async with AsyncSession() as session:
        items, total = await get_person_candidates(session, person_id, limit=20)
        assert total == 1
        assert items[0]['cluster_id'] == other_cluster


@pytest.mark.usefixtures('apply_migrations')
async def test_assign_cluster_reassigns():
    import httpx

    from api.app import app

    p1 = uuid.uuid4()
    p2 = uuid.uuid4()
    async with AsyncSession() as session:
        cluster_id, face_ids = await _make_cluster_with_faces(session, n=2)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url='http://test') as client:
        headers = {'X-API-Key': settings.API_KEY}

        resp = await client.post(
            f'/clusters/{cluster_id}/assign',
            json={'person_id': str(p1), 'name': 'Папа'},
            headers=headers,
        )
        assert resp.status_code == 200

        resp = await client.post(
            f'/clusters/{cluster_id}/assign',
            json={'person_id': str(p2), 'name': 'Мама'},
            headers=headers,
        )
        assert resp.status_code == 200  # переименование, не 409

    async with AsyncSession() as session:
        cluster = await get_cluster(session, cluster_id)
        assert cluster.person_id == p2
        for face_id in face_ids:
            assert (await get_face_by_id(session, face_id)).person_id == p2

        cluster_refs = await _refs(session, source_cluster_id=cluster_id)
        assert len(cluster_refs) == 1
        assert cluster_refs[0].person_id == p2
        # у старого человека не осталось эталона этого кластера
        assert await _refs(session, source_cluster_id=cluster_id, person_id=p1) == []

    # повторный assign тем же человеком не создаёт дубль эталона кластера
    async with httpx.AsyncClient(transport=transport, base_url='http://test') as client:
        headers = {'X-API-Key': settings.API_KEY}
        resp = await client.post(
            f'/clusters/{cluster_id}/assign',
            json={'person_id': str(p2), 'name': 'Мама'},
            headers=headers,
        )
        assert resp.status_code == 200

    async with AsyncSession() as session:
        assert len(await _refs(session, source_cluster_id=cluster_id)) == 1


@pytest.mark.usefixtures('apply_migrations')
async def test_assign_moves_face_refs_to_new_person():
    import httpx

    from api.app import app

    p1 = uuid.uuid4()
    p2 = uuid.uuid4()
    async with AsyncSession() as session:
        cluster_id, face_ids = await _make_cluster_with_faces(session, n=1)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url='http://test') as client:
        headers = {'X-API-Key': settings.API_KEY}

        # назвать лицо → эталон лица (source_face_id) у p1
        resp = await client.patch(
            f'/faces/{face_ids[0]}', json={'person_id': str(p1), 'name': 'Аня'}, headers=headers
        )
        assert resp.status_code == 200

        # переназначить кластер на p2 → эталон лица переходит на p2
        resp = await client.post(
            f'/clusters/{cluster_id}/assign',
            json={'person_id': str(p2), 'name': 'Мама'},
            headers=headers,
        )
        assert resp.status_code == 200

    async with AsyncSession() as session:
        face_refs = await _refs(session, source_face_id=face_ids[0])
        assert len(face_refs) == 1
        assert face_refs[0].person_id == p2


@pytest.mark.usefixtures('apply_migrations')
async def test_persons_sync_full_preserves_local_refs():
    import httpx

    from api.app import app

    person_id = uuid.uuid4()
    async with AsyncSession() as session:
        cluster_id, face_ids = await _make_cluster_with_faces(session, n=1)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url='http://test') as client:
        headers = {'X-API-Key': settings.API_KEY}

        resp = await client.patch(
            f'/faces/{face_ids[0]}',
            json={'person_id': str(person_id), 'name': 'Аня'},
            headers=headers,
        )
        assert resp.status_code == 200
        resp = await client.post(
            f'/clusters/{cluster_id}/assign',
            json={'person_id': str(person_id), 'name': 'Аня'},
            headers=headers,
        )
        assert resp.status_code == 200

        resp = await client.put(
            '/persons/sync',
            json={
                'persons': [
                    {'person_id': str(person_id), 'name': 'Аня', 'embeddings': []},
                ],
                'full': True,
            },
            headers=headers,
        )
        assert resp.status_code == 200

    async with AsyncSession() as session:
        # локальные эталоны от лица и кластера не стёрты полной синхронизацией
        assert len(await _refs(session, source_face_id=face_ids[0])) == 1
        assert len(await _refs(session, source_cluster_id=cluster_id)) == 1
