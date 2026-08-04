## 1. Подготовка тестов и фикстур

- [x] 1.1 Создать `tests/test_retention.py` с общими фикстурами: установка расширения (`ext`), range-таблица `public.events` (`PARTITION BY RANGE (created_at)`, `created_at timestamptz`) и int-таблица `public.events_int` (`PARTITION BY RANGE (user_id)`, `user_id bigint`), регистрируемые через `create_parent`; teardown — `DROP TABLE ... CASCADE` и очистка `part_config`. Переиспользовать хелперы `_child_count`/`_child_names`/`_window_count`/`_registered` из `test_create_parent.py`/`test_int_partitioning.py` (вынести общие в `conftest.py`, если дублируются).
- [x] 1.2 Создать `tests/test_maintenance.py` с фикстурой двух range-таблиц (`public.events_a`, `public.events_b`) для тестов обхода `part_config`; хелпер `_is_partition(cur, parent, child)` (через `pg_inherits`).
- [x] 1.3 Вспомогательные хелперы в тестах: `_partition_count(cur, parent)` (все партиции), `_default_exists(cur, parent)`, `_table_exists(cur, schema, table)` (через `pg_class`), `_bounds_of(cur, schema, table)` (чтение `pg_get_expr(relpartbound, oid)` для верификации границ/выбытия).

## 2. Разбор границ партиций — красная фаза (тесты)

- [x] 2.1 Тест: `_partition_bounds(parent_oid)` для range возвращает `(part_name, range_end_text)` для каждой непустой партиции окна, исключая DEFAULT (для DEFAULT `range_end` = NULL); `range_end_text` — значение после ` TO (` без скобки (например, `'2026-02-01 00:00:00+00'`).
- [x] 2.2 Тест: `_partition_bounds` для int возвращает `range_end_text` как число (например, `'4000'` для партиции `[3000,4000)`).
- [x] 2.3 Тест: `_partition_bounds` корректно обрабатывает DEFAULT-партицию (`range_end` = NULL), MINVALUE/MAXVALUE (если присутствуют — исключаются из выборки как не имеющие числовой/датной верхней границы).

## 3. Разбор границ партиций — зелёная фаза (реализация)

- [x] 3.1 Реализовать `_partition_bounds(p_parent_oid regclass) RETURNS TABLE(part_name text, range_end text)`: обойти `pg_inherits` + `pg_class` родителя, для каждого наследника вычислить `pg_get_expr(c.relpartbound, c.oid)`, извлечь текст между ` TO (` и завершающей `)`; если `DEFAULT` или `MINVALUE`/`MAXVALUE` вместо числового/датного значения — `range_end = NULL`. Идентификаторы/имя функции — без пользовательского ввода (oid из `pg_inherits`), SQL-инъекций нет.
- [x] 3.2 Запустить `make test` — тесты группы 2 зелёные.

## 4. Список выбывающих партиций — красная фаза (тесты)

- [x] 4.1 Тест (range): `_list_partitions_le('public.events', cutoff)` возвращает только партиции с `range_end <= cutoff` (включая те, чья верхняя граница строго меньше cutoff); партиции с `range_end > cutoff` исключены; DEFAULT не возвращается.
- [x] 4.2 Тест (int): `_list_partitions_le('public.events_int', cutoff_bigint)` возвращает int-партиции с числовой `range_end <= cutoff`; DEFAULT исключён.
- [x] 4.3 Тест: `_list_partitions_le` возвращает пустое множество, когда ни одна партиция не старше cutoff (все в пределах окна+порога).

## 5. Список выбывающих партиций — зелёная фаза (реализация)

