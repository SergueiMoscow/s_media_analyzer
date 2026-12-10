"""Интеграционные тесты «Мест» (contracts/places.md). Требуется БД с PostGIS и pg_trgm.

Мини-справочник:
- страна Testland (TL): lon 30..32, lat 36..38; регионы West (30..31) и East (31..32);
- страна Otherland (OL): lon 32..34, lat 36..38, без регионов;
- города: Bigcity (1 млн, 37.0/30.5), Smallvillage (1.5 тыс., рядом с Bigcity),
  Seaville (у побережья, вне полигона), Farville (в OL), Bigcity District (PPLX — не импортируется).
"""

import asyncio
import json
import uuid
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from api.app import app
from common.settings import settings
from db.connector import AsyncSession, Session
from db.models import MediaAnalysis, MediaGeo, MediaPlace, Place, ScannedFile
from repositories.analysis import claim_tasks
from repositories.places import resolve_places
from services.geo_service import GeoData
from services.places_import import import_gazetteer
from services.scanner import scan_folder
from worker.processors import geo as geo_processor
from worker.processors.places import process_places_task

MINE = uuid.UUID('00000000-0000-0000-0000-00000000000a')
FOREIGN = uuid.UUID('00000000-0000-0000-0000-00000000000b')
SCOPE = {'storage_ids': str(MINE)}


def _square(lon1, lat1, lon2, lat2):
    return {
        'type': 'Polygon',
        'coordinates': [[[lon1, lat1], [lon2, lat1], [lon2, lat2], [lon1, lat2], [lon1, lat1]]],
    }


def _feature(props, geometry):
    return {'type': 'Feature', 'properties': props, 'geometry': geometry}


def _city(gid, name, lat, lon, cc, population, code='PPL'):
    cols = [
        str(gid),
        name,
        name,
        '',
        str(lat),
        str(lon),
        'P',
        code,
        cc,
        '',
        '01',
        '',
        '',
        '',
        str(population),
        '',
        '0',
        'Europe/Istanbul',
        '2025-01-01',
    ]
    return '\t'.join(cols) + '\n'


def _alt(alt_id, gid, lang, name, preferred='', historic=''):
    return (
        '\t'.join([str(alt_id), str(gid), lang, name, preferred, '', '', historic, '', '']) + '\n'
    )


def write_gazetteer(base):
    countries = [
        _feature(
            {
                'ADM0_A3': 'TLA',
                'ISO_A2': 'TL',
                'ISO_A2_EH': 'TL',
                'NAME': 'Testland',
                'NAME_EN': 'Testland',
                'NAME_RU': 'Тестландия',
                'POP_EST': 1000,
            },
            _square(30, 36, 32, 38),
        ),
        _feature(
            {
                'ADM0_A3': 'OLA',
                'ISO_A2': '-99',
                'ISO_A2_EH': 'OL',
                'NAME': 'Otherland',
                'NAME_EN': 'Otherland',
                'NAME_RU': None,
                'POP_EST': 10,
            },
            _square(32, 36, 34, 38),
        ),
    ]
    regions = [
        _feature(
            {
                'adm1_code': 'TLA-1',
                'adm0_a3': 'TLA',
                'iso_a2': 'TL',
                'name': 'West',
                'name_en': 'West',
                'name_ru': 'Западная',
                'gn_id': 1001,
            },
            _square(30, 36, 31, 38),
        ),
        _feature(
            {
                'adm1_code': 'TLA-2',
                'adm0_a3': 'TLA',
                'iso_a2': 'TL',
                'name': 'East',
                'name_en': 'East',
                'name_ru': None,
                'gn_id': 1002,
            },
            _square(31, 36, 32, 38),
        ),
    ]
    (base / 'ne_10m_admin_0_countries.geojson').write_text(
        json.dumps({'type': 'FeatureCollection', 'features': countries}), encoding='utf-8'
    )
    (base / 'ne_10m_admin_1_states_provinces.geojson').write_text(
        json.dumps({'type': 'FeatureCollection', 'features': regions}), encoding='utf-8'
    )
    (base / 'cities1000.txt').write_text(
        _city(2001, 'Bigcity', 37.0, 30.5, 'TL', 1_000_000, 'PPLA')
        + _city(2002, 'Smallvillage', 37.02, 30.52, 'TL', 1_500)
        + _city(2003, 'Bigcity District', 37.001, 30.501, 'TL', 200_000, 'PPLX')
        + _city(2005, 'Seaville', 35.95, 30.5, 'TL', 5_000)
        + _city(2006, 'Farville', 37.0, 33.0, 'OL', 2_000),
        encoding='utf-8',
    )
    (base / 'alternateNamesV2.txt').write_text(
        _alt(1, 2001, 'ru', 'Старград', historic='1')
        + _alt(2, 2001, 'ru', 'Большой Город', preferred='1')
        + _alt(3, 1002, 'ru', 'Восточная')
        + _alt(4, 1001, 'ru', 'Не должна перезаписать'),
        encoding='utf-8',
    )


