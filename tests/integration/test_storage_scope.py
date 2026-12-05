"""shared-users: фильтр `storage_ids` (contracts/shared-users.md §5.1)."""
import uuid

import pytest
from fastapi.testclient import TestClient

from api.app import app
from common.settings import settings
from db.connector import AsyncSession
from db.models import Face, FaceCluster, MediaGeo, ScannedFile
from repositories.persons import upsert_person_name

EMBEDDING_ONE = [1.0] + [0.0] * 511

MINE = uuid.UUID('00000000-0000-0000-0000-00000000000a')
FOREIGN = uuid.UUID('00000000-0000-0000-0000-00000000000b')
PERSON = uuid.UUID('11111111-1111-1111-1111-111111111111')


async def _scanned(session, storage_id, filename, catalog_file_id=None):
    scanned = ScannedFile(
        storage_id=storage_id,
        folder_path='',
        filename=filename,
        kind='image',
        status='present',
        catalog_file_id=catalog_file_id,
    )
    session.add(scanned)
    await session.flush()
    return scanned


async def _face(session, scanned, cluster, person_id=None, det_score=0.9):
    face = Face(
        file_id=scanned.id,
        bbox_x=0.1,
        bbox_y=0.1,
        bbox_w=0.5,
        bbox_h=0.5,
        embedding=EMBEDDING_ONE,
        det_score=det_score,
        model_name='test',
        analyzer_version=1,
        cluster_id=cluster.id,
        person_id=person_id,
        status='auto',
    )
    session.add(face)
    await session.flush()
    return face


@pytest.fixture
async def world():
    """Кластер A: 1 лицо в MINE + 2 в FOREIGN (человек PERSON). Кластер B: только FOREIGN."""
    async with AsyncSession() as session:
        await upsert_person_name(session, PERSON, 'Отец')
        mine = await _scanned(session, MINE, 'mine.jpg', catalog_file_id=uuid.uuid4())
        foreign1 = await _scanned(session, FOREIGN, 'f1.jpg')
        foreign2 = await _scanned(session, FOREIGN, 'f2.jpg')
        cluster_a = FaceCluster(centroid=EMBEDDING_ONE, size=3, person_id=PERSON)
        cluster_b = FaceCluster(centroid=EMBEDDING_ONE, size=5)
        session.add_all([cluster_a, cluster_b])
        await session.flush()
        face_mine = await _face(session, mine, cluster_a, PERSON, det_score=0.5)
        face_f1 = await _face(session, foreign1, cluster_a, PERSON, det_score=0.99)
        await _face(session, foreign2, cluster_a, PERSON)
        face_b = await _face(session, foreign2, cluster_b)
        session.add(MediaGeo(file_id=mine.id, lat=55.0, lon=37.0, source='exif'))
        session.add(MediaGeo(file_id=foreign1.id, lat=55.1, lon=37.1, source='exif'))
        await session.commit()
        return {
            'cluster_a': cluster_a.id,
            'cluster_b': cluster_b.id,
            'face_mine': face_mine.id,
            'face_f1': face_f1.id,
            'face_b': face_b.id,
            'mine': mine,
            'foreign1': foreign1,
        }


@pytest.fixture
def client():
    return TestClient(app, headers={'X-API-Key': settings.API_KEY or ''})


SCOPE = {'storage_ids': str(MINE)}


@pytest.mark.usefixtures('apply_migrations')
def test_clusters_list_scoped(client, world):
    full = client.get('/clusters').json()
    assert full['total'] == 2

    scoped = client.get('/clusters', params=SCOPE).json()
    assert scoped['total'] == 1
    cluster = scoped['items'][0]
    assert cluster['id'] == world['cluster_a']
    assert cluster['size'] == 1
    assert cluster['sample_face_ids'] == [world['face_mine']]
    assert cluster['total_files_count'] == 1
    assert cluster['catalog_files_count'] == 1

    # min_size — по размеру в области
    assert client.get('/clusters', params={**SCOPE, 'min_size': 2}).json()['total'] == 0


@pytest.mark.usefixtures('apply_migrations')
def test_empty_scope_sees_nothing(client, world):
    assert client.get('/clusters', params={'storage_ids': ''}).json()['total'] == 0
    assert client.get('/people', params={'storage_ids': ''}).json()['total'] == 0


@pytest.mark.usefixtures('apply_migrations')
def test_invalid_scope_400(client, world):
    assert client.get('/clusters', params={'storage_ids': 'nope'}).status_code == 400


