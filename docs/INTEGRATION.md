# INTEGRATION.md — интеграция s_media_analyzer с комплексом s_media

Документ фиксирует, как `s_media_analyzer` встраивается в комплекс `s_media`
(GitHub-пользователь `SergueiMoscow`) и где реализация расходится с ТЗ.
Составлен по итогам изучения репозиториев `s_media_service` и `s_media_api`
(локальные копии в `~/Projects/s_media/`).

---

## Обновление (ТЗ v2, файл `_02.md`)

- Анализатор **не читает** таблицу `files` каталога: он сканирует директории
  (`SCAN_ROOTS`: storage_id → путь) и ведёт собственный реестр
  `analysis.scanned_files`; `catalog_file_id` — связь с каталогом без FK.
- `file_id` в `media_analysis`/`faces`/`media_geo` — `bigint` → `scanned_files.id`.
- Вырезки лиц пишутся в `FACES_DIR` (атомарно, `crop_path`), в каталоги с фото
  ничего не пишется.
- Одному человеку можно дать **несколько имён**: `person_refs` (идентичность) +
  `person_names` (алиасы). Эндпоинты `POST/DELETE /people/{id}/names`.
- Ручное имя лица (`PATCH /faces/{id}` с `person_id`) ставит лицу `confirmed` и
  создаёт эталон лица; `POST /clusters/{id}/assign` **переназначает** кластер
  (переименование, другого `person_id` не отвергает).
- Схема каталога настраивается `CATALOG_SCHEMA` (по ТЗ `public`, в s_media_service
  фактически `main` — расхождение, см. `env.example`).
- Сверка с каталогом — `POST /admin/reconcile-catalog` (раздел 9.7 ТЗ).

---

## 1. Таблица файлов s_media_service

В ТЗ таблица названа `public.media_files(id)`. **Реально это `files`**, и она
находится в схеме, задаваемой `DATABASE_SCHEMA` у s_media_service (в его `.env`
это `main`).

| Параметр | ТЗ | Реальность |
| --- | --- | --- |
| Имя таблицы | `media_files` | `files` |
| Схема | `public` | настраиваемая, в `.env` s_media_service — `main` |
| Тип PK | `bigint` | **UUID** (`sa.Uuid()`) |
| Колонка пути | `path` | `name` — **полный абсолютный путь** |
| mime | `mime` | отсутствует |
| размер | `size` | `size` (`integer`) |
| mtime | `mtime` | отсутствует; есть `created` (ctime файла) |

Используемые анализатором колонки `files`:

- `id` (UUID, PK) — тот же идентификатор, что отдаёт фронту/API;
- `name` (text/255) — **полный путь к файлу на диске**;
- `type` (text, ≤4) — расширение без точки (`jpg`, `mp4`, …) — по нему
  определяется «изображение/видео»;
- `status` (text) — «на странице каталога»: сверка считает файл в каталоге
  только при `status = 'active'` (см. ниже);
- `size`, `created`, `created_at`, `is_public`, `note`.

Выводы для кода:

- `file_id` во всех таблицах анализатора — **UUID** (не `bigint`);
- «это изображение/видео» определяем по `files.type` (расширение);
- абсолютный путь читаем напрямую из `files.name`;
- «в каталоге» = запись есть **и** `status = 'active'`. Неактивные/убранные
  файлы не привязываются сверкой, а существующая связь счищается. Для ручной
  очистки связи по `catalog_file_id` есть `DELETE /catalog-files/{id}/link`
  (идемпотентно, ответ `{"unlinked": N}`).

## 2. Построение абсолютного пути файла

Корневой каталог хранилища — `storages.path`. Но файловая запись уже содержит
полный путь: `files.name = <storages.path>/<относительный путь>` (см.
`repositories/catalog.py::create_file` — туда передаётся `os.path.join(storage.path,
folder_path, filename)`).

Поэтому анализатору **не нужно** конкатенировать корень и относительный путь —
он читает `files.name`. Переменная `MEDIA_ROOT` оставлена для health-check и
для read-only монтирования каталога в контейнер.

## 3. Стек и стиль (перенято из s_media_service)

- **ORM/драйвер:** SQLAlchemy 2.x, **async** (`postgresql+asyncpg`) — как в
  s_media_service; паттерн `DatabaseConnector` + `AsyncSession` (контекстный
  менеджер). Синхронный движок оставлен для Alembic/тестов.