@pytest.fixture
def gazetteer(apply_migrations, tmp_path):
    write_gazetteer(tmp_path)
    with Session() as session:
        result = import_gazetteer(session, tmp_path)
        session.commit()
    return result, tmp_path


async def _place_by_name(session, name_en) -> Place:
    return await session.scalar(select(Place).where(Place.name_en == name_en))


async def _names(session, place_ids):
    return [(await session.get(Place, pid)).name_en for pid in place_ids]


async def test_import_counts_names_and_idempotence(gazetteer):
    result, base = gazetteer
    assert (result.countries, result.regions, result.cities) == (2, 2, 4)

    async with AsyncSession() as session:
        big = await _place_by_name(session, 'Bigcity')
        west = await _place_by_name(session, 'West')
        east = await _place_by_name(session, 'East')
        testland = await _place_by_name(session, 'Testland')
        other = await _place_by_name(session, 'Otherland')
        sea = await _place_by_name(session, 'Seaville')
        far = await _place_by_name(session, 'Farville')
        assert await _place_by_name(session, 'Bigcity District') is None
        assert big.name_ru == 'Большой Город'
        assert west.name_ru == 'Западная'  # имя Natural Earth не перезаписывается
        assert east.name_ru == 'Восточная'  # пустое дополнено из GeoNames
        assert other.country_code == 'OL'  # ISO_A2=-99 → ISO_A2_EH
        assert (big.parent_id, big.country_id) == (west.id, testland.id)
        assert west.parent_id == testland.id
        assert sea.parent_id == west.id  # вне полигона — ближайший регион
        assert (far.parent_id, far.country_id) == (other.id, other.id)  # страна без регионов
        ids_before = {big.id, west.id, testland.id}

    with Session() as session:
        import_gazetteer(session, base)
        session.commit()
    async with AsyncSession() as session:
        count = await session.scalar(
            text(f'SELECT count(*) FROM {settings.ANALYSIS_SCHEMA}.places')
        )
        assert count == 8
        big = await _place_by_name(session, 'Bigcity')
        assert {big.id, big.parent_id, big.country_id} == ids_before


async def test_resolve_places(gazetteer):
    async with AsyncSession() as session:
        assert await _names(session, await resolve_places(session, 37.0, 30.5)) == [
            'Testland',
            'West',
            'Bigcity',
        ]
        # Ближе деревня, но точка внутри «круга» миллионного города.
        assert await _names(session, await resolve_places(session, 37.019, 30.519)) == [
            'Testland',
            'West',
            'Bigcity',
        ]
        # Регион East, городов рядом нет.
        assert await _names(session, await resolve_places(session, 37.5, 31.5)) == [
            'Testland',
            'East',
        ]
        # Море в ~5 км от берега: страна/регион по fallback, город Seaville.
        assert await _names(session, await resolve_places(session, 35.955, 30.5)) == [
            'Testland',
            'West',
            'Seaville',
        ]
        assert await _names(session, await resolve_places(session, 37.0, 33.0)) == [
            'Otherland',
            'Farville',
        ]
        assert await resolve_places(session, 0.0, 0.0) == []


async def _scanned(session, storage_id, filename, catalog=True):
    scanned = ScannedFile(
        storage_id=storage_id,
        folder_path='',
        filename=filename,
        kind='image',
        status='present',
        catalog_file_id=uuid.uuid4() if catalog else None,
    )
    session.add(scanned)
    await session.flush()
    return scanned