- [x] 5.1 Перегрузка `_list_partitions_le(p_parent text, p_cutoff timestamptz) RETURNS TABLE(part_name text)`: вызывает `_partition_bounds`, фильтрует `range_end IS NOT NULL AND range_end::timestamptz <= p_cutoff`. Разбор имени через `_parse_parent_table` для oid родителя.
- [x] 5.2 Перегрузка `_list_partitions_le(p_parent text, p_cutoff bigint) RETURNS TABLE(part_name text)`: то же, но `range_end::bigint <= p_cutoff`.
- [x] 5.3 Запустить `make test` — тесты групп 2–4 зелёные.

## 6. Удаление/открепление партиции — красная фаза (тесты)

- [x] 6.1 Тест (drop): `_dispose_partition('public.events', part_name, 'drop')` удаляет таблицу (`_table_exists` = false) и она перестаёт быть партицией родителя (`_is_partition` = false).
- [x] 6.2 Тест (detach): `_dispose_partition('public.events', part_name, 'detach')` открепляет партицию — `_is_partition` = false, но `_table_exists` = true (данные сохранены).
- [x] 6.3 Тест: на откреплённой таблице данные сохранены (count строк до = count после).

## 7. Удаление/открепление партиции — зелёная фаза (реализация)

- [x] 7.1 Реализовать `_dispose_partition(p_parent text, p_part_name text, p_mode text) RETURNS void`: `_parse_parent_table` → schema/parent; `drop` → `EXECUTE format('DROP TABLE %I.%I', schema, p_part_name)`; `detach` → `EXECUTE format('ALTER TABLE %I.%I DETACH PARTITION %I.%I', schema, parent, schema, p_part_name)`; `ELSE RAISE EXCEPTION` (защита от неизвестного режима). Все идентификаторы через `format('%I')`.
- [x] 7.2 Запустить `make test` — тесты групп 2–6 зелёные.

## 8. Шаг retention — красная фаза (тесты)

- [x] 8.1 Тест: `_apply_retention` с `retention_mode='none'` — ни одна партиция не выбывает (число партиций до = после).
- [x] 8.2 Тест: `_apply_retention` с `retention_mode='drop'`, но `retention IS NULL` — ни одна партиция не выбывает.
- [x] 8.3 Тест (range, drop): якорь `2026-08` (month), `retention='3 months'` (cutoff `2026-05`); партиция `[2026-01-01, 2026-02-01)` удаляется; партиция `[2026-05-01, 2026-06-01)` (range_end `2026-06-01` > cutoff) сохраняется.
- [x] 8.4 Тест (range, detach): те же условия, `retention_mode='detach'`; устаревшая партиция открепляется, но таблица существует с сохранёнными данными.
- [x] 8.5 Тест (int, drop): якорь `12000`, step 1000, `retention='5000'` (cutoff `7000`); int-партиция `[3000, 4000)` удаляется; `[7000, 8000)` сохраняется.
- [x] 8.6 Тест (int, detach): те же условия, `detach` — `[3000, 4000)` откреплена, таблица сохранена.
- [x] 8.7 Тест: DEFAULT-партиция не выбывает ни в режиме `drop`, ни в `detach` (`_default_exists` = true, остаётся DEFAULT-партицией).
- [x] 8.8 Тест: порог выбытия считается от текущего якоря (range) — `retention='1 month'`, якорь `2026-08` → cutoff `2026-07`; выбывает партиция с range_end <= `2026-07`.

## 9. Шаг retention — зелёная фаза (реализация)

- [x] 9.1 Реализовать `_apply_retention(p_parent text) RETURNS void`: чтение строки `part_config` (`retention_mode`, `retention`, `partition_type`, `partition_interval`, `control`, `int_start`); ранний `RETURN` если `retention_mode='none'` OR `retention IS NULL`; вычисление якоря (`range` → `_get_time_anchor` + `cutoff = anchor − retention::interval`; `int` → `_get_int_anchor` + `cutoff = anchor − retention::bigint`); вызов нужной перегрузки `_list_partitions_le`; цикл `FOREACH part IN ... LOOP _dispose_partition(p_parent, part, retention_mode)`.
- [x] 9.2 Запустить `make test` — тесты групп 2–8 зелёные.

