## Context

Этап 3 (`add-create-parent`) реализовал `create_parent()` и внутренние хелперы:
`_create_single_partition` (безопасный ATTACH+CHECK-паттерн), `_get_time_anchor`,
`_generate_partition_name`, `_parse_parent_table`, таблицу `part_config`. Сейчас
окно строится только однажды — в момент регистрации. Нужны две публичные операции
для уже зарегистрированных таблиц: явное создание одной партиции и автоматический
premake окна. Мотивация — в proposal.md (Why). Реализуется только `range`;
`int` — отдельный change.

## Goals / Non-Goals

**Goals:**
- `create_partition()` — публичная функция создания одной партиции по явным
  границам `[start, end)`.
- `premake_partitions()` — публичная функция дозаполнения окна вокруг текущего
  якоря по настройкам `part_config`.
- Обе функции идемпотентны и безопасны при наличии строк в DEFAULT.

**Non-Goals:**
- `run_maintenance()` и цикл обхода `part_config` — этап `add-maintenance-and-retention`.
- Int-партиционирование — этап `add-int-partitioning`.
- Перенос строк из DEFAULT (sweep), retention, `update_config()`/`remove_parent()`.
- Выборка якоря по данным (max/min контрольной колонки); якорь времени остаётся
  `date_trunc` от `now()` (как в `_get_time_anchor`).

## Decisions

### 1. Повторное использование `_create_single_partition` как единственного DDL-пути

Обе новые функции не дублируют логику создания. `create_partition()` после
валидации аргументов вызывает существующий `_create_single_partition(schema, table,
control, start, end, fmt)`, который уже инкапсулирует безопасный паттерн
(`CREATE TABLE ... LIKE parent INCLUDING ALL` → `ADD CONSTRAINT ... CHECK ... NOT VALID`
→ `ATTACH PARTITION ... FOR VALUES FROM ... TO ...` → `DROP CONSTRAINT`) и
идемпотентность (если партиция с таким именем уже прикреплена — no-op).

**Альтернатива**: дублировать DDL в каждой функции — нарушает DRY, расходится
поведение ошибок/идемпотентности.

### 2. `create_partition()` принимает `p_range_start`/`p_range_end` типа `timestamptz`

На этом этапе поддерживается только `range`, поэтому границы — дата/время.
Тип `timestamptz` (а не `anyelement`, как в дальнейших планах PLAN.md) выбран
сознательно: упрощает валидацию, совместим со всеми date/timestamp control-колонками
(приведение выполнит PostgreSQL), и не обещает `int`-поддержку раньше, чем она
реализована. Когда добавится `int` (`add-int-partitioning`), сигнатуру можно
обобщить или перегрузить.

**Альтернатива**: `anyelement` уже сейчас — усложняет валидацию и вводит
неоднозначность до реализации int-ветки.

### 3. Формат имени партиции берётся из `part_config.datetime_string`

Имя для новой партиции вычисляется через `_generate_partition_name(table, start, fmt)`,
где `fmt = COALESCE(part_config.datetime_string, 'YYYY_MM_DD')` — тот же подход,
что в `create_parent()`. Это гарантирует совпадение имён при ручном и автоматическом
создании для одного диапазона (основа идемпотентности).

### 4. `premake_partitions()` вычисляет окно ровно как `create_parent()`

Якорь: `_get_time_anchor(partition_interval::interval)`. Цикл смещений:
`FOR v_offset IN -premake_past .. premake_future LOOP`, границы
`start = anchor + offset * interval`, `end = start + interval`. На каждой итерации
вызывается `_create_single_partition`. Так как хелпер идемпотентен, повторный
premake полного/частичного окна — no-op для уже существующих партиций.

**Наследование конфликта DEFAULT → premake**: поскольку premake строится поверх
того же ATTACH-пути, что и `create_partition`, конфликтующая строка в DEFAULT
(значение попадает в диапазон одной из недостающих партиций окна) прерывает
операцию с ошибкой — ровно как в сценарии «Конфликт строки DEFAULT» для
`create_partition`. Разрешение конфликта (перенос строк во временную таблицу →
партицию) — отдельная возможность обслуживания (`add-sweep-default`,
`add-maintenance-and-retention`); premake намеренно не маскирует ошибку.