async def _process_places(file_id):
    async with AsyncSession() as session:
        tasks = await claim_tasks(session, 'places', 100, settings.LOCK_TIMEOUT_SEC)
    for task in tasks:
        await process_places_task(task)
    return [t for t in tasks if t.file_id == file_id]


async def _file_places(session, file_id):
    rows = await session.execute(
        select(Place.name_en, MediaPlace.source)
        .join(MediaPlace, MediaPlace.place_id == Place.id)
        .where(MediaPlace.file_id == file_id)
    )
    return sorted(rows.all())


async def test_geo_chain_queues_places(gazetteer, scan_dirs, monkeypatch):
    storage_id, photos, _ = scan_dirs
    (photos / 'p.jpg').write_bytes(b'fake')
    monkeypatch.setattr(
        geo_processor,
        'extract_geo',
        lambda path, video: GeoData(lat=37.0, lon=30.5, alt=None, taken_at=None),
    )
    async with AsyncSession() as session:
        await scan_folder(session, storage_id)
        geo_tasks = await claim_tasks(session, 'geo', 10, settings.LOCK_TIMEOUT_SEC)
    await geo_processor.process_geo_task(geo_tasks[0])
    file_id = geo_tasks[0].file_id

    tasks = await _process_places(file_id)
    assert len(tasks) == 1
    async with AsyncSession() as session:
        status = await session.scalar(
            select(MediaAnalysis.status).where(
                MediaAnalysis.file_id == file_id, MediaAnalysis.kind == 'places'
            )
        )
        assert status == 'done'
        assert await _file_places(session, file_id) == [
            ('Bigcity', 'auto'),
            ('Testland', 'auto'),
            ('West', 'auto'),
        ]


async def test_places_task_skipped_without_geo_or_gazetteer(apply_migrations):
    async with AsyncSession() as session:
        with_geo = await _scanned(session, MINE, 'g.jpg')
        no_geo = await _scanned(session, MINE, 'n.jpg')
        session.add(MediaGeo(file_id=with_geo.id, lat=37.0, lon=30.5, source='exif'))
        for scanned in (with_geo, no_geo):
            session.add(MediaAnalysis(file_id=scanned.id, kind='places'))
        await session.commit()
    await _process_places(with_geo.id)
    async with AsyncSession() as session:
        rows = await session.execute(
            select(MediaAnalysis.file_id, MediaAnalysis.status, MediaAnalysis.error).where(
                MediaAnalysis.kind == 'places'
            )
        )
        result = {row.file_id: (row.status, row.error) for row in rows.all()}
    assert result[with_geo.id] == ('skipped', 'gazetteer empty')
    assert result[no_geo.id] == ('skipped', None)


@pytest.fixture
def client():
    return TestClient(app, headers={'X-API-Key': settings.API_KEY or ''})


@pytest.fixture
async def world(gazetteer):
    """3 файла в MINE (Bigcity ×2, East), 1 в FOREIGN (Bigcity), 1 MINE вне каталога."""
    async with AsyncSession() as session:
        files = {
            'big_old': await _scanned(session, MINE, 'old.jpg'),
            'big_new': await _scanned(session, MINE, 'new.jpg'),
            'east': await _scanned(session, MINE, 'east.jpg'),
            'foreign': await _scanned(session, FOREIGN, 'f.jpg'),
            'unindexed': await _scanned(session, MINE, 'u.jpg', catalog=False),
        }
        coords = {
            'big_old': (37.0, 30.5, datetime(2020, 1, 1, tzinfo=timezone.utc)),
            'big_new': (37.0, 30.5, datetime(2024, 1, 1, tzinfo=timezone.utc)),
            'east': (37.5, 31.5, None),
            'foreign': (37.0, 30.5, None),
            'unindexed': (37.0, 30.5, None),
        }
        for key, (lat, lon, taken_at) in coords.items():
            session.add(
                MediaGeo(file_id=files[key].id, lat=lat, lon=lon, taken_at=taken_at, source='exif')
            )
            session.add(MediaAnalysis(file_id=files[key].id, kind='places'))
        await session.commit()
        places = {
            name: (await _place_by_name(session, name)).id
            for name in ('Testland', 'West', 'East', 'Bigcity', 'Seaville')
        }
    await _process_places(None)
    return {'files': {k: v.id for k, v in files.items()}, 'places': places}


