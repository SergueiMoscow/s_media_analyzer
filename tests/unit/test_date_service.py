"""Юнит-тесты разбора даты съёмки (contracts/places.md §10)."""

from datetime import date, datetime

from services.date_service import (
    DateInfo,
    date_from_exiftool,
    parse_exif_datetime,
    parse_filename,
    parse_folder,
    parse_manual,
    resolve_date,
)


def _span(info):
    return (info.date_from, info.date_to, info.precision) if info else None


def test_parse_filename_datetime_variants():
    expected = datetime(2023, 5, 1, 12, 34, 56)
    for name in (
        '20230501_123456.jpg',
        'IMG_20230501_123456.jpg',
        'VID_20230501_123456.mp4',
        'PXL_20230501_123456789.jpg',
        'Screenshot_2023-05-01-12-34-56.png',
        '2023-05-01 12.34.56.jpg',
    ):
        info = parse_filename(name)
        assert info is not None and info.taken_at == expected, name
        assert info.precision == 'datetime'


def test_parse_filename_day_and_garbage():
    assert _span(parse_filename('IMG-20190714-WA0001.jpg')) == (
        date(2019, 7, 14),
        date(2019, 7, 14),
        'day',
    )
    assert _span(parse_filename('2019-07-14.jpg'))[2] == 'day'
    for name in ('DSC_1234.jpg', 'IMG_99999999.jpg', '20231345_123456.jpg', 'photo.jpg'):
        assert parse_filename(name) is None, name


def test_parse_folder():
    cases = {
        'Фото/2019_07_14 Турция': (date(2019, 7, 14), date(2019, 7, 14), 'day'),
        'Фото/2019/07/14': (date(2019, 7, 14), date(2019, 7, 14), 'day'),
        'Фото/2019/07': (date(2019, 7, 1), date(2019, 7, 31), 'month'),
        '2019-02 Kemer': (date(2019, 2, 1), date(2019, 2, 28), 'month'),
        'archive/2019': (date(2019, 1, 1), date(2019, 12, 31), 'year'),
        'Школа 1999-2003': None,  # год не в начале имени папки
        '1999-2003 школа': (date(1999, 1, 1), date(2003, 12, 31), 'years'),
        'Фото/разное': None,
        '': None,
    }
    for folder, expected in cases.items():
        assert _span(parse_folder(folder)) == expected, folder


def test_parse_exif():
    assert parse_exif_datetime('2023:05:01 12:30:00+03:00').taken_at == datetime(2023, 5, 1, 12, 30)
    assert parse_exif_datetime('0000:00:00 00:00:00') is None
    assert parse_exif_datetime(None) is None
    raw = {'DateTimeOriginal': '0000:00:00 00:00:00', 'CreateDate': '2020:01:02 03:04:05'}
    assert date_from_exiftool(raw).taken_at == datetime(2020, 1, 2, 3, 4, 5)


def test_parse_manual():
    assert _span(parse_manual('2025-07-01')) == (date(2025, 7, 1), date(2025, 7, 1), 'day')
    assert _span(parse_manual('2025-07')) == (date(2025, 7, 1), date(2025, 7, 31), 'month')
    assert _span(parse_manual('2025')) == (date(2025, 1, 1), date(2025, 12, 31), 'year')
    assert _span(parse_manual('2019 – 2021'))[2] == 'years'
    for bad in ('2021-2019', '2025-13', '1850', '01.07.2025', '', '3000'):
        assert parse_manual(bad) is None, bad


def test_resolve_date_priority():
    calls = []

    def exif(value):
        def loader():
            calls.append(1)
            return value

        return loader

    # Имя с точным временем — exiftool не вызывается.
    info, source = resolve_date('20230501_123456.jpg', '2019', exif({}))
    assert source == 'filename' and info.precision == 'datetime' and not calls
    # EXIF важнее даты-дня из имени и папки.
    info, source = resolve_date(
        'IMG-20190714-WA0001.jpg', '2018', exif({'DateTimeOriginal': '2019:07:13 10:00:00'})
    )
    assert source == 'exif' and info.date_from == date(2019, 7, 13)
    assert resolve_date('IMG-20190714-WA0001.jpg', '2018', exif(None))[1] == 'filename'
    assert resolve_date('DSC_1.jpg', 'Фото/2018/06', exif(None)) == (
        DateInfo(date(2018, 6, 1), date(2018, 6, 30), 'month'),
        'folder',
    )
    assert resolve_date('DSC_1.jpg', 'Фото', exif(None)) is None
