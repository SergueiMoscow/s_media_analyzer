"""Импорт справочника мест: Natural Earth (страны, регионы) + GeoNames (города).

contracts/places.md §6. Импорт идемпотентный: UPSERT по (source, external_id),
id мест сохраняются между импортами (привязки файлов не теряются).

Файлы в каталоге ``data_dir``:
- ``ne_10m_admin_0_countries.geojson``, ``ne_10m_admin_1_states_provinces.geojson``;
- ``cities1000.zip`` (или ``cities1000.txt``);
- ``alternateNamesV2.zip`` (или ``.txt``), либо каталог ``alternatenames/`` с
  файлами стран (``TR.zip``/``TR.txt`` — тот же формат V2). Необязательно: без него у
  городов не будет ``name_ru``.
"""

import io
import json
import logging
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.orm import Session as SessionType

from common.settings import settings

logger = logging.getLogger(__name__)

COUNTRIES_FILE = 'ne_10m_admin_0_countries.geojson'
REGIONS_FILE = 'ne_10m_admin_1_states_provinces.geojson'
CITIES_BASENAME = 'cities1000'
ALT_NAMES_BASENAME = 'alternateNamesV2'
ALT_NAMES_DIR = 'alternatenames'

# Не населённые пункты как таковые: части городов, исторические, заброшенные и т.п.
EXCLUDED_FEATURE_CODES = {'PPLX', 'PPLH', 'PPLQ', 'PPLW', 'PPLCH', 'PPLA5'}
LANGS = ('ru',)  # name_en берётся из Natural Earth / поля name GeoNames

# Геометрия из GeoJSON: валидная MultiPolygon в EPSG:4326.
_GEOM_SQL = (
    'ST_Multi(ST_CollectionExtract(ST_MakeValid(ST_SetSRID(ST_GeomFromGeoJSON(:geom), 4326)), 3))'
)


@dataclass
class ImportResult:
    countries: int = 0
    regions: int = 0
    cities: int = 0
    names: int = 0


def _clean(value) -> str | None:
    if value is None:
        return None
    value = str(value).strip()
    return value or None


def _country_code(props: dict) -> str:
    for key in ('ISO_A2_EH', 'ISO_A2'):
        code = _clean(props.get(key))
        if code and len(code) == 2 and code.isalpha():
            return code.upper()
    return str(props.get('ADM0_A3')).upper()


def _read_features(path: Path) -> list[dict]:
    with path.open(encoding='utf-8') as fh:
        return json.load(fh)['features']


def _schema() -> str:
    return settings.ANALYSIS_SCHEMA


def import_countries(session: SessionType, path: Path) -> int:
    schema = _schema()
    count = 0
    for feature in _read_features(path):
        props = feature['properties']
        if feature.get('geometry') is None:
            continue
        name_en = _clean(props.get('NAME_EN')) or _clean(props.get('NAME'))
        if not name_en:
            continue
        session.execute(
            text(
                f"""
                INSERT INTO {schema}.places
                    (level, name_ru, name_en, country_code, source, external_id, population, geom)
                VALUES ('country', :name_ru, :name_en, :cc, 'naturalearth', :ext, :pop, {_GEOM_SQL})
                ON CONFLICT (source, external_id) DO UPDATE SET
                    name_ru = EXCLUDED.name_ru, name_en = EXCLUDED.name_en,
                    country_code = EXCLUDED.country_code, population = EXCLUDED.population,
                    geom = EXCLUDED.geom
                """
            ),
            {
                'name_ru': _clean(props.get('NAME_RU')),
                'name_en': name_en,
                'cc': _country_code(props),
                'ext': f"adm0:{props['ADM0_A3']}",
                'pop': int(props['POP_EST']) if props.get('POP_EST') else None,
                'geom': json.dumps(feature['geometry']),
            },
        )
        count += 1
    session.execute(
        text(
            f"""
            UPDATE {schema}.places SET country_id = id, parent_id = NULL,
                point = ST_PointOnSurface(geom)
            WHERE level = 'country'
            """
        )
    )
    return count


