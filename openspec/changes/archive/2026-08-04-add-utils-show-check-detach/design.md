## Context

Этапы 2–7 построили полное ядро partman-lite: `part_config`, безопасный
`_create_single_partition` (ATTACH+CHECK, перенос строк из DEFAULT), якоря
range/int, `create_parent`/`create_partition`/`premake_partitions`,
`run_maintenance` и retention. На этапе 6 уже реализованы внутренние хелперы,
которые этот change переиспользует для инспекции и ручного открепления:

- `_parse_parent_table(p_parent text) → (schema name, table name)` — разбор
  `schema.table` и проверка schema-qualified имени (даёт понятную ошибку для
  имени без схемы).
- `_partition_bounds(p_parent_oid regclass) → TABLE(part_name text, range_end text)`
  — обход `pg_inherits` + `pg_get_expr(c.relpartbound, c.oid)`, разбор
  `FOR VALUES FROM (...) TO (...)`; для DEFAULT и `MINVALUE/MAXVALUE` возвращает
  `range_end = NULL`. Это готовый механизм чтения границ партиций.
- `_dispose_partition(p_parent, p_part_name, p_mode)` — обычный `DETACH PARTITION`
  (non-concurrent) для режима `detach`; идентификаторы экранируются через
  `format('%I')`. Используется retention'ом.
- Знание о DEFAULT-партиции `<parent>_default` (создаётся в
  `_create_default_partition`).

Всё, что нужно этому change'у, — обёрнуть эти хелперы в публичный API. Мотивация —
см. proposal.md (Why).

## Goals / Non-Goals

**Goals:**
- Реализовать `show_partitions(p_parent text)` — публичный инспекционный вывод
  партиций с границами (включая DEFAULT с NULL-границами и признаком DEFAULT).
- Реализовать `check_default(p_parent text) RETURNS bigint` — счётчик строк в
  DEFAULT-буфере.
- Реализовать `detach_partition(p_parent text, p_partition text) RETURNS void` —
  публичное ручное открепление партиции (обычный `DETACH`, как в retention); с
  защитой DEFAULT и валидацией входа.

**Non-Goals:**
- **Конкурентный detach (`DETACH PARTITION CONCURRENTLY`)** — технически невозможен
  для partman-lite: запрещён из функции/процедуры и невозможен при наличии
  DEFAULT-партиции (см. Decision 4). Выведен из скоупа; любой альтернативный
  механизм — отдельный будущий change.
- `update_config()`/`remove_parent()` — будущие changes.
- Возврат самих строк DEFAULT из `check_default` (только счётчик); инспекция
  данных — через прямой `SELECT` пользователя.
- Сортировка/фильтрация партиций по границам внутри `show_partitions` — возвращается
  весь список; обработка на стороне вызывающего.

## Decisions

### 1. `show_partitions` — расширение `_partition_bounds` нижней границей и признаком DEFAULT

Существующий `_partition_bounds` возвращает только `(part_name, range_end)` —
этого достаточно для retention, но не для инспекции (нет `range_start`, нет явного
признака DEFAULT). Рассмотрены варианты:

- **(Выбрано) Новый хелпер `_partition_bounds_full(p_parent_oid regclass) RETURNS
  TABLE(part_name text, range_start text, range_end text, is_default boolean)`**
  через тот же `pg_get_expr(c.relpartbound, c.oid)`, но с разбором обеих границ:
  - Нижняя: текст между `FROM (` и `)` (или после `FROM (MINVALUE)`); `MINVALUE` → NULL.
  - Верхняя: текст между ` TO (` и `)` (уже есть в `_partition_bounds`); `MAXVALUE`/нет `TO` → NULL.
  - `is_default`: `pg_get_expr(...) = 'DEFAULT'` (точное совпадение выражения
    bounds) — надёжнее, чем проверка имени `<table>_default`, т.к. опирается на
    сами bounds, а не на конвенцию именования.
  `show_partitions` проверяет регистрацию (через чтение `part_config`), разбирает
  имя через `_parse_parent_table`, получает oid родителя (`p_parent::regclass`) и
  возвращает результат `_partition_bounds_full` как есть.
- **Не выбрано: расширить сам `_partition_bounds`** лишними колонками — это
  потянуло бы правку retention (этап 6) без необходимости и нарушило бы
  «аддитивность» change'а. Поэтому отдельный `_partition_bounds_full`; старый
  `_partition_bounds` не трогается.

