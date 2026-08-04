# План: partman-lite (PostgreSQL extension)

Лёгкий аналог pg_partman на чистом PL/pgSQL. **Ключевое отличие**: вместо выгребания
всех данных из DEFAULT, инструмент поддерживает «окно» из фиксированного набора
партиций вокруг текущего значения (`premake_future` вперёд + `premake_past` назад);
всё, что вне окна, остаётся в DEFAULT. Опционально доступно поведение partman
(sweep default).

## Архитектурные решения (из ответов пользователя)
- **Окно**: вокруг текущего значения; per-table `premake_future` + `premake_past`.
- **Якорь для int**: `floor(max(control)/step)*step`; при отсутствии данных —
  `int_start` из конфига.
- **Якорь для time**: `date_trunc`/выравнивание текущего времени по шагу.
- **Retention**: configurable `drop | detach | none` + порог.
- **Sweep default**: флаг в конфиге (default off) + процедура `partition_data_proc` — в v1.
- **Формат**: PGXS extension.
- **Целевая PG**: 14+.

## Методология разработки и инфраструктура тестирования

- **TDD строго**: красный → зелёный → рефакторинг на каждую функцию. Сначала
  пишем падающий pytest-тест, потом минимальную реализацию, потом рефакторинг.
- **PostgreSQL в Docker**: единственный сервис `postgres:16` через `docker-compose`.
  Тесты подключаются к нему (psycopg), база пересоздаётся на каждый прогон.
- **Python в venv**: все Python-зависимости (pytest, psycopg) ставятся в
  изолированное виртуальное окружение `.venv/`, не в системный python.
- **Test runner**: pytest + `psycopg[binary]`. Fixtures (БД-подключение) в
  `tests/conftest.py`. Запуск: `make test` (поднимает compose, создаёт venv,
  гоняет pytest, гасит compose).

## Методология OpenSpec (spec-driven development)

Проект ведётся по OpenSpec поверх TDD. Спецификация (`openspec/specs/`) —
единый человеко-читаемый источник истины о поведении; pytest — её исполняемое
отражение (каждый `#### Scenario` → тест).

- **Профиль**: Core. Установлена нативная интеграция с ZCode
  (`openspec init --tools zcode`): доступны слэш-команды `/opsx:propose`,
  `/opsx:apply`, `/opsx:archive`, `/opsx:explore`, `/opsx:sync`, `/opsx:update`.
- **CLI**: `openspec` v1.7.0 (Node ≥ 20.19). Валидация структурная, авторитетная.
- **Артефакты change**: `proposal.md` (зачем/что), `specs/<domain>/spec.md`
  (дельта: `## ADDED/MODIFIED/REMOVED Requirements`), `design.md` (как),
  `tasks.md` (чек-лист).
- **Конвенция спека ↔ тесты**: спека описывает ПОВЕДЕНИЕ (без имён функций — те
  в design.md). При расхождении чиним «правдивую» сторону; осознанное изменение
  поведения — новый change (MODIFIED).
- **Готовые этапы 1–2** зафиксированы как base spec в
  `openspec/specs/config/spec.md` (текущее поведение part_config + хелперы).

### Цикл одного этапа (Core + TDD)
```
a. /opsx:propose <name>  → генерация proposal/specs/design/tasks (дельта ADDED)
b. REVIEW артефактов человеком (agree before you build)
c. КРАСНАЯ фаза: каждый Scenario → pytest-тест; прогон падает
d. /opsx:apply           → реализация по tasks.md (ЗЕЛЁНАЯ фаза)
e. openspec validate + pytest — оба зелёные
f. /opsx:archive         → дельта мержится в openspec/specs/, change → archive/
```

### Соответствие этапов и changes
| Этап | change-name | domain |
|------|-------------|--------|
| 3 | `add-create-parent` | partitioning |
| 4 | `add-premake-and-create-partition` | partitioning |
| 5 | `add-int-partitioning` | partitioning |
| 6 | `add-maintenance-and-retention` | partitioning |
| 7 | `add-sweep-default` | partitioning |
| 8 | `add-utils-show-check-detach` | partitioning |

## Структура проекта
```
partman-lite/
├── Makefile                        # PGXS + targets: test, spec-validate, ...
├── partman_lite.control
├── README.md
├── Dockerfile                      # postgres:16 + вшитый extension
├── docker-compose.yml              # сервис db: postgres:16
├── requirements.txt                # pytest, psycopg[binary]
├── pyproject.toml                  # конфиг pytest
├── PLAN.md
├── openspec/                       # OpenSpec: source of truth + changes
│   ├── config.yaml                 # контекст проекта + правила артефактов
│   ├── specs/                      # текущее поведение (base specs)
│   │   ├── config/spec.md          # готовые этапы 1-2 (part_config, хелперы)
│   │   └── partitioning/spec.md    # добавится по мере архивации changes
│   └── changes/                    # предлагаемые изменения (по одному change)
├── sql/
│   └── partman_lite--1.0.sql       # вся схема + функции одной версией
└── tests/
    ├── conftest.py                 # fixtures: db connection, сброс БД
    ├── test_smoke.py
    ├── test_config_schema.py
    ├── test_create_parent.py
    ├── test_premake.py
    ├── test_int_partitioning.py
    ├── test_maintenance.py
    ├── test_retention.py
    └── test_sweep_default.py
```
`.zcode/` (skills + commands для /opsx:*) коммитим, кроме `.zcode/plans/`.

