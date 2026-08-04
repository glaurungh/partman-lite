## Context

Этапы 3–5 реализовали регистрацию (`create_parent`), создание отдельной партиции
по границам (`create_partition`, перегрузки range и int) и автоматическое
дозаполнение окна (`premake_partitions`, range и int). Все три стратегии опираются
на общие хелперы: `_parse_parent_table`, `_validate_interval`, `_check_*`,
`_create_default_partition`, `_create_single_partition` (безопасный ATTACH+CHECK)
и два якоря — `_get_time_anchor(interval)` и `_get_int_anchor(schema, table,
control, step, int_start)`. Мотивация нового этапа — см. proposal.md (Why).

В `part_config` уже заложены, но пока нигде не используются: `retention_mode`
(`drop | detach | none`, `CHECK`-ограничен на уровне таблицы), `retention`
(порог, `text`, `NULL` ⇒ off) и `automatic_maintenance boolean DEFAULT true`.
То есть «фундамент» для обслуживания готов — нужно построить цикл обхода
`part_config` и шаг retention поверх уже существующих хелперов.

## Goals / Non-Goals

**Goals:**
- Реализовать `run_maintenance(p_parent text DEFAULT NULL)` как единую точку
  обслуживания: при `NULL` обходит все строки с `automatic_maintenance = true`,
  иначе обслуживает одну явно указанную зарегистрированную таблицу.
- Реализовать шаг retention: вычисление порога `cutoff` относительно текущего
  якоря (range → `interval`, int → `bigint`) и выбытие партиций по условию
  `range_end <= cutoff` в режимах `drop` (`DROP TABLE`) и `detach`
  (`DETACH PARTITION`); `none`/`NULL` ⇒ no-op.
- Зафиксировать порядок шагов: сначала `premake_partitions`, затем retention, на
  одном и том же текущем якоре.
- Гарантировать, что DEFAULT-партиция никогда не выбывает.

**Non-Goals:**
- Sweep DEFAULT (перенос строк из DEFAULT) — этап `add-sweep-default`;
  `run_maintenance` спроектирован так, чтобы добавить sweep-шаг позже без
  изменения контракта.
- `DETACH PARTITION CONCURRENTLY` и публичная `detach_partition` с флагом —
  этап `add-utils-show-check-detach`; здесь используется обычный `DETACH`.
- `update_config()`/`remove_parent()`, `show_partitions`, `check_default` —
  будущие этапы.
- Ведение журнала ошибок / continue-on-error: v1 прерывается на первой ошибке
  (см. Decision 7 и Risks).
- Versioning-миграция (отдельный `.sql` версии) — будущий change по versioning'у.

## Decisions

### 1. Контракт `run_maintenance(p_parent text DEFAULT NULL) RETURNS void`

`p_parent IS NULL` ⇒ режим «все таблицы»: `FOR ... IN SELECT parent_table FROM
part_config WHERE automatic_maintenance ORDER BY parent_table LOOP` с вызовом
одной и той же внутренней процедуры обслуживания. `p_parent` задан ⇒ режим
«одна таблица»: разбор имени через `_parse_parent_table` (даёт проверку
schema-qualified), проверка наличия строки в `part_config` (иначе ошибка
`42P01`), вызов внутренней процедуры обслуживания. Перегрузки не нужны — один
параметр с `DEFAULT NULL` покрывает оба режима.

### 2. Внутренняя процедура `_run_maintenance_one(p_parent text)`

Чтобы не дублировать логику между двумя режимами, вся работа инкапсулируется в
`_run_maintenance_one(p_parent text) RETURNS void` (internal, без `DEFAULT`),
которая:

1. Читает всю строку `part_config` для `p_parent` (`SELECT ... INTO` с проверкой
   `IF NOT FOUND → RAISE EXCEPTION`).