def import_regions(session: SessionType, path: Path) -> int:
    schema = _schema()
    count = 0
    for feature in _read_features(path):
        props = feature['properties']
        if feature.get('geometry') is None:
            continue
        name_en = _clean(props.get('name_en')) or _clean(props.get('name'))
        if not name_en:
            continue
        gn_id = props.get('gn_id')
        session.execute(
            text(
                f"""
                INSERT INTO {schema}.places
                    (level, parent_id, country_id, name_ru, name_en, country_code, source,
                     external_id, geonames_id, geom)
                SELECT 'region', c.id, c.id, :name_ru, :name_en, COALESCE(c.country_code, :cc),
                       'naturalearth', :ext, :gn_id, {_GEOM_SQL}
                FROM (SELECT 1) AS one
                LEFT JOIN {schema}.places c
                    ON c.source = 'naturalearth' AND c.external_id = :country_ext
                ON CONFLICT (source, external_id) DO UPDATE SET
                    parent_id = EXCLUDED.parent_id, country_id = EXCLUDED.country_id,
                    name_ru = EXCLUDED.name_ru, name_en = EXCLUDED.name_en,
                    country_code = EXCLUDED.country_code, geonames_id = EXCLUDED.geonames_id,
                    geom = EXCLUDED.geom
                """
            ),
            {
                'name_ru': _clean(props.get('name_ru')),
                'name_en': name_en,
                'cc': (_clean(props.get('iso_a2')) or '').upper()[:2] or 'XX',
                'ext': f"adm1:{props['adm1_code']}",
                'country_ext': f"adm0:{props.get('adm0_a3')}",
                'gn_id': int(gn_id) if gn_id and int(gn_id) > 0 else None,
                'geom': json.dumps(feature['geometry']),
            },
        )
        count += 1
    # Регион без страны по adm0_a3 — страна, покрывающая точку региона.
    session.execute(
        text(
            f"""
            UPDATE {schema}.places r SET point = ST_PointOnSurface(r.geom)
            WHERE r.level = 'region'
            """
        )
    )
    session.execute(
        text(
            f"""
            UPDATE {schema}.places r
            SET parent_id = c.id, country_id = c.id, country_code = c.country_code
            FROM {schema}.places c
            WHERE r.level = 'region' AND r.country_id IS NULL
              AND c.level = 'country' AND ST_Covers(c.geom, r.point)
            """
        )
    )
    session.execute(
        text(f"DELETE FROM {schema}.places WHERE level = 'region' AND country_id IS NULL")
    )
    return count


def _open_text(base: Path, basename: str) -> Iterator[str]:
    """Строки ``basename.txt`` из ``basename.zip`` или ``basename.txt``."""
    zip_path = base / f'{basename}.zip'
    txt_path = base / f'{basename}.txt'
    if zip_path.exists():
        with zipfile.ZipFile(zip_path) as archive:
            with archive.open(f'{basename}.txt') as raw:
                yield from io.TextIOWrapper(raw, encoding='utf-8')
    elif txt_path.exists():
        with txt_path.open(encoding='utf-8') as fh:
            yield from fh
    else:
        raise FileNotFoundError(f'Нет файла {zip_path} или {txt_path}')


def _iter_cities(base: Path) -> Iterator[tuple]:
    for line in _open_text(base, CITIES_BASENAME):
        cols = line.rstrip('\n').split('\t')
        if len(cols) < 15 or cols[6] != 'P' or cols[7] in EXCLUDED_FEATURE_CODES:
            continue
        yield (
            int(cols[0]),  # geonameid
            cols[1],  # name
            float(cols[4]),  # lat
            float(cols[5]),  # lon
            cols[8].upper(),  # country code
            int(cols[14] or 0),  # population
        )


def _copy_rows(session: SessionType, table: str, columns: str, rows) -> None:
    """COPY строк (tuple) во временную таблицу через psycopg2."""
    buffer = io.StringIO()
    for row in rows:
        buffer.write(
            '\t'.join(
                '\\N' if v is None else str(v).replace('\\', '\\\\').replace('\t', ' ') for v in row
            )
            + '\n'
        )
    buffer.seek(0)
    cursor = session.connection().connection.cursor()
    cursor.copy_expert(f'COPY {table} ({columns}) FROM STDIN', buffer)


