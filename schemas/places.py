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
    """Файлы: ровно одно из scanned_file_ids / catalog_file_ids (uuid каталога)."""

    scanned_file_ids: list[int] | None = Field(
        default=None, min_length=1, max_length=MAX_FILES_PER_REQUEST
    )
    catalog_file_ids: list[UUID] | None = Field(
        default=None, min_length=1, max_length=MAX_FILES_PER_REQUEST
    )

    @model_validator(mode='after')
    def _exactly_one(self):
        if (self.scanned_file_ids is None) == (self.catalog_file_ids is None):
            raise ValueError('specify exactly one of scanned_file_ids, catalog_file_ids')
        return self


class ManualPlacesRequest(FilesSelection):
    place_id: int | None  # None — сброс на авторасчёт


class ManualGeoRequest(FilesSelection):
    lat: float | None = Field(default=None, ge=-90, le=90)  # lat=lon=None — сброс
    lon: float | None = Field(default=None, ge=-180, le=180)


class UpdatedOut(BaseModel):
    updated: int