2. `_parse_parent_table` → `(schema, table)`.
3. **Шаг premake**: `PERFORM premake_partitions(p_parent)` (существующая функция,
   уже умеет range и int, идемпотентна, безопасна — ATTACH+CHECK).
4. **Шаг retention**: `PERFORM _apply_retention(p_parent)` (новый хелпер,
   Decision 3).

Порядок «premake → retention» фиксирован (см. Requirement: Порядок шагов).
`run_maintenance` в режиме «все» просто итерирует и вызывает `_run_maintenance_one`.

### 3. Хелпер `_apply_retention(p_parent text)` — вычисление порога и выбор партиций

Вся retention-логика инкапсулирована в `_apply_retention(p_parent text) RETURNS void`:

1. Чтение строки конфига: `retention_mode`, `retention`, `partition_type`,
   `partition_interval`, `control`, `datetime_string`, `int_start`.
2. **Ранний выход**: если `retention_mode = 'none'` ИЛИ `retention IS NULL` →
   `RETURN` (no-op). Это покрывает оба сценария «retention выключен».
3. Вычисление текущего якоря и порога `cutoff` (по `partition_type`):
   - `range`: `v_anchor := _get_time_anchor(partition_interval::interval)`;
     `v_cutoff := v_anchor − retention::interval` (тип `timestamptz`).
   - `int`: `v_step := partition_interval::bigint`;
     `v_anchor := _get_int_anchor(schema, table, control, v_step, int_start)`;
     `v_cutoff := v_anchor − retention::bigint` (тип `bigint`).
4. Получение списка выбывающих партиций — через новый хелпер
   `_list_partitions_le(text, anyelement)` (Decision 4): возвращает имена партиций
   родителя (минус DEFAULT), чья верхняя граница `<= cutoff`.
5. Для каждой партиции из списка — `_dispose_partition(...)` (Decision 5) по
   режиму `drop`/`detach`.

Якорь `v_anchor` вычисляется здесь же (а не берётся «из premake»), но это тот же
якорь, что и в `premake_partitions` — `_get_time_anchor`/`_get_int_anchor`
детерминированы в пределах транзакции (`now()` фиксируется на момент начала
транзакции в PG; `max(control)` стабилен в рамках нашей же транзакции, т.к. мы не
меняем данные). Таким образом «один и тот же якорь» из Requirement выполняется.

### 4. Разбор границ существующих партиций: `pg_class` + `pg_get_expr` (NOT catalog ranges)

Postgres НЕ хранит границы партиций в удобной таблице — они доступны только через
DDL-инспекцию. Рассмотрены варианты:

- **(Выбрано) `_partition_bounds(parent_oid) RETURNS TABLE(part_name text,
  range_end text)`** через разбор `pg_class.relpartbound`/`pg_get_expr`: для
  каждого наследника родителя (через `pg_inherits`) читаем `pg_get_expr(
  c.relpartbound, c.oid)` — это строка вида
  `FOR VALUES FROM (MINVALUE) TO ('2026-02-01 00:00:00+00')` для range или
  `FOR VALUES FROM (3000) TO (4000)` для int. DEFAULT даёт `DEFAULT` (нет `TO`).
  Парсим текст после ` TO (` до завершающей `)`, исключая `MINVALUE`/`MAXVALUE`.
  Возвращаем `(relname, range_end_text)`. Затем `_apply_retention` приводит
  `range_end_text` к нужному типу (`timestamptz`/`bigint`) и сравнивает с cutoff.
- `pg_partitioned_table`/системные `*PartitionBound`: таких колонок нет; границы
  хранятся в `pg_class.relpartbound` (node tree), единственный текстовый путь —
  `pg_get_expr`. Альтернатив — нет.

**Почему парсим `range_end`, а не `range_start`**: условие выбытия по
спецификации — именно `range_end <= cutoff` (партиция «полностью прошла» за
порог своей верхней границей). Это исключает частичное перекрытие партиции с
порогом и делает выбытие атомарно верным: партиция, начавшаяся до cutoff, но
кончающаяся после, НЕ выбывает (её данные частично «актуальны»).