- **Структура проекта:** `api/`, `common/`, `db/`, `repositories/`, `schemas/`,
  `services/`, `tests/`, `alembic/` — **совпадает с s_media_service/шаблоном**,
  а не с пакетом `app/` из раздела 4 ТЗ.
- **Конфигурация:** pydantic-settings, файл `.env`. В ТЗ имена `DATABASE_URL`,
  `API_KEY` и т.д.; в s_media_service — `DB_DSN`, `KEY`. Используем имена ТЗ,
  маппинг: `DATABASE_URL ↔ DB_DSN`, `API_KEY ↔ KEY`, `ANALYSIS_SCHEMA ↔ DATABASE_SCHEMA`.
- **Формат ошибок:** `{"error": {"error_code": ..., "error_message": ...}}`
  (исключения `BadRequest`/`NotFound`/`NotAllowed`/`InternalServerError` из
  `common/exceptions.py`).
- **Префикс URL:** глобального `/api/v1` в комплексе **нет** — обычные пути
  (`/catalog`, `/storages`, …). Эндпоинты анализатора идут без `/api/v1`.
- **Аутентификация:** s_media_service использует заголовок `X-USER-ID` (UUID) и
  поле `key` в теле на запись; глобального API-key middleware нет. Анализатор
  вводит заголовок `X-API-Key` (`API_KEY`) — **расхождение с существующим
  стилем**, требуется доработка в s_media_api при проксировании.

## 4. Как s_media_api находит узлы и ходит в сервис

- Узлы хранятся в Django-модели `Server` (`url`, `name`, `can_add`).
- Проксирование — `requests` на `{server.url}/<путь>` с заголовками `X-USER-ID`
  и `X-REQUEST-ID` (см. `s_media_proxy/proxy_view_mixin.py`).
- Следствие: анализатор вызывается напрямую по `{server.url}/...`, без `/api/v1`,
  и должен принимать `X-USER-ID` (для совместимости) наравне с `X-API-Key`.

## 5. Схема БД анализатора

Отдельная схема `analysis` (настраивается через `ANALYSIS_SCHEMA`). Роль
`analyzer`: `SELECT`/`REFERENCES` на `files`, полные права только на `analysis`.

Таблицы (полностью описаны в `db/models.py` и `alembic/versions/0001_analysis.py`):

- `media_analysis` — очередь/учёт обработки (`file_id UUID`, `kind`, `status`,
  `analyzer_version`, `attempts`, …; `UNIQUE(file_id, kind)`);
- `face_clusters` — кластеры лиц (`centroid vector(512)`, `size`, `person_id`);
- `faces` — лица (`file_id`, `bbox_*`, `embedding vector(512)`, `cluster_id`,
  `person_id`, `match_score`, `status`);
- `person_refs` — кэш глобальных людей из s_media_api;
- `person_ref_embeddings` — эталонные эмбеддинги (`vector(512)`);
- `media_geo` — геоданные (`lat`, `lon`, `alt`, `taken_at`, `source`);
- `places` — справочник мест (страна/регион/город, PostGIS), `media_places` — привязка
  файлов к местам (см. §9).

FK на `files` — `ON DELETE CASCADE` (для этого роль `analyzer` получает
`REFERENCES`). Alembic использует отдельную таблицу версий
`alembic_version_analysis` в схеме `analysis`.

Геотеги (реализация `services/geo_service.py`):
- источник `source` = `exif` для фото, `video` для видео;
- дата съёмки без часового пояса хранится как UTC (см. ТЗ 8.4);
- записи `media_geo` с `source='manual'` не перезаписываются (UPSERT с
  `WHERE source <> 'manual'`).

## 6. Расхождения с ТЗ (сводка)

1. `public.media_files` → `{FILES_SCHEMA}.{FILES_TABLE}` (по умолчанию `main.files`).
2. PK файла `bigint` → **UUID**.
3. Колонки `path/mime/mtime` → `name` (полный путь) / `type` (расширение) / `created`.
4. Структура `app/...` → структура шаблона `api/common/db/...`.
5. Префикс `/api/v1` отсутствует.
6. Аутентификация `X-API-Key` введена в анализаторе (в s_media_service её нет).
7. **Переименование кластера не трогает теги каталога**: у уже продвинутых файлов
   старое имя остаётся тегом на фото. Это осознанное ограничение раунда — обновление
   тегов в s_media_service выполняется отдельно (оркестрацией в s_media_api).