### 5. Валидация: «зарегистрирован в part_config»

Обе функции в начале проверяют наличие строки в `part_config` для `p_parent`
и в случае отсутствия возбуждают `RAISE EXCEPTION ... USING ERRCODE = '42P01'`
(undefined_table — согласуется с `_check_parent_table` этапа 3). Имя разбирается
через `_parse_parent_table` (что даёт и проверку schema-qualified имени).
Двойная регистрация/перевалидация PARTITION BY здесь не делается — таблица уже
была валидирована при `create_parent()`.

### 6. Размещение в SQL-файле

Две новые функции добавляются в конец `sql/partman_lite--1.0.sql`, после
`create_parent()`. Все идентификаторы экранируются через `format()` с `%I`/`%L`
(как в существующих хелперах) — без SQL-инъекций. Целевая СУБД — PostgreSQL 16
(тесты в Docker, `postgres:16`); PG 14+ достаточен для используемых механизмов
(`ATTACH PARTITION`, `NOT VALID` CHECK), PG 16 выбран как стабильная текущая LTS.

## Risks / Trade-offs

- **[Risk] Конфликт строки DEFAULT с диапазоном новой партиции**: PostgreSQL НЕ
  позволяет строке оставаться в DEFAULT, если её значение попадает в диапазон
  вновь прикрепляемой партиции — `ATTACH PARTITION` завершается ошибкой
  `updated partition constraint for default partition ... would be violated by
  some row` (поверено эмпирически на `postgres:16`). Поэтому `create_partition`
  и `premake_partitions` при таком конфликте возбуждают ошибку и НЕ создают
  партицию; строка остаётся в DEFAULT. → Mitigation: поведение явно описано в
  сценариях «Конфликт строки DEFAULT»; перенос строк (временная таблица →
  `DELETE ... RETURNING` → `INSERT` по паттерну Crunchy) — отдельная возможность
  обслуживания, этапы `add-sweep-default` и `add-maintenance-and-retention`.
  Сценарий «Создание работает при наличии строк в DEFAULT» использует строки
  ВНЕ нового диапазона, где конфликта нет.

- **[Risk] Сдвиг якоря во времени между вызовами**: `premake_partitions` берёт
  `now()`, поэтому при вызове в разные моменты границы «текущей» партиции могут
  отличаться (например, переход через полночь для daily). → Mitigation: это
  intended behavior окна вокруг «сейчас»; идемпотентность гарантирует отсутствие
  дубликатов, а лишние партиции не вредят.

- **[Trade-off] Только `timestamptz`-границы в `create_partition`**: сужает
  применимость до range/time, что совпадает со скоупом этапа. → Расширение до
  int — в `add-int-partitioning`.

- **[Risk] Ручное создание партиции с тем же именем, что у существующей таблицы**:
  если пользователь заранее создал standalone-таблицу с именем, совпадающим с
  генерируемым, и она НЕ прикреплена как партиция, `_create_single_partition`
  попытается ATTACH её и может упасть на несовместимости. → Mitigation: это уже
  покрыто поведением существующего хелпера этапа 3; новая функция не добавляет риска.

## Migration Plan

Изменение чисто аддитивное: добавляются две функции. Существующие объекты и
поведение не меняются. Для апгрейда достаточно пересоздать расширение
(`DROP EXTENSION partman_lite CASCADE; CREATE EXTENSION partman_lite;`) —
тестовая БД пересоздаётся в Docker, продакшен-меграция через новый `.sql`-файл
версии будет оформлен в отдельном change по versioning'у. Откат — удалить функции.

## Open Questions

Нет. Все решения в рамках скоупа приняты; int-обобщение и `run_maintenance`
намеренно отложены в следующие changes.
