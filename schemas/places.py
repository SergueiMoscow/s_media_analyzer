"""Схемы мест (contracts/places.md §5)."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

PlaceLevel = Literal['country', 'region', 'city']
PlaceSource = Literal['auto', 'manual']

MAX_FILES_PER_REQUEST = 1000


class PlaceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    place_id: int
    level: PlaceLevel
    name_ru: str | None
    name_en: str
    country_code: str
    parent_id: int | None


class PlaceCover(BaseModel):
    scanned_file_id: int
    catalog_file_id: UUID | None


class PlaceWithFilesOut(PlaceOut):
    files_count: int
    cover: PlaceCover


class PlaceSearchItem(PlaceOut):
    path: str


class PlaceSearchResult(BaseModel):
    items: list[PlaceSearchItem]


class PlaceDetailOut(PlaceOut):
    ancestors: list[PlaceOut]


class PlaceFileOut(BaseModel):
    scanned_file_id: int
    catalog_file_id: UUID | None
    kind: str  # image / video
    taken_at: datetime | None
    source: PlaceSource


class FilePlaceOut(PlaceOut):
    source: PlaceSource


class FilePlacesOut(BaseModel):
    items: list[FilePlaceOut]
    manual: bool


class FilesSelection(BaseModel):
    """Файлы: ровно одно из scanned_file_ids / catalog_file_ids (uuid каталога) /
    storage_id+folder_path+filenames (пути в браузере хранилища)."""

    scanned_file_ids: list[int] | None = Field(
        default=None, min_length=1, max_length=MAX_FILES_PER_REQUEST
    )
    catalog_file_ids: list[UUID] | None = Field(
        default=None, min_length=1, max_length=MAX_FILES_PER_REQUEST
    )
    storage_id: UUID | None = None
    folder_path: str = ''
    filenames: list[str] | None = Field(
        default=None, min_length=1, max_length=MAX_FILES_PER_REQUEST
    )

    @model_validator(mode='after')
    def _exactly_one(self):
        modes = (
            self.scanned_file_ids is not None,
            self.catalog_file_ids is not None,
            self.filenames is not None,
        )
        if sum(modes) != 1:
            raise ValueError('specify exactly one of scanned_file_ids, catalog_file_ids, filenames')
        if self.filenames is not None and self.storage_id is None:
            raise ValueError('storage_id is required with filenames')
        # Как в сканере: путь папки без ведущих/завершающих '/'.
        self.folder_path = self.folder_path.strip('/')
        return self


class ManualPlacesRequest(FilesSelection):
    place_id: int | None = None  # одиночный выбор (лайтбокс); None — сброс на авторасчёт
    place_ids: list[int] | None = None  # мультивыбор; [] — сброс на авторасчёт

    @model_validator(mode='after')
    def _one_place_mode(self):
        # Ровно одно поле должно быть передано явно: случайный запрос без мест
        # не должен молча сбрасывать ручные привязки.
        given = {'place_id', 'place_ids'} & self.model_fields_set
        if len(given) != 1:
            raise ValueError('specify exactly one of place_id, place_ids')
        return self


class ManualGeoRequest(FilesSelection):
    lat: float | None = Field(default=None, ge=-90, le=90)  # lat=lon=None — сброс
    lon: float | None = Field(default=None, ge=-180, le=180)


class ManualDateRequest(FilesSelection):
    # '2025-07-01' | '2025-07' | '2025' | '2019-2021'; null — сброс на авторасчёт.
    # Поле обязательно (явный null), чтобы случайный запрос не сбрасывал даты.
    date: str | None


class UpdatedOut(BaseModel):
    updated: int
    skipped: int = 0  # файлы, отсутствующие в реестре (path-выбор); для id-выбора 0
