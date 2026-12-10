"""Аннотации файлов для карточек: места + люди (лица)."""

from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from schemas.places import FilePlaceOut


class FaceRefOut(BaseModel):
    """Краткая ссылка на лицо для кружка-thumbnail на карточке."""

    id: int
    person_id: UUID | None
    person_name: str | None
    has_crop: bool


class MediaDateOut(BaseModel):
    """Дата съёмки: интервал [date_from, date_to] с точностью precision."""

    model_config = ConfigDict(from_attributes=True)

    date_from: date
    date_to: date
    taken_at: datetime | None  # локальное время без пояса, если известно
    precision: Literal['datetime', 'day', 'month', 'year', 'years']
    source: Literal['manual', 'exif', 'filename', 'folder']


class FileAnnotationsOut(BaseModel):
    scanned_file_id: int
    catalog_file_id: UUID | None
    filename: str
    places: list[FilePlaceOut]
    faces: list[FaceRefOut]
    faces_count: int
    date: MediaDateOut | None


class AnnotationsOut(BaseModel):
    items: list[FileAnnotationsOut]