def test_places_list_scoped_with_cover(client, world):
    places, files = world['places'], world['files']
    body = client.get('/places', params={**SCOPE, 'level': 'city'}).json()
    assert body['total'] == 1
    item = body['items'][0]
    assert item['place_id'] == places['Bigcity']
    assert item['name_ru'] == 'Большой Город'
    assert item['files_count'] == 2  # FOREIGN и вне каталога не считаются
    assert item['cover']['scanned_file_id'] == files['big_new']  # самый свежий

    countries = client.get('/places', params={**SCOPE, 'level': 'country'}).json()
    assert [(i['name_en'], i['files_count']) for i in countries['items']] == [('Testland', 3)]

    unindexed = client.get(
        '/places', params={**SCOPE, 'level': 'city', 'include_unindexed': 'true'}
    ).json()
    assert unindexed['items'][0]['files_count'] == 3

    children = client.get('/places', params={**SCOPE, 'parent_id': places['Testland']}).json()
    assert {i['name_en'] for i in children['items']} == {'West', 'East'}

    assert client.get('/places', params={'storage_ids': ''}).json()['total'] == 0
    assert client.get('/places').json()['total'] == 4  # без области: Testland, West, East, Bigcity


def test_place_detail_files_and_search(client, world):
    places, files = world['places'], world['files']
    detail = client.get(f"/places/{places['Bigcity']}").json()
    assert [a['name_en'] for a in detail['ancestors']] == ['Testland', 'West']
    assert client.get('/places/999999').status_code == 404

    page = client.get(f"/places/{places['Bigcity']}/files", params=SCOPE).json()
    assert page['total'] == 2
    assert [i['scanned_file_id'] for i in page['items']] == [files['big_new'], files['big_old']]
    assert (page['items'][0]['source'], page['items'][0]['kind']) == ('auto', 'image')
    assert client.get('/places/999999/files').status_code == 404

    found = client.get('/places/search', params={'q': 'больш'}).json()['items']
    assert found[0]['place_id'] == places['Bigcity']
    assert found[0]['path'] == 'Тестландия / Западная / Большой Город'
    # Ищем по всему справочнику, а не только по местам с файлами.
    sea = client.get('/places/search', params={'q': 'seavil'}).json()['items']
    assert [i['place_id'] for i in sea] == [places['Seaville']]
    regions = client.get('/places/search', params={'q': 'east', 'level': 'region'}).json()
    assert [i['name_en'] for i in regions['items']] == ['East']
    assert client.get('/places/search', params={'q': 'x'}).status_code == 400


def test_manual_places_override_and_reset(client, world):
    places, files = world['places'], world['files']
    fid = files['big_old']
    body = {'scanned_file_ids': [fid], 'place_id': places['Seaville']}
    response = client.put('/scanned-files/places', params=SCOPE, json=body)
    assert response.json() == {'updated': 1, 'skipped': 0}

    own = client.get(f'/scanned-files/{fid}/places', params=SCOPE).json()
    assert own['manual'] is True
    assert [(i['name_en'], i['source']) for i in own['items']] == [
        ('Testland', 'manual'),
        ('West', 'manual'),
        ('Seaville', 'manual'),
    ]
    # Авторасчёт не трогает ручные места.
    client.post(f'/scanned-files/{fid}/rescan', json={'kinds': ['places']})
    asyncio.run(_process_places(fid))
    again = client.get(f'/scanned-files/{fid}/places').json()
    assert [i['name_en'] for i in again['items']] == ['Testland', 'West', 'Seaville']

    reset = client.put('/scanned-files/places', json={'scanned_file_ids': [fid], 'place_id': None})
    assert reset.status_code == 200
    asyncio.run(_process_places(fid))
    auto = client.get(f'/scanned-files/{fid}/places').json()
    assert auto['manual'] is False
    assert [i['name_en'] for i in auto['items']] == ['Testland', 'West', 'Bigcity']


