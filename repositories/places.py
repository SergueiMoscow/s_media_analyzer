"""Места: определение по координатам, привязка файлов, выборки (contracts/places.md)."""

import math
from uuid import UUID

from sqlalchemy import and_, delete, func, literal_column, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from common.settings import settings
from db.models import MediaGeo, MediaPlace, Place, ScannedFile
from repositories.analysis import queue_tasks
from repositories.scanned_files import get_by_paths
from repositories.scope import Scope

LEVELS = ('country', 'region', 'city')
_KM_PER_DEGREE = 111.32


def _deg_margin(lat: float, km: float) -> float:
    """Запас в градусах для грубого bbox-фильтра (по долготе — с учётом широты)."""
    cos_lat = max(math.cos(math.radians(lat)), 0.01)
    return km / (_KM_PER_DEGREE * cos_lat)


def _schema() -> str:
    return settings.ANALYSIS_SCHEMA


async def gazetteer_is_empty(session: AsyncSession) -> bool:
    return await session.scalar(select(Place.id).limit(1)) is None


async def _resolve_area(
    session: AsyncSession, level: str, lat: float, lon: float, country_id: int | None
) -> int | None:
    """Страна/регион: полигон, покрывающий точку, иначе ближайший в пределах fallback."""
    schema = _schema()
    params = {'lat': lat, 'lon': lon, 'level': level, 'country_id': country_id}
    country_cond = 'AND country_id = :country_id' if country_id is not None else ''
    found = await session.scalar(
        text(
            f"""
            SELECT id FROM {schema}.places
            WHERE level = :level {country_cond}
              AND ST_Covers(geom, ST_SetSRID(ST_MakePoint(:lon, :lat), 4326))
            ORDER BY ST_Area(geom) ASC
            LIMIT 1
            """
        ),
        params,
    )
    if found is not None:
        return found

    fallback_m = settings.PLACES_BORDER_FALLBACK_KM * 1000
    params.update(
        margin=_deg_margin(lat, settings.PLACES_BORDER_FALLBACK_KM), fallback_m=fallback_m
    )
    return await session.scalar(
        text(
            f"""
            WITH p AS (SELECT ST_SetSRID(ST_MakePoint(:lon, :lat), 4326) AS g)
            SELECT id FROM {schema}.places, p
            WHERE level = :level {country_cond}
              AND geom && ST_Expand(p.g, :margin)
              AND ST_DWithin(geom::geography, p.g::geography, :fallback_m)
            ORDER BY ST_Distance(geom::geography, p.g::geography)
            LIMIT 1
            """
        ),
        params,
    )


# Город как круг радиусом CITY_SIZE_KM_PER_SQRT_POP * sqrt(population) км:
# Москва (~12 млн) ≈ 14 км, Париж (~2 млн) ≈ 6 км, Кемер (~17 тыс.) ≈ 0.5 км.
CITY_SIZE_KM_PER_SQRT_POP = 0.004
CITY_SIZE_MAX_KM = 20.0


def city_extent_km(population: int | None) -> float:
    return min(CITY_SIZE_KM_PER_SQRT_POP * math.sqrt(max(population or 0, 0)), CITY_SIZE_MAX_KM)


def pick_city(candidates: list[tuple[int, float, int | None]], radius_km: float) -> int | None:
    """Выбор города из кандидатов (id, расстояние км, население).

    Если точка внутри «круга» одного или нескольких городов — самый крупный из них
    (районы большого города в GeoNames — отдельные PPL: «Paris 16 Passy»).
    Иначе — ближайший в пределах radius_km.
    """
    containing = [c for c in candidates if c[1] <= city_extent_km(c[2])]
    if containing:
        return max(containing, key=lambda c: (c[2] or 0, -c[1]))[0]
    nearby = [c for c in candidates if c[1] <= radius_km]
    if nearby:
        return min(nearby, key=lambda c: c[1])[0]
    return None