## 7. Порядок развёртывания на узле

1. s_media_service создаёт свою схему (`main`) и таблицу `files`.
2. Суперпользователь выполняет `docs/db-role.sql` (расширения `vector`, `postgis`,
   `pg_trgm`, роль `analyzer`, схема `analysis`, гранты на `files`).
3. Анализатор накатывает миграции: `alembic upgrade head`.
4. Справочник мест: файлы в `PLACES_DATA_DIR` (§9) и `python cli.py places import`.

> В `docker-compose.example.yml` PostgreSQL общий с s_media_service; роль и
> расширение создаются через `docs/db-role.sql`.

## 8. Область по хранилищам (`storage_ids`, релиз shared-users)

Контракт: `contracts/shared-users.md` §5.1. Чтение и изменение лиц/кластеров/людей/
файлов/гео принимают query `storage_ids=<uuid>,<uuid>`:

- параметра нет — без фильтра (прежнее поведение);
- `storage_ids=` (пусто) — пустая область, ничего не видно;
- невалидный uuid — 400.

С областью видны только лица и файлы с `scanned_files.storage_id` из списка. Кластер или
человек без лиц в области — 404; размеры, сэмплы и счётчики в ответах считаются по
области. `assign` / `merge` / `ignore` меняют кластер целиком (личность лица — общий факт),
но `files_to_promote` / `promotable-files` — только файлы области.

Область всегда подставляет s_media_api (значение клиента отбрасывается). Внутренние
(`catalog-links`, `catalog-files/{id}/link`, `persons/sync`) и админские эндпоинты
(`admin/*`, `stats`, `queue`, `rescan`) области не принимают.

## 9. Места (релиз places)

Контракт: `contracts/places.md`. Категория «Места»: страна → регион → город.

**Справочник** (`analysis.places`) — офлайн, без внешних API:

| Уровень | Источник | Как определяется по точке |
|---|---|---|
| `country` | Natural Earth `ne_10m_admin_0_countries.geojson` | полигон покрывает точку |
| `region` | Natural Earth `ne_10m_admin_1_states_provinces.geojson` | полигон (в той же стране) |
| `city` | GeoNames `cities1000` + `alternateNamesV2` (только `ru`) | см. ниже |

- Нет полигона, покрывающего точку (сглаженное побережье, море) — ближайший в пределах
  `PLACES_BORDER_FALLBACK_KM` (25 км).
- Город: кандидаты той же страны в радиусе. Город считается кругом радиусом
  `0.004·√population` км (макс. 20): если точка внутри одного или нескольких — самый
  крупный (районы большого города в GeoNames — отдельные `PPL`, напр. «Paris 16
  Passy»); иначе ближайший в пределах `PLACES_CITY_RADIUS_KM` (10 км).
- Имена: `name_ru`/`name_en` Natural Earth; у городов `name_en` = поле `name`
  GeoNames, `name_ru` — лучшее `ru` из alternateNames (preferred → short → первое;
  исторические и разговорные пропускаются). У регионов NE пустое `name_ru` дополняется
  из GeoNames по `gn_id`.
- Связь: регион → страна по `adm0_a3`; город → регион по полигону (иначе ближайший в
  пределах fallback, иначе страна по полигону/коду). `country_id` хранится у всех уровней.
- Лицензии: GeoNames CC-BY 4.0 (атрибуция в UI), Natural Earth — public domain.

**Импорт:** `python cli.py places import [--dir DIR] [--no-requeue]` — идемпотентный
UPSERT по `(source, external_id)` (id мест и привязки сохраняются), затем пересчёт.
Файлы: два GeoJSON (github.com/nvkelso/natural-earth-vector, `geojson/`),
`cities1000.zip`, `alternateNamesV2.zip` (download.geonames.org/export/dump/; вместо него
можно положить каталог `alternatenames/` с файлами стран). Полный импорт ~2 мин.
`python cli.py places requeue` — пересчитать места всех файлов с гео.