## Конфигурационная таблица `partman_lite.part_config`
Схема `partman_lite` создаётся автоматически. Колонки:
- `parent_table text` (PK) — `schema.table`, напр. `public.events`
- `control text` — колонка-якорь
- `partition_type text` — `'range'` | `'int'` (range = по дате)
- `partition_interval text` — `'1 day'`, `'1 month'`, `'1000'` (для int)
- `premake_future int NOT NULL DEFAULT 4`
- `premake_past int NOT NULL DEFAULT 1`
- `retention_mode text NOT NULL DEFAULT 'none'` — `'drop'` | `'detach'` | `'none'`
- `retention text` — порог, напр. `'30 days'` (time) или `'10000'` (int); NULL ⇒ off
- `sweep_default boolean NOT NULL DEFAULT false`
- `int_start bigint` — для int при отсутствии данных (default 0)
- `datetime_string text` — формат имени партиции (`to_char`), напр. `'YYYY_MM_DD'`
- `template_table text` — (опц.) таблица-шаблон для копирования опций при создании
  партиций; NULL ⇒ не используется
- `automatic_maintenance boolean NOT NULL DEFAULT true`
- `created_at timestamptz NOT NULL DEFAULT now()`

## Открытые API-функции

**Настройка:**
- `create_parent(p_parent text, p_control text, p_type text, p_interval text,
  p_premake_future int DEFAULT 4, p_premake_past int DEFAULT 1,
  p_datetime_string text DEFAULT NULL, p_template text DEFAULT NULL,
  p_int_start bigint DEFAULT 0) RETURNS void`
  - Проверяет, что `p_parent` существует и уже `PARTITION BY RANGE` (инструмент
    **не** перепартиционирует существующие таблицы — пользователь создаёт parent
    через `CREATE TABLE ... PARTITION BY RANGE (col)` заранее).
  - Регистрирует строку в `part_config`, создаёт DEFAULT-партицию
    (`<parent>_default`) если её ещё нет, создаёт окно партиций немедленно.
- `update_config(p_parent text, ...переопределяемые параметры...) RETURNS void` —
  изменяет настройки, пересоздаёт окно при необходимости.
- `remove_parent(p_parent text, p_drop_table boolean DEFAULT false) RETURNS void` —
  убирает регистрацию (опц. дропая только конфиг, не сами таблицы).

**Создание партиций:**
- `create_partition(p_parent text, p_range_start anyelement, p_range_end anyelement)
  RETURNS void` — публичная точка входа для создания/подгонки одной партиции;
  использует безопасный путь (см. ниже).
- `premake_partitions(p_parent text) RETURNS void` — создаёт недостающие партиции
  окна вокруг якоря.

**Maintenance:**
- `run_maintenance(p_parent text DEFAULT NULL) RETURNS void` — если `NULL`, обходит
  всю `part_config` (где `automatic_maintenance`); иначе одну таблицу. Шаги:
  (1) premake окна, (2) sweep default если включён, (3) retention.
- `partition_data_proc(p_parent text, p_batch_count int DEFAULT 1) RETURNS void` —
  **процедура** (COMMIT после каждого батча): находит в default min..max значений,
  создаёт партиции и переносит строки `DELETE ... RETURNING` → `INSERT`.

**Утилиты:**
- `check_default(p_parent text) RETURNS bigint` — кол-во «стрэй»-строк в default
  (диагностика, как у partman).
- `show_partitions(p_parent text) RETURNS TABLE(...)` — список партиций с границами.
- `detach_partition(p_parent text, p_partition text, p_concurrently boolean DEFAULT false)
  RETURNS void` — обёртка для retention/ручного открепления.

## Ключевые технические механизмы (из исследования)

1. **Создание партиции при наличии DEFAULT** → Postgres делает full scan DEFAULT
   под ACCESS EXCLUSIVE. Используем безопасный паттерн `ATTACH PARTITION` + временный
   `CHECK`: создаём standalone-таблицу `LIKE parent INCLUDING ALL`, добавляем
   `CHECK (col >= lo AND col < hi)`, `ATTACH PARTITION ... FOR VALUES`, дропаем
   `CHECK`. Это обходит скан и безопасно при пустом/непустом default.

2. **Перенос строк из DEFAULT (sweep)** — паттерн Crunchy в одной транзакции:
   temp table → `DELETE FROM default WHERE ... RETURNING *` → создать партицию →
   `INSERT INTO parent`. Процедура бьёт на батчи по `p_batch_count`, COMMIT после
   каждого батча (поэтому именно PROCEDURE, не FUNCTION).