async def _resolve_city(
    session: AsyncSession, lat: float, lon: float, country_id: int
) -> int | None:
    """Город той же страны (см. pick_city)."""
    radius_km = settings.PLACES_CITY_RADIUS_KM
    search_km = max(radius_km, CITY_SIZE_MAX_KM)
    rows = await session.execute(
        text(
            f"""
            WITH p AS (SELECT ST_SetSRID(ST_MakePoint(:lon, :lat), 4326) AS g)
            SELECT id, ST_Distance(point::geography, p.g::geography) / 1000.0 AS dist_km,
                   population
            FROM {_schema()}.places, p
            WHERE level = 'city' AND country_id = :country_id
              AND point && ST_Expand(p.g, :margin)
              AND ST_DWithin(point::geography, p.g::geography, :search_m)
            """
        ),
        {
            'lat': lat,
            'lon': lon,
            'country_id': country_id,
            'margin': _deg_margin(lat, search_km),
            'search_m': search_km * 1000,
        },
    )
    candidates = [(row.id, float(row.dist_km), row.population) for row in rows.all()]
    return pick_city(candidates, radius_km)


async def resolve_places(session: AsyncSession, lat: float, lon: float) -> list[int]:
    """Места точки: [страна, регион, город] (отсутствующие уровни пропускаются)."""
    country_id = await _resolve_area(session, 'country', lat, lon, None)
    if country_id is None:
        return []
    result = [country_id]
    region_id = await _resolve_area(session, 'region', lat, lon, country_id)
    if region_id is not None:
        result.append(region_id)
    city_id = await _resolve_city(session, lat, lon, country_id)
    if city_id is not None:
        result.append(city_id)
    return result


async def has_manual_places(session: AsyncSession, file_id: int) -> bool:
    stmt = (
        select(MediaPlace.file_id)
        .where(MediaPlace.file_id == file_id, MediaPlace.source == 'manual')
        .limit(1)
    )
    return await session.scalar(stmt) is not None


async def set_auto_places(session: AsyncSession, file_id: int, place_ids: list[int]) -> bool:
    """Заменяет auto-места файла. Если есть manual — ничего не делает (False)."""
    if await has_manual_places(session, file_id):
        return False
    await session.execute(
        delete(MediaPlace).where(MediaPlace.file_id == file_id, MediaPlace.source == 'auto')
    )
    for place_id in place_ids:
        session.add(MediaPlace(file_id=file_id, place_id=place_id, source='auto'))
    await session.flush()
    return True


async def get_place(session: AsyncSession, place_id: int) -> Place | None:
    return await session.get(Place, place_id)


async def get_ancestors(session: AsyncSession, place: Place) -> list[Place]:
    """Предки места от страны вниз (без самого места)."""
    chain: list[Place] = []
    current = place
    while current.parent_id is not None and len(chain) < len(LEVELS):
        parent = await session.get(Place, current.parent_id)
        if parent is None:
            break
        chain.append(parent)
        current = parent
    return list(reversed(chain))


async def get_file_places(session: AsyncSession, file_id: int) -> list[tuple[Place, str]]:
    """Места файла от страны вниз: (место, source)."""
    order = {level: idx for idx, level in enumerate(LEVELS)}
    rows = await session.execute(
        select(Place, MediaPlace.source)
        .join(MediaPlace, MediaPlace.place_id == Place.id)
        .where(MediaPlace.file_id == file_id)
    )
    items = [tuple(row) for row in rows.all()]
    items.sort(key=lambda item: order.get(item[0].level, len(LEVELS)))
    return items


def _visible_files_conditions(scope: Scope, catalog_only: bool) -> list:
    conditions = [ScannedFile.status == 'present']
    if scope is not None:
        conditions.append(ScannedFile.storage_id.in_(scope))
    if catalog_only:
        conditions.append(ScannedFile.catalog_file_id.is_not(None))
    return conditions