**Очередь:** вид `places` ставится процессором `geo` после записи координат, ручной
точкой и `places requeue`. Нет `media_geo` → `skipped`; пустой справочник → `skipped`
с `error='gazetteer empty'` (после импорта — `requeue`). Ручные места (`source='manual'`)
авторасчёт не трогает.

**Эндпоинты** (область `storage_ids` — как в §8; `include_unindexed` — как в `/geo/search`):

| Метод и путь | Назначение |
|---|---|
| `GET /places` | места с файлами: `level`, `parent_id`, счётчик, обложка (самый свежий файл) |
| `GET /places/search?q=` | поиск по всему справочнику (ru/en, trigram), с `path` |
| `GET /places/{id}` | место + `ancestors` |
| `GET /places/{id}/files` | файлы места (`taken_at DESC`) |
| `GET /scanned-files/{id}/places`, `GET /catalog-files/{uuid}/places` | места файла |
| `PUT /scanned-files/places` | ручная привязка: `place_id` (место + предки) или `place_ids` (несколько мест, у каждого предки); `place_id: null` / `place_ids: []` — сброс на авто. Ровно одно из полей обязательно (иначе 400) |
| `PUT /scanned-files/geo` | ручная точка `{scanned_file_ids, lat, lon}`; `lat = lon = null` — сброс (гео извлекается заново) |
| `POST /scanned-files/annotations` | места, лица (`person_id`, `person_name`, `has_crop`) и дата съёмки (§10) файлов — индикация на карточках; только чтение (в s_media_api — уровень `view`) |

Выбор файлов (пакетные `PUT` и `annotations`, до 1000 файлов) — ровно одно из:
`scanned_file_ids`; `catalog_file_ids` (uuid каталога); `storage_id` + `folder_path` +
`filenames` (браузер хранилища; `folder_path` нормализуется без ведущих/завершающих
`/`). Иначе 400. Файл вне области →
404 на весь запрос; несуществующий `scanned_file_id` → 404, а файл каталога, не
известный анализатору, пропускается (`updated` — сколько файлов изменено).

## 10. Дата съёмки (релиз card-annotations)

Контракт: `contracts/places.md` §10. Таблица `analysis.media_dates` (миграция
`0005_media_dates`), одна строка на файл: интервал `date_from`..`date_to`, `taken_at`
(наивное локальное время, только при точности `datetime`), `precision`, `source`.

**Точность:** `datetime` | `day` | `month` | `year` | `years` (диапазон лет).
Допустимые годы — 1900..сегодня+1 день; прочее считается мусором и игнорируется.

**Источники и приоритет** (`services/date_service.py`, `resolve_date`):

1. имя файла с полной датой-временем — `YYYYMMDD_HHMMSS` (разделитель `_`/`-`/`T`/пробел,
   до 3 цифр миллисекунд, напр. `PXL_20250701_123456789`), `YYYY-MM-DD HH.MM.SS`;
   exiftool в этом случае не запускается;
2. EXIF/QuickTime: `DateTimeOriginal` → `CreateDate` → `MediaCreateDate` (exiftool);
3. дата в имени файла: `YYYYMMDD`, `YYYY-MM-DD`;
4. папки (побеждает самый глубокий сегмент с датой): `YYYY_MM_DD`, `YYYY_MM`, `YYYY`,
   `YYYY-YYYY`; вложенные `2025/07` и `2025/07/14` уточняют до месяца/дня.

Ничего не найдено — строки нет, клиент показывает дату файла.

**Очередь:** вид `dates` ставится сканером для изображений и видео. Ручная дата
(`source='manual'`) авторасчётом не перезаписывается (задача → `skipped`).
`python cli.py dates requeue` — пересчитать даты всех присутствующих медиафайлов
(после развёртывания релиза — обязательно).

**Эндпоинты:**

| Метод и путь | Назначение |
|---|---|
| `PUT /scanned-files/dates` | `{<выбор файлов>, date}`: `'2025-07-01'` (день), `'2025-07'` (месяц), `'2025'` (год), `'2019-2021'` (диапазон лет); `date: null` — сброс на авто (ставится задача `dates`). Поле `date` обязательно; неверный формат → 400. Ответ `{updated, skipped}` |
| `POST /scanned-files/annotations` | поле `date`: `{date_from, date_to, taken_at, precision, source}` или `null` |

