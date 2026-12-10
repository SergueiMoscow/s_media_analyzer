"""Дата съёмки: EXIF, имя файла, папка, ручной ввод (contracts/places.md §10).

Дата хранится интервалом [date_from, date_to] с точностью ``precision``:
``datetime`` (известно время), ``day``, ``month``, ``year``, ``years`` (диапазон лет).
``taken_at`` — локальное время съёмки без часового пояса (как в EXIF), если известно.
"""

import calendar
import json
import re
import subprocess
from dataclasses import dataclass
from datetime import date, datetime, timedelta

EXIFTOOL_TIMEOUT_SEC = 60
MIN_YEAR = 1900
PRECISIONS = ('datetime', 'day', 'month', 'year', 'years')

_YEAR = r'(19\d\d|20\d\d)'


@dataclass(frozen=True)
class DateInfo:
    date_from: date
    date_to: date
    precision: str
    taken_at: datetime | None = None


def _max_date() -> date:
    return date.today() + timedelta(days=1)


def _valid_year(year: int) -> bool:
    return MIN_YEAR <= year <= _max_date().year


def _day(year: int, month: int, day: int) -> DateInfo | None:
    try:
        value = date(year, month, day)
    except ValueError:
        return None
    if not _valid_year(year) or value > _max_date():
        return None
    return DateInfo(value, value, 'day')


def _datetime(year, month, day, hour, minute, second) -> DateInfo | None:
    try:
        value = datetime(year, month, day, hour, minute, second)
    except ValueError:
        return None
    if not _valid_year(year) or value.date() > _max_date():
        return None
    return DateInfo(value.date(), value.date(), 'datetime', value)


def _month(year: int, month: int) -> DateInfo | None:
    if not 1 <= month <= 12 or not _valid_year(year):
        return None
    last = calendar.monthrange(year, month)[1]
    return DateInfo(date(year, month, 1), date(year, month, last), 'month')


def _year(year: int) -> DateInfo | None:
    if not _valid_year(year):
        return None
    return DateInfo(date(year, 1, 1), date(year, 12, 31), 'year')


def _years(first: int, last: int) -> DateInfo | None:
    if not (_valid_year(first) and _valid_year(last)) or first >= last:
        return None
    return DateInfo(date(first, 1, 1), date(last, 12, 31), 'years')


# --- EXIF -------------------------------------------------------------------

_EXIF_RE = re.compile(r'^(\d{4})[:\-](\d\d)[:\-](\d\d)[ T](\d\d):(\d\d):(\d\d)')


def parse_exif_datetime(value) -> DateInfo | None:
    """'2023:05:01 12:30:00' (часовой пояс/доли секунды игнорируются)."""
    if not value:
        return None
    match = _EXIF_RE.match(str(value).strip())
    if not match:
        return None
    return _datetime(*(int(g) for g in match.groups()))


def date_from_exiftool(raw: dict | None) -> DateInfo | None:
    if not raw:
        return None
    for key in ('DateTimeOriginal', 'CreateDate', 'MediaCreateDate'):
        info = parse_exif_datetime(raw.get(key))
        if info is not None:
            return info
    return None


def run_exiftool_dates(path: str) -> dict | None:
    cmd = ['exiftool', '-j', '-DateTimeOriginal', '-CreateDate', '-MediaCreateDate', path]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=EXIFTOOL_TIMEOUT_SEC, check=False
        )
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None
    return data[0] if data else None


# --- имя файла --------------------------------------------------------------

# 20230501_123456, IMG_20230501_123456, PXL_20230501_123456789, VID-20230501-123456
_NAME_COMPACT_DT = re.compile(
    rf'(?<!\d){_YEAR}(\d\d)(\d\d)[_\-T ](\d\d)(\d\d)(\d\d)\d{{0,3}}(?!\d)'
)
# 2019-07-14 18.23.45, Screenshot_2019-07-14-18-23-45
_NAME_DASHED_DT = re.compile(
    rf'(?<!\d){_YEAR}-(\d\d)-(\d\d)[ _\-T](\d\d)[.\-_:](\d\d)[.\-_:](\d\d)(?!\d)'
)
# IMG-20190714-WA0001, 2019-07-14
_NAME_COMPACT_D = re.compile(rf'(?<!\d){_YEAR}(\d\d)(\d\d)(?!\d)')
_NAME_DASHED_D = re.compile(rf'(?<!\d){_YEAR}[-_.](\d\d)[-_.](\d\d)(?!\d)')


