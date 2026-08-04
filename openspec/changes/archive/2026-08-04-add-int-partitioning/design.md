## Context

Этапы 3–4 реализовали `range`-партиционирование: `create_parent()`,
`create_partition()` и `premake_partitions()` плюс внутренние хелперы
`_create_single_partition` (безопасный ATTACH+CHECK), `_get_time_anchor`,
`_generate_partition_name`, `_parse_parent_table`. Все три публичные функции
содержат явный `RAISE EXCEPTION` для `partition_type <> 'range'`. При этом
`part_config` уже хранит `partition_type IN ('range','int')`, `_check_control_column`
уже проверяет целочисленные типы (`smallint`/`integer`/`bigint`) для `int`, а
`_validate_interval` уже приводит interval к `bigint` и требует `> 0`. То есть
валидационный «фундамент» готов — нужно построить int-ветку поверх него. Мотивация —
в proposal.md (Why).

## Goals / Non-Goals

**Goals:**
- Реализовать int-якорь: `floor(max(control)/step)*step` по данным родителя,
  фолбэк `int_start` при отсутствии данных.
- Обобщить `create_parent()`, `create_partition()`, `premake_partitions()` на
  `partition_type='int'`, убрав «заглушку» с `RAISE EXCEPTION`.
- Имена int-партиций: `<table>_<range_start>` (по числовой нижней границе).
- Сохранить существующее поведение `range` без изменений.

**Non-Goals:**
- `run_maintenance()`/retention — этап `add-maintenance-and-retention`.
- Sweep DEFAULT — этап `add-sweep-default`.
- `update_config()`/`remove_parent()` — будущие этапы.
- Поддержка дробных шагов для int (шаг — целое `bigint > 0`).

## Decisions

### 1. Тип границ `create_partition` — перегрузка функций, не `anyelement`

На этапе 4 сигнатура `create_partition(p_parent text, p_range_start timestamptz,
p_range_end timestamptz)`. Для int нужны числовые границы. Рассмотрены варианты:

- **(Выбрано) Перегрузка**: добавить `create_partition(p_parent text,
  p_range_start bigint, p_range_end bigint)` рядом с существующей. PostgreSQL
  разрешает перегрузку функций; вызов диспетчеризуется по типам аргументов.
  `bigint` совместим с `smallint`/`integer`/`bigint` control-колонками
  (неявное приведение на стороне PG). Никаких изменений существующей range-
  сигнатуры и её тестов.
- `anyelement` для обеих стратегий: усложняет валидацию, вводит неоднозначность
  (polymorphic-диспетчеризация), ломает существующие range-тесты, ожидающие
  конкретный тип аргумента.

**Альтернатива отброшена**: `anyelement` — см. выше.

### 2. Внутренний хелпер создания обобщается через перегрузку `_create_single_partition`

Существующий `_create_single_partition(schema, table, control, start timestamptz,
end timestamptz, fmt text)` жёстко типизирован под time. Чтобы не дублировать
ATTACH+CHECK-логику (DRY), добавляется перегрузка `_create_single_partition(
schema name, table name, control text, start bigint, end bigint, fmt text)`.
Тело перегрузки идентично по структуре time-версии:

1. Вычислить имя партиции (через новый `_generate_partition_name`-перегрузку —
   см. п. 4): `<table>_<range_start>`.
2. Идемпотентность: если партиция с таким именем уже прикреплена к родителю —
   `RETURN`.
3. Если standalone-таблицы с таким именем нет — `CREATE TABLE ... (LIKE parent
   INCLUDING ALL)`.
4. `ALTER TABLE <part> ADD CONSTRAINT tmp_chk_<part> CHECK (control >= start
   AND control < end) NOT VALID`.
5. `ALTER TABLE <parent> ATTACH PARTITION <part> FOR VALUES FROM (start) TO (end)`.
6. `ALTER TABLE <part> DROP CONSTRAINT IF EXISTS tmp_chk_<part>`.

Все идентификаторы экранируются `format()` с `%I`/`%L`, как в существующих
хелперах — без SQL-инъекций. `bigint`-границы подставляются как `%L` (литерал).