Реализация `_list_partitions_le`: обёртка над `_partition_bounds`, которая
фильтрует `range_end <= cutoff` (с приведением типа) и исключает DEFAULT (по
отсутствию `TO` / по имени `<table>_default`). Чтобы избежать `anyelement` в SQL
(PL/pgSQL не поддерживает полиморфные локальные переменные), хелпер реализуется
**двумя перегрузками**: `_list_partitions_le(p_parent text, p_cutoff timestamptz)`
и `_list_partitions_le(p_parent text, p_cutoff bigint)`, каждая приводит
`range_end_text` к своему типу и сравнивает. `_apply_retention` вызывает нужную
перегрузку по `partition_type`.

### 5. `_dispose_partition(p_parent text, p_part_name text, p_mode text)` — DROP vs DETACH

- `p_mode = 'drop'`: `EXECUTE format('DROP TABLE %I.%I', schema, p_part_name)`.
  Удаляет таблицу целиком (с данными). Имя схемы/таблицы — через `format('%I')`.
- `p_mode = 'detach'`: `EXECUTE format('ALTER TABLE %I.%I DETACH PARTITION %I.%I',
  schema, parent, schema, p_part_name)`. Обычный (non-concurrent) DETACH: таблица
  остаётся standalone, данные сохраняются. Требует `ACCESS EXCLUSIVE` на родителя
  — допустимо в окне обслуживания.
- `p_mode = 'none'`: невозможный путь (отсечён ранним выходом в `_apply_retention`),
  но `ELSE RAISE EXCEPTION` для надёжности — защита от будущих значений.

`DROP`/`DETACH` идемпотентны «сверху»: если партиция уже выбыла (повторный вызов
`run_maintenance`), её просто нет в `_list_partitions_le` — повторного выбытия не
происходит. Никаких отдельных `IF EXISTS` не требуется, т.к. мы работаем со
списком реально существующих партиций.

### 6. DEFAULT никогда не выбывает — гарантия на уровне выборки

В `_partition_bounds` DEFAULT-партиция возвращает `range_end = NULL` (нет `TO`
в выражении bounds), а `_list_partitions_le` фильтрует по `range_end IS NOT NULL`
и `range_end <= cutoff`. Дополнительно DEFAULT можно опознать по имени
(`<table>_default`) или по `pg_class.relispartition = true` + `relpartbound =
'DEFAULT'`. Берём комбинированную проверку (нет `TO` И имя не оканчивается на
`_default`), чтобы условие было робастным. Это формализует Requirement
«DEFAULT-партиция не затрагивается retention».

### 7. Обработка ошибок: прерывание, без continue-on-error

`run_maintenance` в режиме «все таблицы» при ошибке обслуживания одной таблицы
(например, `ATTACH`-конфликт строки DEFAULT в `premake_partitions`, или
`retention::interval` не парсится) возбуждает исключение и прерывает обход — v1
не маскирует ошибки и не ведёт журнал. Обоснование: простота, предсказуемость;
`run_maintenance` вызывается пользователем/планировщиком, который и должен увидеть
провал. Continue-on-error + журнал — отдельный будущий change (создаст MODIFIED
требование «Обход»), если потребуется; сейчас это явно Non-Goal.

### 8. Целевая PostgreSQL — 16 (достаточно 14+)

Используемые механизмы: `DETACH PARTITION` (PG 11+ для non-concurrent),
`DROP TABLE`, `pg_get_expr`/`pg_class.relpartbound` (существует издревле),
арифметика `interval` и `bigint`, `now()`/транзакция. `DETACH PARTITION
CONCURRENTLY` (нужен PG 14+) в этом change НЕ используется — обычный DETACH
доступен с PG 11. Таким образом PG 14+ (заявленный минимум проекта) полностью
покрывает требования; тестирование ведётся на `postgres:16` (PLAN.md).