def parse_filename(filename: str) -> DateInfo | None:
    stem = filename.rsplit('.', 1)[0]
    for pattern in (_NAME_COMPACT_DT, _NAME_DASHED_DT):
        for match in pattern.finditer(stem):
            info = _datetime(*(int(g) for g in match.groups()))
            if info is not None:
                return info
    for pattern in (_NAME_COMPACT_D, _NAME_DASHED_D):
        for match in pattern.finditer(stem):
            info = _day(*(int(g) for g in match.groups()))
            if info is not None:
                return info
    return None


# --- папка ------------------------------------------------------------------

_SEG_YEARS = re.compile(rf'^{_YEAR}\s*[-–—]\s*{_YEAR}(?!\d)')
_SEG_DAY = re.compile(rf'^{_YEAR}[_.\- ]?(\d\d)[_.\- ]?(\d\d)(?!\d)')
_SEG_MONTH = re.compile(rf'^{_YEAR}[_.\- ](\d\d)(?!\d)')
_SEG_YEAR = re.compile(rf'^{_YEAR}(?!\d)')
_SEG_NUM2 = re.compile(r'^(\d\d)(?!\d)')


def _parse_segment(segment: str, parent: DateInfo | None) -> DateInfo | None:
    """Дата из имени папки; «07» под «2019» → месяц, «14» под «2019/07» → день."""
    segment = segment.strip()
    if match := _SEG_YEARS.match(segment):
        return _years(int(match.group(1)), int(match.group(2)))
    if match := _SEG_DAY.match(segment):
        info = _day(*(int(g) for g in match.groups()))
        if info is not None:
            return info
    if match := _SEG_MONTH.match(segment):
        info = _month(int(match.group(1)), int(match.group(2)))
        if info is not None:
            return info
    if match := _SEG_YEAR.match(segment):
        return _year(int(match.group(1)))
    if parent is not None and (match := _SEG_NUM2.match(segment)):
        number = int(match.group(1))
        if parent.precision == 'year':
            return _month(parent.date_from.year, number)
        if parent.precision == 'month':
            return _day(parent.date_from.year, parent.date_from.month, number)
    return None


def parse_folder(folder_path: str) -> DateInfo | None:
    """Самая глубокая папка с датой (2019/07/14, 2019_07_14 Турция, 2019/07, 2019)."""
    result: DateInfo | None = None
    for segment in (s for s in folder_path.split('/') if s):
        info = _parse_segment(segment, result)
        if info is not None:
            result = info
    return result


# --- ручной ввод ------------------------------------------------------------

_MANUAL_YEARS = re.compile(rf'^{_YEAR}\s*[-–—]\s*{_YEAR}$')
_MANUAL_DAY = re.compile(rf'^{_YEAR}-(\d\d)-(\d\d)$')
_MANUAL_MONTH = re.compile(rf'^{_YEAR}-(\d\d)$')
_MANUAL_YEAR = re.compile(rf'^{_YEAR}$')


def parse_manual(value: str) -> DateInfo | None:
    """'2025-07-01' | '2025-07' | '2025' | '2019-2021'."""
    value = value.strip()
    if match := _MANUAL_YEARS.match(value):
        return _years(int(match.group(1)), int(match.group(2)))
    if match := _MANUAL_DAY.match(value):
        return _day(*(int(g) for g in match.groups()))
    if match := _MANUAL_MONTH.match(value):
        return _month(int(match.group(1)), int(match.group(2)))
    if match := _MANUAL_YEAR.match(value):
        return _year(int(match.group(1)))
    return None


def resolve_date(filename: str, folder_path: str, exif_raw_loader) -> tuple[DateInfo, str] | None:
    """Дата по приоритету EXIF → имя файла → папка: (дата, источник).

    ``exif_raw_loader()`` вызывается, только если имя файла не дало точного времени
    (у имён вида YYYYMMDD_HHmmss EXIF совпадает — exiftool не запускаем).
    """
    by_name = parse_filename(filename)
    if by_name is not None and by_name.precision == 'datetime':
        return by_name, 'filename'
    by_exif = date_from_exiftool(exif_raw_loader())
    if by_exif is not None:
        return by_exif, 'exif'
    if by_name is not None:
        return by_name, 'filename'
    by_folder = parse_folder(folder_path)
    if by_folder is not None:
        return by_folder, 'folder'
    return None
