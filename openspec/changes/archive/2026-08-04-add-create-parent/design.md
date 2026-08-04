## Context

partman-lite имеет конфигурационную таблицу `part_config` и хелперы `_parse_parent_table`,
`_validate_interval` (этапы 1–2). Нужна публичная функция `create_parent()` для регистрации
партиционированной таблицы и создания начального окна. См. proposal.md — Why.

На текущем этапе реализуется **только range-партиционирование**; int — отдельный этап.

## Goals / Non-Goals

**Goals:**
- `create_parent()` — единственная публичная точка входа для регистрации таблицы
- Валидация входных данных (таблица, колонка, тип, интервал)
- Запись в `part_config`
- Создание DEFAULT-партиции и начального окна партиций (range)

**Non-Goals:**
- Int-партиционирование — отдельный change (`add-int-partitioning`)
- `premake_partitions()` / `create_partition()` как отдельные публичные API — следующий этап
- `update_config()`, `remove_parent()` — будущие изменения
- Sweep default, retention, maintenance — будущие этапы

## Decisions

### 1. Единственная функция `create_parent()` вместо нескольких шагов

Все операции (валидация → запись конфига → DEFAULT → окно партиций) выполняются внутри
одной транзакции в одном вызове `create_parent()`. Это гарантирует атомарность:
либо таблица полностью настроена, либо ничего не создано.

**Альтернатива**: отдельные функции для каждого шага — сложнее для пользователя, нет
атомарности.

### 2. Безопасный паттерн ATTACH + CHECK для создания партиций

PostgreSQL при `ATTACH PARTITION` делает full scan DEFAULT-партиции для проверки
constraints. Если DEFAULT содержит данные, это блокирует и сканирует всю таблицу.

**Выбранный паттерн** (рекомендуемый в PostgreSQL community):
1. `CREATE TABLE new_partition (LIKE parent INCLUDING ALL)` — standalone-таблица
2. `ALTER TABLE new_partition ADD CONSTRAINT chk CHECK (col >= lo AND col < hi)`
3. `ALTER TABLE parent ATTACH PARTITION new_partition FOR VALUES FROM (lo) TO (hi)`
4. `ALTER TABLE new_partition DROP CONSTRAINT chk` — удаляем временный CHECK

Postgres видит CHECK на standalone-таблице → пропускает full scan DEFAULT.
PG14+ поддерживает DETACH CONCURRENTLY, но для ATTACH достаточно этого паттерна.

### 3. Якорь окна для range: `date_trunc` по интервалу от `now()`

Для range-партиционирования якорь вычисляется как `date_trunc` текущего времени
по шагу интервала. Например:
- `1 month` → `date_trunc('month', now())`
- `1 day` → `date_trunc('day', now())`

Затем окно строится: `[якорь - premake_past * interval, ... , якорь + premake_future * interval)`.

Имена партиций: `<parent>_<to_char(range_start, datetime_string)>`.
Если `datetime_string` не указан — дефолтный формат в зависимости от интервала:
`YYYY_MM_DD` для daily, `YYYY_MM` для monthly.

### 4. DEFAULT-партиция: `<parent>_default`

Имя DEFAULT-партиции — `<parent>_default` (например, `public.events_default`).
Создаётся через `CREATE TABLE ... PARTITION OF parent DEFAULT`.
Если уже существует — пропускается (`IF NOT EXISTS` невозможен для PARTITION OF,
поэтому проверяем через `pg_inherits` / `information_schema`).

### 5. Структура SQL: новые функции добавляются в конец `partman_lite--1.0.sql`

Новые функции размещаются после существующих хелперов в том же SQL-файле:
- `_create_parent(p_parent, p_control, p_type, p_interval, ...)` — основная логика
- `_create_default_partition(p_parent)` — создание DEFAULT-партиции
- `_create_single_partition(p_parent, p_range_start, p_range_end)` — безопасное создание
  одной партиции через ATTACH + CHECK паттерн
- `_get_time_anchor(p_type, p_interval, p_int_start)` — вычисление якоря (на этом этапе
  только для range)

Публичная обёртка `create_parent()` делегирует валидацию существующим хелперам
и вызывает `_create_parent()`.

### 6. Валидация PARTITION BY через `pg_class.relpartbound IS NULL`

Родительская таблица — это таблица, у которой `pg_class.relpartbound IS NULL`
(не привязана как партиция к другому родителю) И при этом имеет записи в `pg_partitioned_table`.
Стратегия партиционирования берётся из `pg_partitioned_table.partstrat` — нужна `r` (range).

## Risks / Trade-offs

- **[Risk] DDL в транзакции**: все DDL-операции PostgreSQL в рамках `create_parent()`
  выполняются в одной транзакции. Если на последнем шаге (создание окна) произойдёт
  ошибка, вся транзакция откатится — пользователь увидит ошибку, но не останется
  в частичном состоянии. → Mitigation: это intended behaviour, атомарность желательна.

- **[Risk] Именование партиций**: возможны коллизии имён, если пользователь вручную
  создал таблицу с именем, совпадающим с генерируемым. → Mitigation: `CREATE TABLE IF NOT EXISTS`
  для standalone-таблицы; если таблица существует и не является партицией — ошибка.

- **[Trade-off] Только range на этом этапе**: int-партиционирование требует отдельной
  логики якоря и не включается, чтобы не раздувать change. → Следующий этап.
