## Why

Этапы 3–7 реализовали ядро partman-lite: регистрацию, создание партиций, premake,
maintenance и retention (включая внутренний `DETACH PARTITION` без `CONCURRENTLY`
в `_dispose_partition`). Но у пользователя до сих пор нет ни **наблюдаемости** за
состоянием управляемой таблицы (какие партиции есть, какие у них границы, сколько
«стрэй»-строк осело в DEFAULT-буфере), ни **публичного способа вручную открепить
партицию** без запуска полного `run_maintenance`. Без `show_partitions`/`check_default`
диагностика состояния окна и DEFAULT-буфера (основа концепции partman-lite) возможна
только сырыми запросами к `pg_inherits`/`pg_get_expr`; без публичной `detach_partition`
единственный путь открепить партицию конкурентно (`DETACH ... CONCURRENTLY`, PG 14+) —
это ручной DDL в обход extension. Это закрывает последний запланированный этап
(PLAN.md, этап 8) и делает API самоописанным и законченным.

## What Changes

- Добавляется публичная функция **`show_partitions(p_parent text)`** — возвращает
  список партиций зарегистрированной таблицы с их границами: имя партиции,
  нижняя граница (`range_start`), верхняя граница (`range_end`), признак DEFAULT.
  Диагностика: показывает текущее окно и буфер одним вызовом.
- Добавляется публичная функция **`check_default(p_parent text)`** — возвращает
  `bigint`: количество «стрэй»-строк в DEFAULT-партиции (значения, не попавшие ни
  в одну партицию окна). Диагностика health'а буфера (как у pg_partman).
- Добавляется публичная функция **`detach_partition(p_parent text, p_partition text)`** —
  обёртка над `ALTER TABLE ... DETACH PARTITION` (обычный, non-concurrent detach:
  короткая блокировка `ACCESS EXCLUSIVE`, как в retention). Конкурентный режим
  (`DETACH PARTITION CONCURRENTLY`) сознательно не поддерживается: он запрещён
  Postgres из тела функции/процедуры и невозможен при наличии DEFAULT-партиции,
  которую partman-lite всегда создаёт (это выяснилось при реализации — см.
  design.md, Decision 4). DEFAULT-партиция SHALL быть защищена от открепления
  через эту функцию.
- Всё вне окна по-прежнему живёт в DEFAULT-партиции-буфере; новые функции только
  инспектируют состояние и предоставляют ручнойDetach — концепция окна не меняется.

## Capabilities

### New Capabilities
<!-- Нет новых capabilities — расширяется существующая `partitioning`. -->

### Modified Capabilities
- `partitioning`: добавляются требования к публичной инспекции партиций и
  DEFAULT-буфера (`show_partitions`, `check_default`) и к публичному ручному
  откреплению партиции с опцией `CONCURRENTLY` (`detach_partition`).

## Impact

- **SQL**: новые публичные функции в конце `sql/partman_lite--1.0.sql`. Они опираются
  на уже реализованные внутренние хелперы: `_parse_parent_table`, `_partition_bounds`
  (разбор `pg_get_expr` границ), `_dispose_partition` (для обычного detach), и таблицу
  `part_config` (проверка регистрации). `detach_partition` с `p_concurrently=true`
  выполняет `ALTER TABLE ... DETACH PARTITION ... CONCURRENTLY` — новая SQL-форма,
  отсутствующая в текущем `_dispose_partition` (там только обычный DETACH).
- **Тесты**: новый файл `tests/test_utils.py` — покрытие `show_partitions`
  (границы range/int, DEFAULT в списке), `check_default` (0 строк при пустом буфере,
  >0 при строках вне окна), `detach_partition` (обычный и `CONCURRENTLY`, сохранение
  данных, отказ открепления DEFAULT, незарегистрированный родитель, имя без схемы).
- **Зависимости**: опирается на завершённые этапы 2–6 (`part_config`,
  `_partition_bounds`, `_parse_parent_table`, `_dispose_partition`, знание о
  DEFAULT-партиции `<parent>_default`).
- **Совместимость**: аддитивно — новые функции только добавляются; изменения
  существующего поведения нет. `CONCURRENTLY` требует PG 14+ (заявленный минимум).

## Out of Scope

- `update_config()`, `remove_parent()` — будущие changes (изменение/удаление
  регистрации, не входят в этап 8).
- `partition_data_proc` (ручной поэтапный drain DEFAULT отдельной процедурой) — был
  явно выведен из скоупа на этапе 7 (перенос встроен в создание партиций).
- Журналирование/continue-on-error в `run_maintenance` — сохраняется решение
  этапа 6 (прерывание на первой ошибке).
- Батчинг/лимиты в `check_default` — функция возвращает лишь счётчик, не данные;
  `SELECT * FROM <parent>_default` для инспекции самих строк остаётся на пользователе.
- Включение `CONCURRENTLY` в путь retention (`_dispose_partition`) — отдельный
  будущий change; здесь `CONCURRENTLY` доступен только через публичную
  `detach_partition`, не через `run_maintenance`.
- Versioning-миграция (отдельный `.sql` апгрейда вместо пересоздания) — будущий change.