def test_manual_places_validation_and_scope(client, world):
    places, files = world['places'], world['files']
    foreign = {'scanned_file_ids': [files['big_old'], files['foreign']], 'place_id': places['East']}
    assert client.put('/scanned-files/places', params=SCOPE, json=foreign).status_code == 404
    missing_place = {'scanned_file_ids': [files['big_old']], 'place_id': 999999}
    assert client.put('/scanned-files/places', json=missing_place).status_code == 404
    too_many = {'scanned_file_ids': list(range(1001)), 'place_id': None}
    assert client.put('/scanned-files/places', json=too_many).status_code == 400
    assert client.get(f"/scanned-files/{files['foreign']}/places", params=SCOPE).status_code == 404


def test_catalog_file_places(client, world):
    files = world['files']

    async def _catalog_id():
        async with AsyncSession() as session:
            return (await session.get(ScannedFile, files['east'])).catalog_file_id

    catalog_id = asyncio.run(_catalog_id())
    body = client.get(f'/catalog-files/{catalog_id}/places', params=SCOPE).json()
    assert [i['name_en'] for i in body['items']] == ['Testland', 'East']


def test_manual_geo_set_and_reset(client, world):
    files = world['files']
    fid = files['east']
    bad = client.put('/scanned-files/geo', json={'scanned_file_ids': [fid], 'lat': 37.0})
    assert bad.status_code == 400
    out_of_range = {'scanned_file_ids': [fid], 'lat': 91, 'lon': 0}
    assert client.put('/scanned-files/geo', json=out_of_range).status_code == 400

    body = {'scanned_file_ids': [fid], 'lat': 37.0, 'lon': 30.5}
    assert client.put('/scanned-files/geo', params=SCOPE, json=body).json() == {
        'updated': 1,
        'skipped': 0,
    }
    geo = client.get(f'/scanned-files/{fid}/geo').json()
    assert (geo['lat'], geo['lon'], geo['source']) == (37.0, 30.5, 'manual')
    asyncio.run(_process_places(fid))
    places = client.get(f'/scanned-files/{fid}/places').json()
    assert [i['name_en'] for i in places['items']] == ['Testland', 'West', 'Bigcity']

    reset = client.put(
        '/scanned-files/geo', json={'scanned_file_ids': [fid], 'lat': None, 'lon': None}
    )
    assert reset.status_code == 200
    assert client.get(f'/scanned-files/{fid}/geo').status_code == 404
    assert client.get(f'/scanned-files/{fid}/places').json()['items'] == []

    async def _geo_status():
        async with AsyncSession() as session:
            return await session.scalar(
                select(MediaAnalysis.status).where(
                    MediaAnalysis.file_id == fid, MediaAnalysis.kind == 'geo'
                )
            )

    assert asyncio.run(_geo_status()) == 'pending'


def test_manual_places_by_catalog_ids(client, world):
    places, files = world['places'], world['files']

    async def _catalog_ids():
        async with AsyncSession() as session:
            rows = await session.execute(
                select(ScannedFile.id, ScannedFile.catalog_file_id).where(
                    ScannedFile.id.in_([files['big_old'], files['foreign']])
                )
            )
            return dict(rows.all())

    catalog = asyncio.run(_catalog_ids())
    body = {'catalog_file_ids': [str(catalog[files['big_old']])], 'place_id': places['East']}
    assert client.put('/scanned-files/places', params=SCOPE, json=body).json() == {
        'updated': 1,
        'skipped': 0,
    }
    own = client.get(f"/scanned-files/{files['big_old']}/places").json()
    assert [i['name_en'] for i in own['items']] == ['Testland', 'East']

    foreign = {'catalog_file_ids': [str(catalog[files['foreign']])], 'place_id': None}
    assert client.put('/scanned-files/places', params=SCOPE, json=foreign).status_code == 404
    # Файлы каталога, не известные анализатору, пропускаются.
    unknown = {'catalog_file_ids': [str(uuid.uuid4())], 'place_id': None}
    assert client.put('/scanned-files/places', json=unknown).json() == {'updated': 0, 'skipped': 0}
    both = {'scanned_file_ids': [1], 'catalog_file_ids': [str(uuid.uuid4())], 'place_id': None}
    assert client.put('/scanned-files/places', json=both).status_code == 400
    assert client.put('/scanned-files/places', json={'place_id': None}).status_code == 400