async def list_places_with_files(
    session: AsyncSession,
    *,
    level: str | None,
    parent_id: int | None,
    scope: Scope,
    catalog_only: bool,
    limit: int,
    offset: int,
) -> tuple[list[dict], int]:
    """Места, к которым привязан хотя бы один видимый файл, со счётчиком и обложкой."""
    visible = _visible_files_conditions(scope, catalog_only)
    counts = (
        select(MediaPlace.place_id, func.count().label('files_count'))
        .join(ScannedFile, ScannedFile.id == MediaPlace.file_id)
        .where(*visible)
        .group_by(MediaPlace.place_id)
        .subquery()
    )
    place_filters = []
    if level is not None:
        place_filters.append(Place.level == level)
    if parent_id is not None:
        place_filters.append(Place.parent_id == parent_id)

    total = (
        await session.scalar(
            select(func.count())
            .select_from(counts)
            .join(Place, Place.id == counts.c.place_id)
            .where(*place_filters)
        )
        or 0
    )

    cover = (
        select(
            ScannedFile.id.label('cover_scanned_file_id'),
            ScannedFile.catalog_file_id.label('cover_catalog_file_id'),
        )
        .join(MediaPlace, MediaPlace.file_id == ScannedFile.id)
        .outerjoin(MediaGeo, MediaGeo.file_id == ScannedFile.id)
        .where(MediaPlace.place_id == Place.id, *visible)
        .order_by(MediaGeo.taken_at.desc().nulls_last(), ScannedFile.id.desc())
        .limit(1)
        .lateral('cover')
    )
    stmt = (
        select(
            Place,
            counts.c.files_count,
            cover.c.cover_scanned_file_id,
            cover.c.cover_catalog_file_id,
        )
        .join(counts, counts.c.place_id == Place.id)
        .join(cover, literal_column('true'))
        .where(*place_filters)
        .order_by(
            counts.c.files_count.desc(),
            func.coalesce(Place.name_ru, Place.name_en),
            Place.id,
        )
        .limit(limit)
        .offset(offset)
    )
    rows = await session.execute(stmt)
    items = [
        {
            'place': place,
            'files_count': files_count,
            'cover': {
                'scanned_file_id': cover_scanned,
                'catalog_file_id': cover_catalog,
            },
        }
        for place, files_count, cover_scanned, cover_catalog in rows.all()
    ]
    return items, total


async def list_place_files(
    session: AsyncSession,
    place_id: int,
    *,
    scope: Scope,
    catalog_only: bool,
    limit: int,
    offset: int,
) -> tuple[list[dict], int]:
    visible = _visible_files_conditions(scope, catalog_only)
    base = (
        select(ScannedFile.id)
        .join(MediaPlace, MediaPlace.file_id == ScannedFile.id)
        .where(MediaPlace.place_id == place_id, *visible)
    )
    total = await session.scalar(select(func.count()).select_from(base.subquery())) or 0
    stmt = (
        select(
            ScannedFile.id.label('scanned_file_id'),
            ScannedFile.catalog_file_id,
            ScannedFile.kind,
            MediaGeo.taken_at,
            MediaPlace.source,
        )
        .join(MediaPlace, MediaPlace.file_id == ScannedFile.id)
        .outerjoin(MediaGeo, MediaGeo.file_id == ScannedFile.id)
        .where(MediaPlace.place_id == place_id, *visible)
        .order_by(MediaGeo.taken_at.desc().nulls_last(), ScannedFile.id.desc())
        .limit(limit)
        .offset(offset)
    )
    rows = await session.execute(stmt)
    return [dict(m) for m in rows.mappings().all()], total


async def search_gazetteer(
    session: AsyncSession, query: str, *, level: str | None, limit: int
) -> list[Place]:
    """Поиск мест справочника по name_ru/name_en (точное → префикс → похожесть)."""
    needle = query.strip().lower()
    name_ru = func.lower(func.coalesce(Place.name_ru, ''))
    name_en = func.lower(Place.name_en)
    pattern = f'%{needle}%'
    exact = or_(name_ru == needle, name_en == needle)
    prefix = or_(name_ru.like(f'{needle}%'), name_en.like(f'{needle}%'))
    similarity = func.greatest(func.similarity(name_ru, needle), func.similarity(name_en, needle))
    level_rank = func.array_position(
        literal_column("ARRAY['country','region','city']::text[]"), Place.level
    )
    conditions = [
        or_(
            name_ru.like(pattern),
            name_en.like(pattern),
            name_ru.op('%')(needle),
            name_en.op('%')(needle),
        )
    ]
    if level is not None:
        conditions.append(Place.level == level)
    stmt = (
        select(Place)
        .where(*conditions)
        .order_by(
            exact.desc(),
            prefix.desc(),
            similarity.desc(),
            level_rank,
            func.coalesce(Place.population, 0).desc(),
            Place.id,
        )
        .limit(limit)
    )
    rows = await session.execute(stmt)
    return list(rows.scalars().all())