## Risks / Trade-offs

- **[Risk] Парсинг `pg_get_expr` хрупок к будущим форматам DDL**: строка bounds
  (`FOR VALUES FROM (...) TO (...)`) теоретически может измениться в новой мажорной
  PG. → Mitigation: формат стабилен с PG 10 и не менялся; `pg_get_expr` — это
  публичный, документированный путь инспекции bounds. Тесты явно покрывают разбор
  range и int bounds, включая DEFAULT и `MINVALUE/MAXVALUE`. При выходе новой PG —
  обновим парсер отдельным change.

- **[Risk] Несовместимый тип `retention` с `partition_type`**: если пользователь
  задал `retention_mode='drop'`, `partition_type='range'`, но `retention='5000'`
  (число вместо `interval`), `retention::interval` возбудит ошибку уже в
  `_apply_retention`. → Mitigation: ошибка явная и понятная (от Postgres,
  `22023`/`22007`); валидация `retention` по типу при `update_config`/`create_parent`
  — будущий change (сейчас `retention` в `part_config` хранится как `text` без
  `CHECK` на тип, и `create_parent` его не принимает). Документируем ожидаемый
  формат в README.

- **[Risk] `detach` оставляет orphan-таблицы**: откреплённые партиции копятся как
  standalone-таблицы, если пользователь их не чистит. → Mitigation: это заявленное
  поведение режима `detach` (как у pg_partman) — «отцепить, но не терять данные».
  Ответственность за дальнейшую судьбу таблиц — на пользователе. Документируем.

- **[Trade-off] Обычный `DETACH`, не `CONCURRENTLY`**: `DETACH PARTITION` берёт
  `ACCESS EXCLUSIVE` на родителя и кратко блокирует запись. → Соответствует v1
  (окно обслуживания); `CONCURRENTLY` и флаг `p_concurrently` — этап
  `add-utils-show-check-detach`, добавим в публичную `detach_partition` и
  опционально в retention позже.

- **[Risk] `max(control)` по int-родителю на большом окне**: `_get_int_anchor`
  уже использует `max()` (этап 5); при большом числе партиций может быть
  небесплатен. → Mitigation: в v1 окно фиксировано и мало; `max()` использует
  index-only scan при наличии индекса на control. Кэш якоря в `part_config` —
  будущий change, если потребуется (тот же риск, что и на этапе 5).

- **[Risk] Якорь `now()` фиксируется на начало транзакции**: если
  `run_maintenance` долго выполняется (много таблиц), якорь `range` для поздних
  таблиц остаётся тем же, что для ранних — это корректно и даже желательно
  (консистентность в рамках одного прогона). → Mitigation: поведение документируем;
  никаких действий не требуется.

## Migration Plan

Изменение аддитивно: добавляются новые функции (`run_maintenance`,
`_run_maintenance_one`, `_apply_retention`, `_partition_bounds`,
`_list_partitions_le` ×2, `_dispose_partition`) и ничего не переопределяется и не
удаляется; поведение существующих функций и `range`/`int` идентично. Для апгрейда
достаточно пересоздать расширение
(`DROP EXTENSION partman_lite CASCADE; CREATE EXTENSION partman_lite;`) — тестовая
БД пересоздаётся в Docker. Откат — вернуть предыдущую версию
`sql/partman_lite--1.0.sql` (новые функции исчезнут, существующие продолжат
работать; `run_maintenance` просто станет недоступна). Никаких изменений схемы
`part_config` нет (колонки `retention_*` и `automatic_maintenance` уже существуют).

## Open Questions

Нет. Все решения в рамках скоупа приняты; sweep DEFAULT, `detach_concurrently`,
`update_config`/`remove_parent` и утилиты `show_partitions`/`check_default`
намеренно отложены в следующие changes.
