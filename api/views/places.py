"""Эндпоинты мест (contracts/places.md §5)."""

from uuid import UUID

from fastapi import APIRouter, Depends, Query

from api.deps import (
    get_scanned_by_catalog_in_scope_or_404,
    get_scanned_in_scope_or_404,
    get_scope,
    get_session,
    require_api_key,
)
from common.exceptions import BadRequest, NotFound
from repositories.annotations import get_file_annotations
from repositories.dates import dates_by_files, set_manual_dates
from repositories.persons import get_names_map
from repositories.places import (
    clear_manual_geo,
    files_by_paths,
    files_in_scope_or_none,
    get_ancestors,
    get_file_places,
    get_place,
    list_place_files,
    list_places_with_files,
    search_gazetteer,
    set_manual_geo,
    set_manual_places,
)
from repositories.scope import Scope
from schemas.annotations import AnnotationsOut, FaceRefOut, FileAnnotationsOut, MediaDateOut
from schemas.common import Page
from schemas.places import (
    FilePlaceOut,
    FilePlacesOut,
    FilesSelection,
    ManualDateRequest,
    ManualGeoRequest,
    ManualPlacesRequest,
    PlaceDetailOut,
    PlaceFileOut,
    PlaceLevel,
    PlaceOut,
    PlaceSearchItem,
    PlaceSearchResult,
    PlaceWithFilesOut,
    UpdatedOut,
)
from services.date_service import parse_manual

router = APIRouter(dependencies=[Depends(require_api_key)])


def _display_name(place) -> str:
    return place.name_ru or place.name_en


def place_path(chain) -> str:
    """Путь «страна / регион / город» без повторов подряд
    («Буэнос-Айрес / Буэнос-Айрес» → «Буэнос-Айрес»)."""
    names: list[str] = []
    for item in chain:
        name = _display_name(item)
        if not names or names[-1].casefold() != name.casefold():
            names.append(name)
    return ' / '.join(names)


def _place_not_found() -> NotFound:
    return NotFound(error_code='not_found', error_message='Place not found')


@router.get('/places', response_model=Page[PlaceWithFilesOut])
async def places_list(
    session=Depends(get_session),
    level: PlaceLevel | None = None,
    parent_id: int | None = None,
    include_unindexed: bool = False,
    limit: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    scope: Scope = Depends(get_scope),
):
    rows, total = await list_places_with_files(
        session,
        level=level,
        parent_id=parent_id,
        scope=scope,
        catalog_only=not include_unindexed,
        limit=limit,
        offset=offset,
    )
    items = [
        PlaceWithFilesOut(
            **PlaceOut.model_validate(row['place']).model_dump(),
            files_count=row['files_count'],
            cover=row['cover'],
        )
        for row in rows
    ]
    return Page(items=items, total=total, limit=limit, offset=offset)


@router.get('/places/search', response_model=PlaceSearchResult)
async def places_search(
    q: str = Query(min_length=2, max_length=100),
    level: PlaceLevel | None = None,
    limit: int = Query(default=20, ge=1, le=100),
    session=Depends(get_session),
):
    places = await search_gazetteer(session, q, level=level, limit=limit)
    items = []
    for place in places:
        chain = [*await get_ancestors(session, place), place]
        items.append(
            PlaceSearchItem(
                **PlaceOut.model_validate(place).model_dump(),
                path=place_path(chain),
            )
        )
    return PlaceSearchResult(items=items)


@router.get('/places/{place_id}', response_model=PlaceDetailOut)
async def place_detail(place_id: int, session=Depends(get_session)):
    place = await get_place(session, place_id)
    if place is None:
        raise _place_not_found()
    ancestors = await get_ancestors(session, place)
    return PlaceDetailOut(
        **PlaceOut.model_validate(place).model_dump(),
        ancestors=[PlaceOut.model_validate(p) for p in ancestors],
    )


@router.get('/places/{place_id}/files', response_model=Page[PlaceFileOut])
async def place_files(
    place_id: int,
    session=Depends(get_session),
    include_unindexed: bool = False,
    limit: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    scope: Scope = Depends(get_scope),
):
    if await get_place(session, place_id) is None:
        raise _place_not_found()
    rows, total = await list_place_files(
        session,
        place_id,
        scope=scope,
        catalog_only=not include_unindexed,
        limit=limit,
        offset=offset,
    )
    return Page(items=rows, total=total, limit=limit, offset=offset)


async def _file_places_out(session, file_id: int) -> FilePlacesOut:
    rows = await get_file_places(session, file_id)
    items = [
        FilePlaceOut(**PlaceOut.model_validate(place).model_dump(), source=source)
        for place, source in rows
    ]
    return FilePlacesOut(items=items, manual=any(item.source == 'manual' for item in items))


@router.get('/scanned-files/{file_id}/places', response_model=FilePlacesOut)
async def scanned_file_places(
    file_id: int, session=Depends(get_session), scope: Scope = Depends(get_scope)
):
    await get_scanned_in_scope_or_404(session, file_id, scope)
    return await _file_places_out(session, file_id)