def test_manual_places_multi_expand_and_dedup(client, world):
    places, files = world['places'], world['files']
    fid = files['big_old']
    # Город + его страна: предки разворачиваются, дубли убираются.
    body = {'scanned_file_ids': [fid], 'place_ids': [places['Bigcity'], places['Testland']]}
    assert client.put('/scanned-files/places', params=SCOPE, json=body).json() == {
        'updated': 1,
        'skipped': 0,
    }
    own = client.get(f'/scanned-files/{fid}/places').json()
    assert own['manual'] is True
    assert [(i['name_en'], i['source']) for i in own['items']] == [
        ('Testland', 'manual'),
        ('West', 'manual'),
        ('Bigcity', 'manual'),
    ]


def test_manual_places_multi_two_cities(client, world):
    places, files = world['places'], world['files']
    fid = files['big_old']
    body = {'scanned_file_ids': [fid], 'place_ids': [places['Bigcity'], places['Seaville']]}
    assert client.put('/scanned-files/places', json=body).json() == {'updated': 1, 'skipped': 0}
    own = client.get(f'/scanned-files/{fid}/places').json()
    assert [(i['name_en'], i['level']) for i in own['items']] == [
        ('Testland', 'country'),
        ('West', 'region'),
        ('Bigcity', 'city'),
        ('Seaville', 'city'),
    ]
    assert all(i['source'] == 'manual' for i in own['items'])


def test_manual_places_multi_reset(client, world):
    places, files = world['places'], world['files']
    fid = files['big_old']
    client.put(
        '/scanned-files/places',
        json={'scanned_file_ids': [fid], 'place_ids': [places['Seaville']]},
    )
    assert client.get(f'/scanned-files/{fid}/places').json()['manual'] is True
    reset = client.put('/scanned-files/places', json={'scanned_file_ids': [fid], 'place_ids': []})
    assert reset.json() == {'updated': 1, 'skipped': 0}
    asyncio.run(_process_places(fid))
    auto = client.get(f'/scanned-files/{fid}/places').json()
    assert auto['manual'] is False
    assert [i['name_en'] for i in auto['items']] == ['Testland', 'West', 'Bigcity']


def test_manual_places_by_paths_with_skipped(client, world):
    places, files = world['places'], world['files']
    body = {
        'storage_id': str(MINE),
        'folder_path': '',
        'filenames': ['old.jpg', 'new.jpg', 'absent.jpg'],
        'place_ids': [places['East']],
    }
    assert client.put('/scanned-files/places', params=SCOPE, json=body).json() == {
        'updated': 2,
        'skipped': 1,
    }
    for key in ('big_old', 'big_new'):
        own = client.get(f"/scanned-files/{files[key]}/places").json()
        assert [(i['name_en'], i['source']) for i in own['items']] == [
            ('Testland', 'manual'),
            ('East', 'manual'),
        ]
    # Все файлы отсутствуют → updated=0, skipped=N, ошибки нет.
    absent = {**body, 'filenames': ['x.jpg', 'y.jpg']}
    assert client.put('/scanned-files/places', json=absent).json() == {'updated': 0, 'skipped': 2}


def test_manual_places_by_paths_scope_and_validation(client, world):
    places = world['places']
    # Хранилище вне области — отказ.
    foreign = {
        'storage_id': str(FOREIGN),
        'folder_path': '',
        'filenames': ['f.jpg'],
        'place_ids': [places['East']],
    }
    assert client.put('/scanned-files/places', params=SCOPE, json=foreign).status_code == 404
    # filenames без storage_id — ошибка валидации.
    no_storage = {'folder_path': '', 'filenames': ['old.jpg'], 'place_ids': [places['East']]}
    assert client.put('/scanned-files/places', json=no_storage).status_code == 400
    # place_id и place_ids одновременно — ошибка валидации.
    conflict = {
        'scanned_file_ids': [world['files']['big_old']],
        'place_id': places['East'],
        'place_ids': [places['West']],
    }
    assert client.put('/scanned-files/places', json=conflict).status_code == 400
    # Несуществующее место в мультивыборе — 404.
    missing = {
        'scanned_file_ids': [world['files']['big_old']],
        'place_ids': [places['East'], 999999],
    }
    assert client.put('/scanned-files/places', json=missing).status_code == 404


