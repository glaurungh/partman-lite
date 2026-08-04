## Why

После этапов 3–5 partman-lite умеет регистрировать таблицы, строить и
дозаполнять окно партиций (range и int) вокруг текущего якоря. Однако окно
только растёт вперёд и не очищается от старых партиций: отсутствует
автоматический «сборщик мусора» (retention), а также единая точка запуска
обслуживания, которая обходила бы все зарегистрированные таблицы. Без этого
число партиций растёт неограниченно, а пользователю приходится вручную
вызывать `premake_partitions` для каждой таблицы. Кроме того, в `part_config`
уже заложены, но нигде не используются колонки `retention_mode`
(`drop | detach | none`), `retention` (порог) и `automatic_maintenance` —
именно их должен употреблять цикл обслуживания.

## What Changes

- Добавляется **единая точка обслуживания** `run_maintenance(p_parent text
  DEFAULT NULL)`: при `p_parent = NULL` обходит все строки `part_config` с
  `automatic_maintenance = true`, иначе обслуживает одну явно указанную
  таблицу (она должна быть зарегистрирована — иначе ошибка).
- Для каждой обслуживаемой таблицы выполняется: (1) `premake_partitions`
  (достраивание окна), (2) **retention**. Перенос строк из DEFAULT
  (sweep_default) — отдельный этап `add-sweep-default` и сюда сознательно
  НЕ входит; `run_maintenance` спроектирован так, чтобы sweep-шаг мог быть
  добавлен позже без изменения контракта.
- **Retention**: если `retention_mode = 'none'` или `retention IS NULL` — шаг
  пропускается (no-op). Иначе вычисляется порог выбытия:
  - range: `cutoff = time_anchor − retention::interval`, где `time_anchor` —
    текущий якорь окна (выровненный по интервалу, как в premake);
  - int: `cutoff = int_anchor − retention::bigint`, где `int_anchor` — текущий
    целочисленный якорь (`floor(max(control)/step)*step` с фолбэком `int_start`).
  Партиция (не DEFAULT) считается подлежащей выбытию, если её верхняя граница
  `range_end <= cutoff`. Концепция фиксированного окна сохраняется: retention
  удаляет только то, что гарантированно старше окна+порога.
- Действие по выбытию зависит от `retention_mode`:
  - `drop` → `DROP TABLE` партиции;
  - `detach` → `DETACH PARTITION` (таблица остаётся в БД как standalone).
- DEFAULT-партиция никогда не выбывает (у неё нет границ `FROM/TO`) и не
  затрагивается retention.
- Добавляются внутренние хелперы для разбора границ существующих партиций
  (чтобы определить `range_end`) и для перечисления выбывающих партиций.

## Capabilities

### New Capabilities
<!-- Нет новых capabilities — расширяется существующая `partitioning`. -->

### Modified Capabilities
- `partitioning`: добавляются требования к автоматическому обслуживанию
  (`run_maintenance`: обход всех таблиц с `automatic_maintenance`, обслуживание
  одной таблицы по явному имени) и к retention-выбытию старых партиций
  (`drop | detach | none`, порог `retention`, сравнение `range_end` с порогом
  относительно якоря; DEFAULT не затрагивается).

## Impact

- **SQL**: в `sql/partman_lite--1.0.sql` добавляются публичная функция
  `run_maintenance(p_parent text DEFAULT NULL)` и внутренние хелперы разбора
  границ/перечисления выбывающих партиций. Существующие функции и поведение
  `range`/`int` не меняются — `run_maintenance` вызывает уже готовый
  `premake_partitions`.
- **Тесты**: новые файлы `tests/test_maintenance.py` и `tests/test_retention.py`
  — покрытие сценариев обхода `part_config`, флага `automatic_maintenance`,
  режимов retention (`drop`/`detach`/`none` и `retention IS NULL`) для range и
  int, неизменности DEFAULT и границы выбытия по якорю.
- **Зависимости**: опирается на завершённые этапы 3–5 (`part_config`,
  `premake_partitions`, якоря range/int, безопасный ATTACH+CHECK).
- **Совместимость**: изменение аддитивно — новые функции и хелперы; ничего не
  удаляется и не переопределяется. Поведение уже зарегистрированных таблиц без
  вызова `run_maintenance` идентично текущему.

## Out of Scope

- Sweep DEFAULT (перенос строк из DEFAULT в партиции, `partition_data_proc`) —
  этап `add-sweep-default`; `run_maintenance` получит этот шаг позже как
  отдельный (MODIFIED) change, не меняя текущего контракта.
- Публичная утилита `detach_partition(p_parent, p_partition, p_concurrently)`
  с флагом `CONCURRENTLY` — этап `add-utils-show-check-detach`; retention-detach
  в этом change использует обычный (non-concurrent) `DETACH PARTITION`.
- `show_partitions`, `check_default`, `update_config()`, `remove_parent()` —
  будущие этапы.
- Config-колонка для «detach concurrently» в режиме retention — не добавляется
  (см. design.md, Trade-offs); при необходимости — отдельный change.
- Subpartitioning, LIST/HASH — исключены в v1 (PLAN.md).