3. **Якорь окна:**
   - time: `date_trunc` по шагу (day/month/...) от `now()`, затем `± n * interval`.
   - int: `floor(max(control)/step)*step` по всем партициям родителя (через
     `pg_inherits`); нет данных → `int_start`.

4. **Имена партиций**: `<parent>_<to_char(range_start, datetime_string)>` (time) /
   `<parent>_<range_start>` (int). Уникальность + детерминизм.

5. **Retention**: партиция подлежит выбытию, если её `range_end <= якорь − retention`
   (time) или `range_end <= якорь − retention` (int). `drop` ⇒ `DROP TABLE`;
   `detach` ⇒ `DETACH PARTITION` (concurrently по флагу), таблица остаётся standalone.

## Обработка ошибок и безопасность
- Все идентификаторы (schema/table/column) экранируются через `quote_ident`/
  `quote_literal` и `format()` — никакого SQL-инъекционного DDL.
- Валидация аргументов: parent существует, control-колонка существует и типа
  date/timestamp (для range) или целочисленного (для int); интервал корректен.
- Разрешение конфликтов имён при пересоздании (`IF NOT EXISTS`).
- DETACH CONCURRENTLY доступен на PG14+ — это и есть причина выбора целевой версии.

## Тесты (pytest + psycopg, против `postgres:16` в Docker)
Цикл TDD на каждое поведение: сначала падающий тест → реализация → зелёный.

1. `test_create_parent.py` — time-сценарий (`events` по дате, 1 месяц):
   - `create_parent` создаёт ровно `premake_future + premake_past + 1` партиций + default.
   - INSERT в окно → попадает в нужную партицию; INSERT вне окна → в default.
2. `test_premake.py` — `premake_partitions` добивает недостающие партиции окна;
   идемпотентность (повторный вызов = no-op).
3. `test_int_partitioning.py` — parent по int, шаг 1000: `create_parent`, INSERT,
   проверка границ, якорь = `floor(max(control)/step)*step`, `int_start` при пустой таблице.
4. `test_maintenance.py` — `run_maintenance` после сдвига якоря: появляются новые
   партиции; для одной таблицы и для всех (`p_parent IS NULL`).
5. `test_retention.py` — `drop`/`detach`/`none` + порог: старая партиция выбывает
   согласно режиму.
6. `test_sweep_default.py` — кладём строку в default, `partition_data_proc` → строка
   переехала в созданную партицию; default пуст.
7. Утилиты `show_partitions`/`check_default`/`detach_partition` покрываются по ходу.
8. `remove_parent` — конфиг убран, таблицы сохранены.

## README
- Кратко: мотивация (отличие от partman — окно + DEFAULT как буфер), установка,
  quickstart для time и int, описание `part_config` и каждой функции, раздел про
  поведение DEFAULT, ограничения (нет subpartitioning), совместимость (PG14+).

## Порядок реализации (этапы, строго TDD)
1. **Инфраструктура**: `docker-compose.yml` (postgres:16), `requirements.txt`
   (`pytest`, `psycopg[binary]`), `pyproject.toml`, `tests/conftest.py` (fixtures:
   поднять compose, подключение, пересоздать БД), `Makefile` (`test`, `test-up`,
   `test-down`, `install`). Пустой `.control` + `sql/partman_lite--1.0.sql`.
   Критерий: `make test` поднимает БД, `CREATE EXTENSION partman_lite` проходит
   (пока пустое), pytest гоняется без тестов = success.
2. **Схема + хелперы** (TDD): тесты на `part_config` и внутренние хелперы →
   реализация. Схема `partman_lite`, таблица `part_config`, функции определения якоря
   и генерации имён партиций, безопасный create/attach (ATTACH+CHECK path).
3. **`create_parent`** (TDD): `test_create_parent.py` (красный) → реализация → зелёный.
   Включает default-партицию и немедленное создание окна.
4. **`premake_partitions` + `create_partition`** (TDD): `test_premake.py` → реализация.
5. **Int-партиционирование** (TDD): `test_int_partitioning.py` → реализация якоря по int.
6. **`run_maintenance` + retention** (TDD): `test_maintenance.py`, `test_retention.py`
   → реализация (drop/detach/none).
7. **`partition_data_proc` (sweep default)** (TDD): `test_sweep_default.py` → реализация.
8. **Утилиты** `show_partitions`, `check_default`, `detach_partition` — покрываются
   тестами по мере появления потребителей + отдельные unit-тесты.
9. **README**.

## Что НЕ входит в v1
- Subpartitioning (явно исключено).
- Партиционирование по LIST/HASH (только RANGE по дате и по int).
- Trigger-based партиционирование (только native declarative).
- Интеграция с pg_jobmon/pg_cron (вызов `run_maintenance` — на стороне пользователя).
- Эпох/кастомные кодировщики времени (как в partman 5.x).
- Каскадные FK-политики, публикация logical replication для retention.