@router.get('/catalog-files/{catalog_file_id}/places', response_model=FilePlacesOut)
async def catalog_file_places(
    catalog_file_id: UUID, session=Depends(get_session), scope: Scope = Depends(get_scope)
):
    scanned = await get_scanned_by_catalog_in_scope_or_404(session, catalog_file_id, scope)
    return await _file_places_out(session, scanned.id)


async def _checked_file_ids(session, body: FilesSelection, scope: Scope) -> tuple[list[int], int]:
    """(id файлов, число пропущенных). Path-выбор пропускает непросканированные файлы;
    id-выбор требует существования всех (иначе 404)."""
    if body.filenames is not None:
        if scope is not None and body.storage_id not in scope:
            raise NotFound(error_code='not_found', error_message='File not found')
        return await files_by_paths(
            session,
            storage_id=body.storage_id,
            folder_path=body.folder_path,
            filenames=body.filenames,
        )
    checked = await files_in_scope_or_none(
        session,
        scope,
        scanned_file_ids=body.scanned_file_ids,
        catalog_file_ids=body.catalog_file_ids,
    )
    if checked is None:
        raise NotFound(error_code='not_found', error_message='File not found')
    return checked, 0


@router.put('/scanned-files/places', response_model=UpdatedOut)
async def scanned_files_set_places(
    body: ManualPlacesRequest, session=Depends(get_session), scope: Scope = Depends(get_scope)
):
    file_ids, skipped = await _checked_file_ids(session, body, scope)
    if body.place_ids is not None:
        place_ids = body.place_ids
    elif body.place_id is not None:
        place_ids = [body.place_id]
    else:
        place_ids = []
    places = []
    for place_id in dict.fromkeys(place_ids):
        place = await get_place(session, place_id)
        if place is None:
            raise _place_not_found()
        places.append(place)
    await set_manual_places(session, file_ids, places)
    await session.commit()
    return UpdatedOut(updated=len(file_ids), skipped=skipped)


@router.put('/scanned-files/geo', response_model=UpdatedOut)
async def scanned_files_set_geo(
    body: ManualGeoRequest, session=Depends(get_session), scope: Scope = Depends(get_scope)
):
    if (body.lat is None) != (body.lon is None):
        raise BadRequest(
            error_code='incorrect_data', error_message='lat and lon must be set together'
        )
    file_ids, skipped = await _checked_file_ids(session, body, scope)
    if body.lat is None:
        await clear_manual_geo(session, file_ids)
    else:
        await set_manual_geo(session, file_ids, body.lat, body.lon)
    await session.commit()
    return UpdatedOut(updated=len(file_ids), skipped=skipped)


@router.post('/scanned-files/annotations', response_model=AnnotationsOut)
async def scanned_files_annotations(
    body: FilesSelection, session=Depends(get_session), scope: Scope = Depends(get_scope)
):
    """Места и люди (лица) файлов одним запросом — для индикации на карточках."""
    file_ids, _ = await _checked_file_ids(session, body, scope)
    rows = await get_file_annotations(session, file_ids)
    person_ids = {
        face.person_id for row in rows for face in row['faces'] if face.person_id is not None
    }
    names = await get_names_map(session, person_ids)
    dates = await dates_by_files(session, file_ids)
    items = []
    for row in rows:
        scanned = row['scanned_file']
        places = [
            FilePlaceOut(**PlaceOut.model_validate(place).model_dump(), source=source)
            for place, source in row['places']
        ]
        faces = [
            FaceRefOut(
                id=face.id,
                person_id=face.person_id,
                person_name=names.get(face.person_id),
                has_crop=face.crop_path is not None,
            )
            for face in row['faces']
        ]
        items.append(
            FileAnnotationsOut(
                scanned_file_id=scanned.id,
                catalog_file_id=scanned.catalog_file_id,
                filename=scanned.filename,
                places=places,
                faces=faces,
                faces_count=len(faces),
                date=(
                    MediaDateOut.model_validate(dates[scanned.id]) if scanned.id in dates else None
                ),
            )
        )
    return AnnotationsOut(items=items)


@router.put('/scanned-files/dates', response_model=UpdatedOut)
async def scanned_files_set_dates(
    body: ManualDateRequest, session=Depends(get_session), scope: Scope = Depends(get_scope)
):
    """Ручная дата съёмки (полная, месяц, год, диапазон лет) или сброс (null)."""
    info = None
    if body.date is not None:
        info = parse_manual(body.date)
        if info is None:
            raise BadRequest(
                error_code='incorrect_data',
                error_message='date: YYYY-MM-DD | YYYY-MM | YYYY | YYYY-YYYY',
            )
    file_ids, skipped = await _checked_file_ids(session, body, scope)
    await set_manual_dates(session, file_ids, info)
    await session.commit()
    return UpdatedOut(updated=len(file_ids), skipped=skipped)
