## Why

После этапов 3–4 partman-lite умеет регистрировать таблицы и строить/дозаполнять
окно партиций только для `range` (по дате/времени): якорь вычисляется через
`date_trunc` от `now()`. Но `part_config.partition_type` уже допускает значение
`int`, а `_check_control_column` и `_validate_interval` уже готовы к
целочисленному типу. Однако `create_parent()`, `create_partition()` и
`premake_partitions()` явно возбуждают ошибку для `int`. Без int-ветки проект не
покрывает вторую из двух заявленных стратегий (см. PLAN.md: «range и int через
RANGE»), и пользователи с целочисленными якорями (id, sequence, счётчик) не могут
пользоваться инструментом.

## What Changes

- Реализуется **int-якорь**: `floor(max(control)/step)*step` по всем партициям
  родителя (через `pg_inherits`); при отсутствии данных якорем становится
  `int_start` из `part_config`. Это позволяет окну «следовать» за растущим
  якорем (как time-якорь следует за `now()`), а не застревать на `int_start`.
- `create_parent()` для `partition_type='int'`: регистрирует конфигурацию,
  создаёт DEFAULT-партицию и немедленное окно партиций вокруг якоря
  (`premake_future` вперёд + `premake_past` назад, шаг = `partition_interval`
  как `bigint`), имена вида `<table>_<range_start>`.
- `create_partition()` обобщается для int: принимает целочисленные границы и
  создаёт партицию по ним через тот же безопасный ATTACH+CHECK-путь.
- `premake_partitions()` для int: вычисляет int-якорь и дозаполняет окно по
  настройкам `part_config`, идемпотентно (повторный вызов — no-op).
- Всё вне int-окна по-прежнему попадает в DEFAULT-партицию-буфер; концепция
  фиксированного окна и DEFAULT-буфера сохраняется.
- Существующее поведение `range` не меняется.

## Capabilities

### New Capabilities
<!-- Нет новых capabilities — расширяется существующая `partitioning`. -->

### Modified Capabilities
- `partitioning`: добавляются требования к партиционированию по целочисленной
  колонке (`int`): int-якорь (`floor(max(control)/step)*step` с фолбэком на
  `int_start`), регистрация и создание int-окна через `create_parent`,
  явное создание int-партиции по границам и автоматический premake int-окна.

## Impact

- **SQL**: обобщаются три публичные функции в `sql/partman_lite--1.0.sql`
  (`create_parent`, `create_partition`, `premake_partitions`) и, при
  необходимости, внутренние хелперы (`_create_single_partition`,
  `_generate_partition_name`, добавляется `_get_int_anchor`). Существующее
  поведение `range` сохраняется; `int`-ветки убирают «заглушку» с `RAISE
  EXCEPTION`.
- **Тесты**: новый файл `tests/test_int_partitioning.py` — покрытие сценариев
  int-партиционирования (`create_parent` для int, INSERT в окно, int-якорь по
  данным и фолбэк на `int_start`, `create_partition`/`premake_partitions` для
  int, идемпотентность, DEFAULT-буфер).
- **Зависимости**: опирается на завершённые этапы 1–4 (конфиг, валидация,
  `create_parent`, `create_partition`, `premake_partitions`, безопасный
  ATTACH+CHECK-паттерн).
- **Совместимость**: изменения аддитивны для `int`; для существующих `range`
  таблиц поведение идентично. Типы границ `create_partition` обобщаются —
  это требует перегрузки или `anyelement` (детали — в design.md).

## Out of Scope

- `run_maintenance()` и retention — этап `add-maintenance-and-retention`; именно
  он будет вызывать `premake_partitions` (теперь и для int) в цикле обхода
  `part_config`.
- Sweep DEFAULT (перенос строк из DEFAULT в int-партиции) — этап
  `add-sweep-default`.
- `update_config()` / `remove_parent()` — будущие этапы.
- Subpartitioning, LIST/HASH-стратегии — явно исключены в v1 (PLAN.md).
- Кастомные кодировщики int-якоря (как epoch в partman 5.x) — не входит.