def import_cities(session: SessionType, base: Path) -> int:
    schema = _schema()
    session.execute(
        text(
            'CREATE TEMP TABLE tmp_cities (geonameid bigint, name text, lat float8, '
            'lon float8, cc text, population bigint) ON COMMIT DROP'
        )
    )
    _copy_rows(
        session, 'tmp_cities', 'geonameid, name, lat, lon, cc, population', _iter_cities(base)
    )
    count = session.scalar(text('SELECT count(*) FROM tmp_cities')) or 0
    session.execute(
        text(
            f"""
            INSERT INTO {schema}.places
                (level, name_en, country_code, source, external_id, geonames_id, population,
                 point)
            SELECT 'city', name, cc, 'geonames', geonameid::text, geonameid, population,
                   ST_SetSRID(ST_MakePoint(lon, lat), 4326)
            FROM tmp_cities
            ON CONFLICT (source, external_id) DO UPDATE SET
                name_en = EXCLUDED.name_en, country_code = EXCLUDED.country_code,
                population = EXCLUDED.population, point = EXCLUDED.point,
                parent_id = NULL, country_id = NULL
            """
        )
    )
    # Удалённые из выгрузки города.
    session.execute(
        text(
            f"""
            DELETE FROM {schema}.places p
            WHERE p.level = 'city' AND p.source = 'geonames'
              AND NOT EXISTS (SELECT 1 FROM tmp_cities t WHERE t.geonameid = p.geonames_id)
            """
        )
    )
    _link_cities(session)
    return count


def _link_cities(session: SessionType) -> None:
    """Родитель города: регион по полигону → ближайший регион → страна (полигон/код)."""
    schema = _schema()
    fallback_m = settings.PLACES_BORDER_FALLBACK_KM * 1000
    session.execute(
        text(
            f"""
            UPDATE {schema}.places c SET parent_id = r.id, country_id = r.country_id
            FROM {schema}.places r
            WHERE c.level = 'city' AND c.parent_id IS NULL
              AND r.level = 'region' AND ST_Covers(r.geom, c.point)
            """
        )
    )
    # Прибрежные города вне сглаженного полигона — ближайший регион в пределах fallback.
    session.execute(
        text(
            f"""
            UPDATE {schema}.places c SET parent_id = n.region_id, country_id = n.country_id
            FROM (
                SELECT city.id AS city_id, near.id AS region_id, near.country_id
                FROM {schema}.places city
                CROSS JOIN LATERAL (
                    SELECT r.id, r.country_id, r.geom
                    FROM {schema}.places r
                    WHERE r.level = 'region'
                    ORDER BY r.geom <-> city.point
                    LIMIT 1
                ) AS near
                WHERE city.level = 'city' AND city.parent_id IS NULL
                  AND ST_DWithin(near.geom::geography, city.point::geography, :fallback_m)
            ) AS n
            WHERE c.id = n.city_id
            """
        ),
        {'fallback_m': fallback_m},
    )
    # Нет регионов (мелкие страны) — страна по полигону или по коду.
    session.execute(
        text(
            f"""
            UPDATE {schema}.places c SET parent_id = k.id, country_id = k.id
            FROM {schema}.places k
            WHERE c.level = 'city' AND c.parent_id IS NULL
              AND k.level = 'country' AND ST_Covers(k.geom, c.point)
            """
        )
    )
    session.execute(
        text(
            f"""
            UPDATE {schema}.places c SET parent_id = k.id, country_id = k.id
            FROM {schema}.places k
            WHERE c.level = 'city' AND c.parent_id IS NULL
              AND k.level = 'country' AND k.country_code = c.country_code
            """
        )
    )
    session.execute(
        text(f"DELETE FROM {schema}.places WHERE level = 'city' AND country_id IS NULL")
    )