## 10. Обслуживание одной таблицы — красная фаза (тесты)

- [x] 10.1 Тест: `run_maintenance('public.events')` достраивает окно (зарегистрированная таблица с неполным окном → полный набор `premake_future + premake_past + 1`).
- [x] 10.2 Тест: `run_maintenance('public.unregistered')` — незарегистрированная таблица → ошибка (`42P01`-подобное сообщение о незарегистрированности).
- [x] 10.3 Тест: `run_maintenance('events')` — имя без схемы → ошибка с требованием `schema.table`.
- [x] 10.4 Тест: `run_maintenance('public.events')` при `retention_mode='drop'` + устаревшей партиции → окно достроено И устаревшая партиция удалена (порядок premake → retention наблюдаем по итоговому состоянию).

## 11. Обслуживание одной таблицы — зелёная фаза (реализация)

- [x] 11.1 Реализовать `_run_maintenance_one(p_parent text) RETURNS void`: чтение конфига (`IF NOT FOUND → RAISE EXCEPTION 'Таблица % не зарегистрирована' USING ERRCODE='42P01'`); `PERFORM premake_partitions(p_parent)`; `PERFORM _apply_retention(p_parent)`.
- [x] 11.2 Реализовать `run_maintenance(p_parent text DEFAULT NULL) RETURNS void`: при `p_parent IS NOT NULL` → `_parse_parent_table` (проверка schema-qualified) + `_run_maintenance_one(p_parent)`. Проверка регистрации переносится в `_run_maintenance_one` (single source).
- [x] 11.3 Запустить `make test` — тесты групп 2–10 зелёные.

## 12. Обход всех таблиц — красная фаза (тесты)

- [x] 12.1 Тест: `run_maintenance(NULL)` (или без аргумента) с двумя таблицами `events_a`, `events_b` (`automatic_maintenance=true`) → окно достроено у обеих.
- [x] 12.2 Тест: таблица с `automatic_maintenance=false` пропускается (число её партиций не меняется), ошибок нет.
- [x] 12.3 Тест: `run_maintenance(NULL)` при отсутствии зарегистрированных таблиц с `automatic_maintenance=true` → no-op, без ошибок.
- [x] 12.4 Тест: ошибка обслуживания одной таблицы прерывает обход — конфигурация, где `premake_partitions` одной таблицы провалится (например, DEFAULT-конфликт), → `run_maintenance(NULL)` возбуждает ошибку и не маскирует её.

## 13. Обход всех таблиц — зелёная фаза (реализация)

- [x] 13.1 В `run_maintenance` добавить ветку `IF p_parent IS NULL THEN FOR v_parent IN SELECT parent_table FROM part_config WHERE automatic_maintenance ORDER BY parent_table LOOP PERFORM _run_maintenance_one(v_parent); END LOOP; RETURN; END IF;` (ранний возврат из режима «все»).
- [x] 13.2 Запустить `make test` — все тесты, включая `test_create_parent`, `test_config_schema`, `test_premake`, `test_int_partitioning`, `test_smoke`, зелёные.

## 14. Финализация

- [x] 14.1 Полный прогон `make test` — весь набор зелёный (range, int, maintenance, retention; существующие тесты не сломаны).
- [x] 14.2 Проверка `openspec validate` — без ошибок; каждый `#### Scenario` из `specs/partitioning/spec.md` покрыт отдельным тест-кейсом.
- [x] 14.3 Ревью SQL-кода: все идентификаторы экранированы через `format()`/`quote_ident`/`quote_literal`, нет SQL-инъекций; `DROP`/`DETACH` работают только со списком реально существующих партиций (идемпотентность повторного `run_maintenance`); DEFAULT никогда не попадает в `_list_partitions_le`; поведение `range`/`int` вне `run_maintenance` не изменилось (существующие тесты зелёные).