def test_annotations_places_and_people(client, world):
    from repositories.faces import insert_face
    from repositories.persons import upsert_person_name

    files = world['files']
    fid = files['big_old']
    person_id = uuid.uuid4()
    bbox = {'x': 0.1, 'y': 0.1, 'w': 0.5, 'h': 0.5}

    async def _seed():
        async with AsyncSession() as session:
            await upsert_person_name(session, person_id, 'Аня')
            await insert_face(
                session,
                fid,
                bbox,
                [1.0] + [0.0] * 511,
                0.9,
                cluster_id=None,
                person_id=person_id,
                match_score=None,
                status='confirmed',
                crop_path='a.jpg',
            )
            await insert_face(
                session,
                fid,
                bbox,
                [0.0] * 512,
                0.8,
                cluster_id=None,
                person_id=None,
                match_score=None,
                status='auto',
            )
            await insert_face(
                session,
                fid,
                bbox,
                [0.0] * 512,
                0.7,
                cluster_id=None,
                person_id=None,
                match_score=None,
                status='rejected',
            )
            await session.commit()

    asyncio.run(_seed())
    body = {'scanned_file_ids': [fid, files['east']]}
    items = {
        i['scanned_file_id']: i
        for i in client.post('/scanned-files/annotations', params=SCOPE, json=body).json()['items']
    }
    big = items[fid]
    assert [p['name_en'] for p in big['places']] == ['Testland', 'West', 'Bigcity']
    assert all(p['source'] == 'auto' for p in big['places'])
    assert big['catalog_file_id'] is not None
    assert big['faces_count'] == 2  # rejected не считается
    named = [f for f in big['faces'] if f['person_name'] == 'Аня']
    assert len(named) == 1
    assert named[0]['person_id'] == str(person_id)
    assert named[0]['has_crop'] is True
    assert any(f['person_name'] is None for f in big['faces'])
    assert items[files['east']]['faces'] == []
    assert [p['name_en'] for p in items[files['east']]['places']] == ['Testland', 'East']


def test_annotations_by_paths_and_scope(client, world):
    body = {
        'storage_id': str(MINE),
        'folder_path': '',
        'filenames': ['old.jpg', 'east.jpg', 'absent.jpg'],
    }
    items = client.post('/scanned-files/annotations', params=SCOPE, json=body).json()['items']
    assert {i['filename'] for i in items} == {'old.jpg', 'east.jpg'}  # absent пропущен
    foreign = {**body, 'storage_id': str(FOREIGN)}
    assert client.post('/scanned-files/annotations', params=SCOPE, json=foreign).status_code == 404
    assert (
        client.post(
            '/scanned-files/annotations',
            params=SCOPE,
            json={'scanned_file_ids': [world['files']['foreign']]},
        ).status_code
        == 404
    )


def test_manual_places_requires_explicit_place(client, world):
    fid = world['files']['big_old']
    response = client.put('/scanned-files/places', json={'scanned_file_ids': [fid]})
    assert response.status_code == 400
    both = {'scanned_file_ids': [fid], 'place_id': None, 'place_ids': []}
    assert client.put('/scanned-files/places', json=both).status_code == 400


def test_paths_selection_normalizes_folder(client, world):
    body = {
        'storage_id': str(MINE),
        'folder_path': '/',
        'filenames': ['old.jpg'],
        'place_ids': [world['places']['East']],
    }
    assert client.put('/scanned-files/places', params=SCOPE, json=body).json() == {
        'updated': 1,
        'skipped': 0,
    }


def test_place_path_skips_repeated_names():
    from types import SimpleNamespace

    from api.views.places import place_path

    chain = [
        SimpleNamespace(name_ru='Аргентина', name_en='Argentina'),
        SimpleNamespace(name_ru='Буэнос-Айрес', name_en='Buenos Aires'),
        SimpleNamespace(name_ru='буэнос-айрес', name_en='Buenos Aires'),
    ]
    assert place_path(chain) == 'Аргентина / Буэнос-Айрес'
