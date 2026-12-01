"""Интеграционные тесты фильтров списка scanned-files."""
import pytest

from db.connector import AsyncSession
from repositories.scanned_files import list_files
from services.scanner import scan_folder


@pytest.mark.usefixtures('apply_migrations')
async def test_list_files_filters_by_filename(scan_dirs):
    storage_id, photos, _ = scan_dirs
    (photos / 'trip').mkdir()
    (photos / 'trip' / 'a.jpg').write_bytes(b'fake')
    (photos / 'trip' / 'b.jpg').write_bytes(b'fake')
    (photos / 'a.jpg').write_bytes(b'fake')

    async with AsyncSession() as session:
        await scan_folder(session, storage_id)

        files, total = await list_files(
            session, storage_id=storage_id, folder_path='trip', filename='a.jpg'
        )
        assert total == 1
        assert files[0].folder_path == 'trip'
        assert files[0].filename == 'a.jpg'

        files, total = await list_files(session, storage_id=storage_id, filename='a.jpg')
        assert total == 2

        _, total = await list_files(
            session, storage_id=storage_id, folder_path='trip', filename='missing.jpg'
        )
        assert total == 0