Границы возвращаются как `text` (как в `_partition_bounds`), а не
`timestamptz`/`bigint`, потому что `show_partitions` — диагностическая функция
для обоих типов; приведение к конкретному типу — ответственность вызывающего
(как уже сделано в `_list_partitions_le` ×2 перегрузках). Это сохраняет единый
набор столбцов для range и int.

### 2. `check_default` — прямой `count(*)` по DEFAULT-партиции

`check_default(p_parent text) RETURNS bigint`:
1. Проверка регистрации: `SELECT 1 FROM part_config WHERE parent_table = p_parent`
   → `IF NOT FOUND RAISE EXCEPTION USING ERRCODE = '42P01'`.
2. `_parse_parent_table(p_parent)` → `(schema, table)` (проверка schema-qualified).
3. `EXECUTE format('SELECT count(*) FROM %I.%I', schema, table || '_default')` → вернуть как `bigint`.

Имя DEFAULT-партиции фиксировано конвенцией `<table>_default` (см.
`_create_default_partition`), поэтому `%I` для `schema` и `table || '_default'`
безопасно и без SQL-инъекций. `count(*)` маршрутизируется планировщиком в DEFAULT
(явное имя таблицы), а не в родителя — поэтому считает именно буфер, а не все
партиции. Альтернатива (`SELECT count(*) FROM <parent> WHERE <control> NOT IN
<окно>`) отвергнута: она требует знания границ всех партиций иfull-scan'а родителя,
тогда как прямое имя DEFAULT — index-only/seq-scan только буфера.

Подсчёт не модифицирует данные и не трогает сам объект DEFAULT — функция `RETURNS
bigint`, без DDL/DML сверх `SELECT count(*)`.

### 3. `detach_partition` — обычный путь через `_dispose_partition`

`detach_partition(p_parent text, p_partition text)`:

1. Проверка регистрации (`part_config`, иначе `42P01`) и `_parse_parent_table`
   (проверка schema-qualified родителя).
2. **Защита DEFAULT**: если `p_partition` (последний компонент имени) равен
   `<table>_default` → `RAISE EXCEPTION 'DEFAULT-партиция не может быть откреплена'
   USING ERRCODE = '55000'`. DEFAULT — буфер, его открепление сломало бы концепцию
   окна; это явный отказ.
3. **Проверка, что `p_partition` — действительно партиция родителя**: запрос по
   `pg_inherits` (`inhparent = p_parent::regclass AND child.relname =
   <последний компонент p_partition>`); если не найдено → `RAISE EXCEPTION USING
   ERRCODE = '42P01'`. Это даёт читаемую ошибку для несуществующей партиции и
   защищает от передачи произвольного имени таблицы в DDL.
4. **Открепление**: делегировать в существующий `_dispose_partition(p_parent,
   p_partition, 'detach')` (там `ALTER TABLE ... DETACH PARTITION`, `format('%I')`,
   `ACCESS EXCLUSIVE` на родителя — короткая блокировка, как в retention).
   Переиспользование избегает дублирования DDL.

`p_partition` принимается как `text`; для сравнения с `relname` и передачи в DDL
берётся последний компонент после `.` (через `split_part(..., '.', N)`), чтобы
пользователь мог передавать имя как с указанием схемы (`public.events_2000_01_01`),
так и без (`events_2000_01_01`).

### 4. Почему НЕ поддерживается `DETACH PARTITION CONCURRENTLY`

Изначально в proposal/tasks предполагался флаг `p_concurrently`, делегирующий в
`ALTER TABLE ... DETACH PARTITION ... CONCURRENTLY` (PG 14+). При реализации
выяснилось, что этот путь **технически невозможен** для partman-lite на двух
независимых уровнях:

1. **`CONCURRENTLY` нельзя выполнить из функции/процедуры.** Вызов `detach_partition`
   — это вызов PL/pgSQL-функции, а любая функция исполняется внутри неявного блока
   транзакции; Postgres отвергает `DETACH CONCURRENTLY` с ошибкой
   `25006`/`ActiveSqlTransaction`: *«ALTER TABLE ... DETACH CONCURRENTLY cannot be
   executed from a function»*. Проверено, что PROCEDURE-обёртка даёт ту же ошибку
   (тело процедуры приравнивается к функции для этого ограничения). То есть
   обернуть `CONCURRENTLY` в PL/pgSQL в принципе нельзя.
2. **`CONCURRENTLY` запрещён при наличии DEFAULT-партиции.** Даже как сырой
   top-level оператор в autocommit `ALTER TABLE ... DETACH PARTITION ...
   CONCURRENTLY` падает с *«cannot detach partitions concurrently when a default
   partition exists»*. Поскольку DEFAULT-партиция — основа концепции partman-lite
   (создаётся всегда при регистрации), конкурентный detach для управляемой таблицы
   невозможен в принципе, вне зависимости от обёртки.