### 3. Новый хелпер `_get_int_anchor(p_schema name, p_table name, p_control text,
p_step bigint, p_int_start bigint) RETURNS bigint`

Инкапсулирует вычисление якоря:

```sql
SELECT floor(max(<control>)/p_step)*p_step
FROM <schema>.<table>   -- родитель; max() учитывает все партиции через planner
```

Если `max()` возвращает `NULL` (нет строк) — `RETURN p_int_start`. Идентификаторы
`<schema>.<table>.<control>` подставляются через `format('%I.%I', schema, table)`
и `format('%I', control)`. Используется именно `max()` по родителю: декларативное
партиционирование прозрачно маршрутизирует `max()` по всем партициям, поэтому
отдельный обход `pg_inherits` не требуется. Шаг `p_step` — `partition_interval::bigint`.

**Почему `floor(max/step)*step`, а не `now`-аналог**: для int нет «текущего
момента»; единственный осмысленный якорь — верхний край данных. Это позволяет
окну следовать за растущим id/счётчиком, а фолбэк `int_start` даёт стартовую
точку для пустой таблицы.

### 4. Имя int-партиции — перегрузка `_generate_partition_name(table, start bigint)`

`_generate_partition_name(p_table text, p_start bigint) RETURNS text` возвращает
`p_table || '_' || p_start::text`. Не принимает `fmt` (формат имён для int не
настраивается — `datetime_string` игнорируется, см. `part_config` комментарий).
Это детерминированно по нижней границе → основа идемпотентности (как и для time).

### 5. `create_parent()` — ветвление по `partition_type` после общей валидации

Общая часть (без изменений): `_check_parent_table`, `_parse_parent_table`,
`_check_control_column`, `_validate_interval`, `_register_config`,
`_create_default_partition`. Далее:

- `IF p_type = 'range'`: существующий код (якорь `_get_time_anchor`, цикл
  смещений, `_create_single_partition(...timestamptz...)`). Без изменений.
- `IF p_type = 'int'` (новая ветка, заменяет `RAISE EXCEPTION`):
  - `v_step := v_norm_interval::bigint`.
  - `v_anchor := _get_int_anchor(v_schema, v_table, p_control, v_step, p_int_start)`.
  - Цикл `FOR v_offset IN -p_premake_past .. p_premake_future LOOP`:
    `start = v_anchor + v_offset * v_step`, `end = start + v_step`,
    `PERFORM _create_single_partition(v_schema, v_table, p_control, start, end, NULL)`
    (перегрузка bigint; `fmt` не нужен для int).

`v_norm_interval` для int уже хранится как нормализованный текст числа
(возвращает `_validate_interval`).

### 6. `premake_partitions()` — аналогичное ветвление

Чтение конфига уже получает `partition_type`. После общей части (разбор имени,
проверка регистрации):

- `range`: существующий код без изменений.
- `int` (новая ветка, заменяет `RAISE EXCEPTION`): `v_step :=
  partition_interval::bigint`, `v_anchor := _get_int_anchor(...)`, цикл
  смещений `-premake_past .. premake_future` с вызовом bigint-перегрузки
  `_create_single_partition`. Идемпотентность наследуется от хелпера.

### 7. Конфликт строки DEFAULT → ошибка (наследуется)

Поскольку int-ветка строится на том же ATTACH+CHECK-пути, конфликтующая строка
в DEFAULT (значение попадает в диапазон новой int-партиции) прерывает операцию
ошибкой Postgres `updated partition constraint for default partition ... would
be violated by some row` — ровно как в range (см. design.md этапа 4). Перенос
строк — отдельная возможность (`add-sweep-default`), premake/int-create намеренно
не маскируют ошибку.

### 8. Целевая PostgreSQL — 16 (достаточно 14+)

Используемые механизмы: `ATTACH PARTITION`, `NOT VALID` CHECK, декларативное
партиционирование по RANGE с `bigint`-ключом, `floor(double precision)`.
`floor()` существует издревле; `ATTACH PARTITION ... FOR VALUES FROM (bigint)
TO (bigint)` работает с PG 11+. Таким образом PG 14+ (заявленный минимум проекта,
нужный для `DETACH CONCURRENTLY` этапа 6) полностью покрывает требования;
тестирование ведётся на `postgres:16` (стабильная текущая LTS, как в PLAN.md).

## Risks / Trade-offs

- **[Risk] Перегрузка `create_partition` и неоднозначность вызова**: если
  пользователь передаст границы типа, допускающего неявное приведение и к
  `timestamptz`, и к `bigint` (например, строковый литерал без явного `::cast`),
  PostgreSQL может выдать ошибку неоднозначности. → Mitigation: в тестах и
  README явно кастить границы (`1000::bigint` / `'2025-01-01'::timestamptz`);
  это уже принято в существующих range-тестах. Полиморфные типы исключены
  сознательно (Decision 1).

- **[Risk] `max()` по большому числу партиций**: на таблицах с тысячами партиций
  `max(control)` может быть небесплатным. → Mitigation: в v1 число партиций
  мало (фиксированное окно + DEFAULT), а `max()` по декларативно-партиционирован-
  ной таблице использует index-only scan при наличии индекса на control; для
  scope этапа это приемлемо. Оптимизация (кэш якоря в `part_config`) — будущий
  change, если потребуется.

- **[Trade-off] Имя int-партиции только по нижней числовой границе**: не
  настраивается через `datetime_string` (тот — только для time). → Соответствует
  PLAN.md и комментарию `part_config.datetime_string` («для int игнорируется»).
  Кастомизация int-имён — вне v1.

- **[Risk] `int_start` вне выравнивания шага**: если пользователь задаст
  `int_start`, не кратный шагу (например, шаг 1000, `int_start=500`), якорь
  для пустой таблицы будет 500, и границы окна — `[500,1500)`, `[1500,2500)`, …,
  что не совпадает с «выровненным» окном `[0,1000)…`, которое получилось бы при
  наличии данных с max=999. → Mitigation: это допустимое поведение (якорь =
  int_start по спецификации для пустой таблицы); документируется в README.
  Принудительное выравнивание `int_start` — не делаем, чтобы не удивлять
  пользователя неочевидным изменением его значения.

- **[Risk] Отрицательные значения control**: `floor(max/step)*step` корректно
  работает и для отрицательных `max` (например, max=-1, step=1000 → floor(-0.001)
  *1000 = -1000). → Не требует отдельной обработки.

## Migration Plan

Изменение аддитивно для `int` и обратно совместимо для `range`: добавляются
перегрузки функций и новая ветка логики; существующие range-сигнатуры и их
поведение не меняются. Для апгрейда достаточно пересоздать расширение
(`DROP EXTENSION partman_lite CASCADE; CREATE EXTENSION partman_lite;`) —
тестовая БД пересоздаётся в Docker. Откат — вернуть предыдущую версию
`sql/partman_lite--1.0.sql` (int-перегрузки исчезнут, range продолжит работать).
Versioning-миграция через отдельный `.sql`-файл версии будет оформлена в
будущем change по versioning'у.

## Open Questions

Нет. Все решения в рамках скоупа приняты; `run_maintenance`, sweep DEFAULT и
retention намеренно отложены в следующие changes.