def _alt_name_sources(base: Path) -> list[Iterator[str]]:
    if (base / f'{ALT_NAMES_BASENAME}.zip').exists() or (
        base / f'{ALT_NAMES_BASENAME}.txt'
    ).exists():
        return [_open_text(base, ALT_NAMES_BASENAME)]
    country_dir = base / ALT_NAMES_DIR
    if not country_dir.is_dir():
        return []
    sources = []
    for path in sorted(country_dir.iterdir()):
        if path.suffix in ('.zip', '.txt') and path.stem.isalpha() and len(path.stem) == 2:
            sources.append(_open_text(country_dir, path.stem))
    return sources


def collect_alt_names(lines: Iterator[str], wanted: set[int]) -> dict[tuple[int, str], str]:
    """Лучшее имя на (geonameid, язык) для языков LANGS.

    Пропускаются разговорные и исторические; приоритет: isPreferredName, затем
    isShortName, затем первое встреченное.
    """
    best: dict[tuple[int, str], tuple[tuple[int, int], str]] = {}
    for line in lines:
        cols = line.rstrip('\n').split('\t')
        if len(cols) < 4 or cols[2] not in LANGS:
            continue
        try:
            geonameid = int(cols[1])
        except ValueError:
            continue
        if geonameid not in wanted:
            continue
        flags = [len(cols) > idx and cols[idx] == '1' for idx in range(4, 8)]
        is_preferred, is_short, is_colloquial, is_historic = flags
        if is_colloquial or is_historic:
            continue
        name = cols[3].strip()
        if not name:
            continue
        rank = (int(is_preferred), int(is_short))
        key = (geonameid, cols[2])
        if key not in best or rank > best[key][0]:
            best[key] = (rank, name)
    return {key: value[1] for key, value in best.items()}


def import_alt_names(session: SessionType, base: Path) -> int:
    schema = _schema()
    sources = _alt_name_sources(base)
    if not sources:
        logger.warning('alternateNames не найдены в %s — name_ru у городов не будет', base)
        return 0
    wanted = set(
        session.execute(
            text(f'SELECT geonames_id FROM {schema}.places WHERE geonames_id IS NOT NULL')
        ).scalars()
    )
    names: dict[tuple[int, str], str] = {}
    for lines in sources:
        names.update(collect_alt_names(lines, wanted))

    session.execute(
        text('CREATE TEMP TABLE tmp_alt (geonameid bigint, lang text, name text) ON COMMIT DROP')
    )
    _copy_rows(
        session,
        'tmp_alt',
        'geonameid, lang, name',
        ((gid, lang, name) for (gid, lang), name in names.items()),
    )
    # Города: name_ru — из alternateNames (name_en — поле name GeoNames).
    session.execute(
        text(
            f"""
            UPDATE {schema}.places p SET name_ru = t.name
            FROM tmp_alt t
            WHERE p.geonames_id = t.geonameid AND t.lang = 'ru' AND p.source = 'geonames'
            """
        )
    )
    # Регионы Natural Earth: дополняем только пустое name_ru.
    session.execute(
        text(
            f"""
            UPDATE {schema}.places p SET name_ru = t.name
            FROM tmp_alt t
            WHERE p.geonames_id = t.geonameid AND t.lang = 'ru'
              AND p.source = 'naturalearth' AND p.name_ru IS NULL
            """
        )
    )
    return len(names)


def import_gazetteer(session: SessionType, data_dir: str | Path) -> ImportResult:
    """Полный импорт справочника в одной транзакции."""
    base = Path(data_dir)
    if not base.is_dir():
        raise FileNotFoundError(f'Каталог данных мест не найден: {base}')
    session.execute(text(f'SET LOCAL search_path TO {_schema()}, public'))
    result = ImportResult()
    result.countries = import_countries(session, base / COUNTRIES_FILE)
    logger.info('страны: %s', result.countries)
    result.regions = import_regions(session, base / REGIONS_FILE)
    logger.info('регионы: %s', result.regions)
    result.cities = import_cities(session, base)
    logger.info('города: %s', result.cities)
    result.names = import_alt_names(session, base)
    logger.info('альтернативные имена: %s', result.names)
    session.execute(text(f'ANALYZE {_schema()}.places'))
    return result