@pytest.mark.usefixtures('apply_migrations')
def test_cluster_endpoints_outside_scope_404(client, world):
    cid = world['cluster_b']
    assert client.get(f'/clusters/{cid}/faces', params=SCOPE).status_code == 404
    assert client.get(f'/clusters/{cid}/promotable-files', params=SCOPE).status_code == 404
    assert client.post(f'/clusters/{cid}/ignore', params=SCOPE).status_code == 404
    body = {'person_id': str(PERSON), 'name': 'Отец'}
    assert client.post(f'/clusters/{cid}/assign', params=SCOPE, json=body).status_code == 404
    merge = {'target_cluster_id': cid}
    response = client.post(f"/clusters/{world['cluster_a']}/merge", params=SCOPE, json=merge)
    assert response.status_code == 404
    reject = f'/people/{PERSON}/reject-cluster/{cid}'
    assert client.post(reject, params=SCOPE).status_code == 404


@pytest.mark.usefixtures('apply_migrations')
def test_cluster_faces_and_promotable_scoped(client, world):
    cid = world['cluster_a']
    faces = client.get(f'/clusters/{cid}/faces', params=SCOPE).json()
    assert faces['total'] == 1
    assert [f['id'] for f in faces['items']] == [world['face_mine']]
    # mine уже в каталоге — продвигать нечего
    assert client.get(f'/clusters/{cid}/promotable-files', params=SCOPE).json() == []
    assert len(client.get(f'/clusters/{cid}/promotable-files').json()) == 2


@pytest.mark.usefixtures('apply_migrations')
def test_assign_in_scope_affects_whole_cluster(client, world):
    other = str(uuid.uuid4())
    body = {'person_id': other, 'name': 'Дед', 'promote': True}
    response = client.post(f"/clusters/{world['cluster_a']}/assign", params=SCOPE, json=body)
    assert response.status_code == 200
    assert response.json()['faces_updated'] == 3
    assert response.json()['files_to_promote'] == []
    face = client.get(f"/faces/{world['face_f1']}").json()
    assert face['person_id'] == other


@pytest.mark.usefixtures('apply_migrations')
def test_people_scoped(client, world):
    people = client.get('/people', params=SCOPE).json()
    assert people['total'] == 1
    person = people['items'][0]
    assert person['names'] == ['Отец']
    assert person['face_count'] == 1
    assert person['sample_face_ids'] == [world['face_mine']]
    assert person['total_files_count'] == 1

    faces = client.get(f'/people/{PERSON}/faces', params=SCOPE).json()
    assert [f['id'] for f in faces['items']] == [world['face_mine']]

    foreign_only = {'storage_ids': str(uuid.uuid4())}
    assert client.get(f'/people/{PERSON}', params=foreign_only).status_code == 404
    assert client.get(f'/people/{PERSON}/faces', params=foreign_only).status_code == 404
    assert client.get(f'/people/{PERSON}/files', params=foreign_only).status_code == 404
    names = client.post(f'/people/{PERSON}/names', params=foreign_only, json={'name': 'X'})
    assert names.status_code == 404
    candidates = client.get(f'/people/{PERSON}/candidates', params=foreign_only)
    assert candidates.status_code == 200
    assert candidates.json()['items'] == []


@pytest.mark.usefixtures('apply_migrations')
def test_faces_outside_scope_404(client, world):
    fid = world['face_f1']
    assert client.get(f'/faces/{fid}', params=SCOPE).status_code == 404
    assert client.get(f'/faces/{fid}/thumbnail', params=SCOPE).status_code == 404
    patch = client.patch(f'/faces/{fid}', params=SCOPE, json={'status': 'rejected'})
    assert patch.status_code == 404
    assert client.get(f"/faces/{world['face_mine']}", params=SCOPE).status_code == 200


@pytest.mark.usefixtures('apply_migrations')
def test_files_and_geo_scoped(client, world):
    files = client.get('/scanned-files', params=SCOPE).json()
    assert [f['filename'] for f in files['items']] == ['mine.jpg']

    foreign_id = world['foreign1'].id
    assert client.get(f'/scanned-files/{foreign_id}/faces', params=SCOPE).status_code == 404
    assert client.get(f'/scanned-files/{foreign_id}/geo', params=SCOPE).status_code == 404
    assert client.get(f'/scanned-files/{foreign_id}/analysis', params=SCOPE).status_code == 404

    mine_catalog = world['mine'].catalog_file_id
    assert client.get(f'/catalog-files/{mine_catalog}/faces', params=SCOPE).status_code == 200
    other = {'storage_ids': str(FOREIGN)}
    assert client.get(f'/catalog-files/{mine_catalog}/faces', params=other).status_code == 404

    bbox = {'min_lat': 50, 'max_lat': 60, 'min_lon': 30, 'max_lon': 40, 'include_unindexed': True}
    points = client.get('/geo/search', params={**bbox, **SCOPE}).json()
    assert [p['scanned_file_id'] for p in points] == [world['mine'].id]
    assert len(client.get('/geo/search', params=bbox).json()) == 2
