# partman-lite

Лёгкое расширение PostgreSQL для управления декларативными партициями на чистом
PL/pgSQL — минималистичная альтернатива [pg_partman][pgpartman].

**Ключевая идея:** вместо того, чтобы выгребать все данные из DEFAULT-партиции,
partman-lite поддерживает «окно» из фиксированного набора партиций вокруг текущего
значения (`premake_future` вперёд + `premake_past` назад). Всё, что не попало в
окно, остаётся в **DEFAULT-партиции-буфере** и автоматически переносится в новую
партицию в момент её создания.

[pgpartman]: https://github.com/pgpartman/pg_partman

---

## Содержание

- [Чем отличается от pg_partman](#чем-отличается-от-pg_partman)
- [Требования](#требования)
- [Установка](#установка)
- [Быстрый старт: партиционирование по дате](#быстрый-старт-партиционирование-по-дате)
- [Быстрый старт: партиционирование по целому числу](#быстрый-старт-партиционирование-по-целому-числу)
- [Как работает DEFAULT-буфер](#как-работает-default-буфер)
- [Обслуживание и retention](#обслуживание-и-retention)
- [Конфигурация: `part_config`](#конфигурация-part_config)
- [API](#api)
- [Ограничения](#ограничения)
- [Разработка и тесты](#разработка-и-тесты)

---

## Чем отличается от pg_partman

| | pg_partman | partman-lite |
|---|---|---|
| Язык | C + plpgsql + sec repos | **только PL/pgSQL** |
| Партиции вне окна | обычно не хранятся | **остаются в DEFAULT-буфере** |
| Перенос строк из DEFAULT | отдельная процедура `partition_data_proc` | **встроен в создание партиции** (атомарно, до `ATTACH`) |
| Зависимости | pg_jobmon (опц.) | **нет зависимостей** |
| Subpartitioning | да | нет |

Главное следствие: DEFAULT-партиция всегда работает как буфер. Строка со
значением «вне окна» не вызывает ошибку вставки — она попадает в DEFAULT, а когда
окно сдвинется и будет создана подходящая партиция, строка **автоматически**
переедет в неё в той же транзакции, что и создание партиции.

---

## Требования

- **PostgreSQL 14+** (нужен `DETACH PARTITION`; конкурентный DETACH сознательно
  не используется — он невозможен при наличии DEFAULT-партиции).
- Только нативное декларативное партиционирование, стратегия `RANGE`.
- Поддерживаются два режима: **по дате/времени** (`range`) и **по целому числу**
  (`int`).

## Установка

Расширение целиком на SQL — один `.control` и один скрипт версии.

```bash
# из исходников, при установленном pg_config
make install

# в базе
psql -d mydb -c 'CREATE EXTENSION partman_lite;'
```

Все объекты создаются в схеме `partman_lite`.

---

## Быстрый старт: партиционирование по дате

```sql
-- 1. Создаёте родителя сами (инструмент НЕ перепартиционирует существующие таблицы)
CREATE TABLE public.events (
    id        bigint GENERATED ALWAYS AS IDENTITY,
    created_at timestamptz NOT NULL,
    payload   jsonb
) PARTITION BY RANGE (created_at);

-- 2. Регистрируете в partman-lite
SELECT partman_lite.create_parent(
    p_parent          := 'public.events',
    p_control         := 'created_at',
    p_type            := 'range',
    p_interval        := '1 month',
    p_premake_future  := 4,   -- 4 партиции вперёд
    p_premake_past    := 1    -- 1 партиция назад
);

-- 3. Готово. Сейчас создано 6 объектов:
--    4 будущих + текущий месяц + 1 прошлый  (+ DEFAULT-партиция-буфер)
SELECT * FROM partman_lite.show_partitions('public.events');
```

Вставка работает как обычно — Postgres сам маршрутизирует строки по партициям:

```sql
INSERT INTO public.events (created_at, payload) VALUES
    ('2026-08-15', '{"x":1}'),   -- попадёт в партицию окна (если месяц входит в окно)
    ('1999-01-01', '{"old":1}'); -- попадёт в DEFAULT-буфер (вне окна)
```

```sql
-- Сколько строк «застряло» в буфере?
SELECT partman_lite.check_default('public.events');
```

---

## Быстрый старт: партиционирование по целому числу

```sql
CREATE TABLE public.events_int (
    user_id   bigint NOT NULL,
    data      text
) PARTITION BY RANGE (user_id);

SELECT partman_lite.create_parent(
    p_parent         := 'public.events_int',
    p_control        := 'user_id',
    p_type           := 'int',
    p_interval       := '1000',          -- шаг = 1000
    p_int_start      := 0,               -- якорь при пустой таблице
    p_premake_future := 2,
    p_premake_past   := 1
);
```

Якорь для int-режима вычисляется как `floor(max(control)/step)*step` по всем
данным родителя; если данных нет — берётся `int_start`. Окно «следует» за
растущим максимумом так же, как time-окно следует за `now()`.

---

## Как работает DEFAULT-буфер

partman-lite **всегда** создаёт DEFAULT-партицию `<parent>_default`. Это не
артефакт, а ключевая часть модели:

1. **Вставка вне окна** → строка уходит в DEFAULT. Никаких ошибок маршрутизации.
2. **Создание партиции** (через `create_parent`, `create_partition`,
   `premake_partitions` или `run_maintenance`) переносит строки DEFAULT, чьи
   значения попадают в диапазон `[lo, hi)` новой партиции, **до** `ATTACH` —
   атомарной операцией `DELETE ... RETURNING → INSERT` в одной транзакции.
3. **`ATTACH` проходит без full scan и без ошибки конфликта**, потому что к
   моменту прикрепления DEFAULT уже чист в этом диапазоне.

Паттерн безопасного создания (используется во всех перегрузках):

```
CREATE TABLE ... (LIKE parent INCLUDING ALL)
→ DELETE FROM <parent>_default WHERE control >= lo AND control < hi RETURNING *
  → INSERT INTO <новая партиция>
→ ALTER TABLE ... ADD CONSTRAINT CHECK (control >= lo AND control < hi) NOT VALID
→ ALTER TABLE <parent> ATTACH PARTITION ... FOR VALUES FROM (lo) TO (hi)
→ ALTER TABLE ... DROP CONSTRAINT <tmp_check>
```

Временный `CHECK ... NOT VALID` нужен, чтобы `ATTACH` не делал full scan DEFAULT.
После успешного прикрепления он удаляется — партиция остаётся со стандартным
partition constraint.

> Все точки входа берут `ACCESS EXCLUSIVE` на родителя на время операции, поэтому
> параллельный писатель не может вставить конфликтующую строку между переносом и
> `ATTACH`. Обслуживание проводите в сервисное окно.

---

## Обслуживание и retention

Единая точка обслуживания — `run_maintenance()`:

```sql
-- Обслужить одну таблицу
SELECT partman_lite.run_maintenance('public.events');

-- Обслужить все таблицы из part_config с automatic_maintenance = true
SELECT partman_lite.run_maintenance();
```

Шаги одной таблицы (всегда в таком порядке, на одном текущем якоре):

1. **premake** — достроить окно вокруг якоря (с переносом строк из DEFAULT);
2. **retention** — выбытие партиций за порогом.

Retention настраивается в `part_config`:

| `retention_mode` | `retention` | Поведение |
|---|---|---|
| `none` (по умолчанию) | — | retention выключен |
| `drop` | `'3 months'` / `'5000'` | `DROP TABLE` старых партиций |
| `detach` | `'3 months'` / `'5000'` | `DETACH PARTITION`, таблица остаётся standalone |

Партиция считается подлежащей выбытию, если её верхняя граница `range_end`
`<= cutoff`, где `cutoff = якорь − retention`. **DEFAULT-партиция никогда не
выбывает** — у неё нет границ диапазона, и она сохраняет роль буфера.

Планируйте вызов `run_maintenance()` внешним планировщиком — `cron`, `pg_cron`,
`pg_agent` и т.п. Встроенного планировщика нет (сознательно).

---

## Конфигурация: `part_config`

Одна строка на зарегистрированную таблицу. PK — `parent_table` (`schema.table`).

| Колонка | Тип | Назначение |
|---|---|---|
| `parent_table` | `text` PK | Полное имя родителя (`schema.table`) |
| `control` | `text` | Колонка-якорь партиционирования |
| `partition_type` | `text` | `'range'` (дата/время) или `'int'` |
| `partition_interval` | `text` | `'1 day'`, `'1 month'` (range) или `'1000'` (int) |
| `premake_future` | `int` (`≥0`, по умолч. `4`) | Партиций вперёд от якоря |
| `premake_past` | `int` (`≥0`, по умолч. `1`) | Партиций назад от якоря |
| `retention_mode` | `text` | `'drop'` / `'detach'` / `'none'` (по умолч. `'none'`) |
| `retention` | `text` | Порог выбытия; `NULL` ⇒ выключено |
| `int_start` | `bigint` (по умолч. `0`) | Якорь для int при отсутствии данных |
| `datetime_string` | `text` | Формат `to_char` для имён партиций (range); для int игнорируется |
| `template_table` | `text` | (опц.) `schema.table` — таблица-шаблон, чьи опции копируются при `LIKE ... INCLUDING ALL` |
| `automatic_maintenance` | `bool` (по умолч. `true`) | Учитывается при `run_maintenance()` без аргумента |
| `created_at` | `timestamptz` | Момент регистрации |

---

## API

Все функции — в схеме `partman_lite`. Регистрозависимые имена таблиц/колонок
экранируются через `format('%I')` — SQL-инъекции в DDL нет.

### Регистрация

```sql
create_parent(
    p_parent          text,    -- 'schema.table' (обязательно со схемой)
    p_control         text,
    p_type            text,    -- 'range' | 'int'
    p_interval        text,    -- '1 month' | '1000'
    p_premake_future  int  := 4,
    p_premake_past    int  := 1,
    p_datetime_string text := NULL,
    p_template        text := NULL,
    p_int_start       bigint := 0
) RETURNS void
```

Проверяет, что родитель существует и `PARTITION BY RANGE`; регистрирует строку в
`part_config`; создаёт DEFAULT-партицию и начальное окно партиций.

### Создание партиций

```sql
-- Одна партиция по явным границам (range)
create_partition(p_parent text, p_range_start timestamptz, p_range_end timestamptz) RETURNS void

-- Одна партиция по явным границам (int) — перегрузка по типу аргументов
create_partition(p_parent text, p_range_start bigint,   p_range_end bigint)   RETURNS void

-- Достроить окно вокруг текущего якоря по настройкам part_config (идемпотентно)
premake_partitions(p_parent text) RETURNS void
```

Все три — идемпотентны (повторный вызов для существующего диапазона = no-op) и
переносят строки DEFAULT в создаваемую партицию до `ATTACH`.

### Обслуживание

```sql
run_maintenance(p_parent text := NULL) RETURNS void
```

`p_parent = NULL` ⇒ обход всех строк `part_config` с `automatic_maintenance`.
Иначе — одна таблица. Шаги: premake, затем retention.

### Инспекция и утилиты

```sql
-- Список партиций с границами; DEFAULT включён с NULL-границами и is_default=true
show_partitions(p_parent text)
  RETURNS TABLE(part_name text, range_start text, range_end text, is_default boolean)

-- Количество «стрэй»-строк в DEFAULT-буфере (диагностика здоровья буфера)
check_default(p_parent text) RETURNS bigint

-- Ручное открепление одной партиции (DETACH PARTITION; таблица остаётся standalone).
-- DEFAULT защищён от открепления. Конкурентный режим не поддерживается.
detach_partition(p_parent text, p_partition text) RETURNS void
```

---

## Ограничения

- **Нет subpartitioning** (партиции внутри партиций).
- Только `RANGE` по дате/времени (`range`) или по целому числу (`int`).
  `LIST`/`HASH` не поддерживаются.
- Только нативное декларативное партиционирование (не trigger-based).
- Нет встроенного планировщика — вызов `run_maintenance()` на стороне
  пользователя (`cron`/`pg_cron`/`pg_agent`).
- `detach_partition` использует обычный `DETACH PARTITION` (не `CONCURRENTLY`):
  конкурентный DETACH запрещён из тела функции и невозможен при наличии
  DEFAULT-партиции, которую partman-lite создаёт всегда.
- `detach_partition` и создание партиций берут `ACCESS EXCLUSIVE` — проводите их
  в сервисное окно.

---

## Разработка и тесты

Проект ведётся по **spec-driven**-методологии [OpenSpec][openspec] поверх TDD:
спецификация (`openspec/specs/`) — источник истины о поведении, а `pytest` — её
исполняемое отражение (каждый `#### Scenario` → тест).

[openspec]: https://github.com/Fission-AI/OpenSpec

Тесты — на Python (`pytest` + `psycopg[binary]`) против `postgres:16` в Docker.

```bash
make test       # поднять БД, создать .venv, прогнать pytest, погасить БД
make test-up    # только поднять БД
make test-down  # остановить и удалить контейнер (данные в tmpfs, пропадают)
make spec-validate   # валидация OpenSpec-артефактов (CI-гейт)
```

Параметры подключения к БД переопределяются переменными окружения
(`PG_HOST`, `PG_PORT`, `PG_DB`, `PG_USER`, `PG_PASSWORD`) — см. `tests/conftest.py`.

Структура:

```
partman-lite/
├── partman_lite.control
├── sql/partman_lite--1.0.sql   # вся схема + функции одной версией
├── Makefile                     # PGXS-установка + targets для тестов
├── Dockerfile                   # postgres:16 + вшитый extension
├── docker-compose.yml           # сервис db: postgres:16 (tmpfs)
├── requirements.txt             # pytest, psycopg[binary]
├── tests/                       # pytest-тесты (TDD)
└── openspec/                    # спецификации + история changes
```