async def files_in_scope_or_none(
    session: AsyncSession,
    scope: Scope,
    *,
    scanned_file_ids: list[int] | None = None,
    catalog_file_ids: list[UUID] | None = None,
) -> list[int] | None:
    """id файлов (scanned) по id анализатора или каталога; None — отказ (404).

    ``scanned_file_ids``: все должны существовать и быть в области.
    ``catalog_file_ids``: файлы каталога, не известные анализатору, пропускаются
    (сверка с каталогом могла ещё не пройти); известный файл вне области — отказ.
    """
    if catalog_file_ids is not None:
        rows = (
            await session.execute(
                select(ScannedFile.id, ScannedFile.storage_id).where(
                    ScannedFile.catalog_file_id.in_(set(catalog_file_ids))
                )
            )
        ).all()
        if scope is not None and any(row.storage_id not in scope for row in rows):
            return None
        return sorted({row.id for row in rows})

    wanted = set(scanned_file_ids or [])
    stmt = select(ScannedFile.id).where(ScannedFile.id.in_(wanted))
    if scope is not None:
        stmt = stmt.where(ScannedFile.storage_id.in_(scope))
    found = set((await session.execute(stmt)).scalars().all())
    if found != wanted:
        return None
    return sorted(found)


async def set_manual_places(
    session: AsyncSession, file_ids: list[int], places: list[Place]
) -> None:
    """Ручная привязка нескольких мест (каждое с предками, дедупликация) или сброс
    на авторасчёт (places=[])."""
    await session.execute(delete(MediaPlace).where(MediaPlace.file_id.in_(file_ids)))
    if not places:
        for file_id in file_ids:
            await queue_tasks(session, file_id, ['places'])
        return
    order = {level: idx for idx, level in enumerate(LEVELS)}
    chain_by_id: dict[int, Place] = {}
    for place in places:
        for item in [*await get_ancestors(session, place), place]:
            chain_by_id[item.id] = item
    chain = sorted(chain_by_id.values(), key=lambda p: (order.get(p.level, len(LEVELS)), p.id))
    for file_id in file_ids:
        for item in chain:
            session.add(MediaPlace(file_id=file_id, place_id=item.id, source='manual'))
    await session.flush()


async def files_by_paths(
    session: AsyncSession, *, storage_id: UUID, folder_path: str, filenames: list[str]
) -> tuple[list[int], int]:
    """id файлов реестра по путям + число пропущенных (не просканированных)."""
    scanned = await get_by_paths(session, storage_id, folder_path, filenames)
    found = {s.filename for s in scanned}
    skipped = len(set(filenames)) - len(found)
    return sorted(s.id for s in scanned), skipped


async def set_manual_geo(
    session: AsyncSession, file_ids: list[int], lat: float, lon: float
) -> None:
    """Ручная точка: media_geo(source='manual'), места пересчитываются по ней."""
    for file_id in file_ids:
        await session.execute(
            text(
                f"""
                INSERT INTO {_schema()}.media_geo (file_id, lat, lon, alt, taken_at, source)
                VALUES (:file_id, :lat, :lon, NULL, NULL, 'manual')
                ON CONFLICT (file_id) DO UPDATE SET
                    lat = EXCLUDED.lat, lon = EXCLUDED.lon, source = 'manual'
                """
            ),
            {'file_id': file_id, 'lat': lat, 'lon': lon},
        )
        await queue_tasks(session, file_id, ['places'])
    await session.execute(delete(MediaPlace).where(MediaPlace.file_id.in_(file_ids)))


async def clear_manual_geo(session: AsyncSession, file_ids: list[int]) -> None:
    """Сброс ручной точки: удаляется manual-гео и auto-места, гео извлекается заново."""
    await session.execute(
        delete(MediaGeo).where(MediaGeo.file_id.in_(file_ids), MediaGeo.source == 'manual')
    )
    await session.execute(
        delete(MediaPlace).where(
            and_(MediaPlace.file_id.in_(file_ids), MediaPlace.source == 'auto')
        )
    )
    for file_id in file_ids:
        await queue_tasks(session, file_id, ['geo'])


async def requeue_all_places(session: AsyncSession) -> int:
    """Ставит задачу places всем файлам с media_geo (после импорта справочника)."""
    result = await session.execute(
        text(
            f"""
            INSERT INTO {_schema()}.media_analysis (file_id, kind)
            SELECT file_id, 'places' FROM {_schema()}.media_geo
            ON CONFLICT (file_id, kind) DO UPDATE SET status = 'pending', error = NULL
            """
        )
    )
    return result.rowcount
