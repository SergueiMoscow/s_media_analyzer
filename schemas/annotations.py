"""Аннотации файлов для карточек: места + люди (лица)."""

from uuid import UUID

from pydantic import BaseModel

from schemas.places import FilePlaceOut


class FaceRefOut(BaseModel):
    """Краткая ссылка на лицо для кружка-thumbnail на карточке."""

    id: int
    person_id: UUID | None
    person_name: str | None
    has_crop: bool


class FileAnnotationsOut(BaseModel):
    scanned_file_id: int
    catalog_file_id: UUID | None
    filename: str
    places: list[FilePlaceOut]
    faces: list[FaceRefOut]
    faces_count: int


class AnnotationsOut(BaseModel):
    items: list[FileAnnotationsOut]