Следствие: флаг `p_concurrently` убран; `detach_partition` делает обычный `DETACH`
(через `_dispose_partition`), берущий короткий `ACCESS EXCLUSIVE` на родителя —
операция сервисного окна, как и retention. Это совпадает с поведением pg_partman
(он тоже использует обычный DETACH) и с заметкой в design-этапа 6, где CONCURRENTLY
уже помечался как «будущий change». При желании предложить конкурентный путь
потребуется принципиально иной механизм (например, откреплять DEFAULT на время
операции — что противоречит концепции буфера), и это отдельный будущий change.

### 5. Валидация входа — единый шаблон с существующими публичными функциями

Все три функции проверяют регистрацию через `SELECT ... FROM part_config WHERE
parent_table = p_parent INTO ...; IF NOT FOUND → RAISE EXCEPTION 'Таблица % не
зарегистрирована' USING ERRCODE = '42P01'` (как в `create_partition`,
`premake_partitions`, `_apply_retention`). Проверка schema-qualified имени — через
`_parse_parent_table`, вызываемую **до** проверки регистрации: так имя без схемы
(напр. `events`) получает осмысленную ошибку `22023` «требуется schema.table», а не
«не зарегистрирована» (ведь `part_config` хранит полные имена вида `public.events`).

## Risks / Trade-offs

- **[Risk] Парсинг `pg_get_expr` хрупок к будущим форматам DDL** (тот же риск,
  что на этапе 6): `_partition_bounds_full` разбирает `FROM (...) TO (...)`.
  → Mitigation: формат стабилен с PG 10 и не менялся; `pg_get_expr` — публичный
  документированный путь. Тесты покрывают разбор range/int/DEFAULT/MINVALUE/MAXVALUE.
  При выходе новой PG — отдельный change (как зафиксировано в этапе 6).

- **[Risk] `check_default` считает строки из DEFAULT-партиции, но не отличает
  «строки вне окна» от «строк, которые теоретически могли бы попасть в
  существующую партицию, но попали в DEFAULT раньше»**. В steady-state
  (создание партиций переносит попадающие строки — этап 7) DEFAULT содержит
  только значения вне созданных партиций, так что счётчик корректно отражает
  буфер. → Mitigation: это ожидаемое поведение; функция возвращает ровно то, что
  физически лежит в `<parent>_default`. Документируем в README, что после
  `run_maintenance`/`premake_partitions` DEFAULT содержит лишь «настоящие» stragglers.

- **[Trade-off] `detach_partition` не запускает premake/retention** — это
  сознательно: функция делает ровно одно действие (открепляет), в отличие от
  `run_maintenance`. → Соответствует PLAN.md (обёртка для ручного открепления);
  пользователь сам решает, нужно ли после достроить окно.

- **[Risk] Обычный `DETACH` берёт `ACCESS EXCLUSIVE` на родителя** (короткая
  блокировка записи на время открепления). → Mitigation: это заявленное поведение
  (как в retention этапа 6) — операция сервисного окна. Конкурентный detach
  невозможен по причинам Decision 4; будущий change мог бы предложить иной
  механизм, но это потребует изменить концепцию DEFAULT-буфера.

- **[Risk] Откреплённая через `detach_partition` партиция «оторвана» от окна**:
  последующий `run_maintenance` не вернёт её автоматически (она больше не партиция).
  → Mitigation: это заявленное поведение режима detach (как в retention этапа 6);
  ответственность за дальнейшую судьбу таблицы — на пользователе.

## Migration Plan

Изменение аддитивно: добавляются новые функции (`show_partitions`,
`check_default`, `detach_partition`, внутренний `_partition_bounds_full`) и ничего
не переопределяется и не удаляется; поведение существующих функций идентично.
Для апгрейда достаточно пересоздать расширение
(`DROP EXTENSION partman_lite CASCADE; CREATE EXTENSION partman_lite;`) — тестовая
БД пересоздаётся в Docker. Откат — вернуть предыдущую версию
`sql/partman_lite--1.0.sql` (новые функции исчезнут, существующие продолжат
работать; `show_partitions`/`check_default`/`detach_partition` станут недоступны).
Изменений схемы `part_config` нет.

## Open Questions

Нет. Все решения в рамках скоупа приняты; `update_config`/`remove_parent`
намеренно отложены в следующие changes. Конкурентный detach (`CONCURRENTLY`)
признан невозможным для текущей концепции partman-lite (см. Decision 4) и
выведен из скоупа.
