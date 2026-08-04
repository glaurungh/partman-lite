## 1. Подготовка тестов и фикстур

- [x] 1.1 Создать `tests/test_int_partitioning.py` с общими фикстурами: установка расширения (`ext`), свежая int-таблица `public.events_int` (`PARTITION BY RANGE (user_id)`, `user_id bigint`) без регистрации; teardown — `DROP TABLE ... CASCADE` и очистка `part_config`. Аналогично фикстуре `events` из `test_create_parent.py`, но для int-стратегии.
- [x] 1.2 Вспомогательные хелперы в тестах: `_child_count(cur, parent)`, `_child_names(cur, parent)`, `_window_count(cur, parent)` (дочерние минус DEFAULT), `_registered(cur, parent)`, `_int_anchor(cur, schema, table, control)` (для проверки вычисленного якоря через `max`/`floor` или прямой вызов внутреннего хелпера).

## 2. Int-якорь — красная фаза (тесты)

- [x] 2.1 Тест: якорь равен `floor(max/step)*step` при наличии данных (max=5500, step=1000 → якорь 5000)
- [x] 2.2 Тест: якорь равен `int_start` при отсутствии данных (пустая таблица, int_start=0 → якорь 0)
- [x] 2.3 Тест: якорь выравнивается по шагу вниз от максимума (max=9999, step=1000 → якорь 9000)

## 3. Int-якорь — зелёная фаза (реализация)

- [x] 3.1 Реализовать хелпер `_get_int_anchor(p_schema name, p_table name, p_control text, p_step bigint, p_int_start bigint) RETURNS bigint`: `SELECT floor(max(<control>)/p_step)*p_step FROM <schema>.<table>`; если `max IS NULL` — вернуть `p_int_start`. Идентификаторы через `format('%I.%I', schema, table)` и `format('%I', control)`.
- [x] 3.2 Запустить `make test` — тесты группы 2 зелёные.

## 4. create_parent для int — красная фаза (тесты)

- [x] 4.1 Тест: int-окно создаётся при регистрации (type=int, interval=1000, premake_future=2, premake_past=1 → DEFAULT + ровно 4 партиции окна с шагом 1000, непересекающиеся границы)
- [x] 4.2 Тест: INSERT в int-окно попадает в нужную партицию (значение в пределах окна), НЕ в DEFAULT
- [x] 4.3 Тест: INSERT вне int-окна попадает в DEFAULT-партицию `events_int_default`
- [x] 4.4 Тест: имя int-партиции детерминировано по нижней границе (партиция на [5000,6000) → имя оканчивается на `_5000`; повторное создание для того же диапазона — то же имя)
- [x] 4.5 Тест: параметры premake влияют на размер int-окна (premake_future=1, premake_past=0 → ровно 2 партиции окна)
- [x] 4.6 Тест: регистрация int-таблицы с некорректным шагом (interval=0 или отрицательный) → ошибка

## 5. create_parent для int — зелёная фаза (реализация)

- [x] 5.1 Перегрузка `_generate_partition_name(p_table text, p_start bigint) RETURNS text` → `p_table || '_' || p_start::text`.
- [x] 5.2 Перегрузка `_create_single_partition(p_schema name, p_table name, p_control text, p_start bigint, p_end bigint, p_fmt text) RETURNS void`: идемпотентность (проверка прикреплённой партиции по имени → RETURN), `CREATE TABLE ... LIKE parent INCLUDING ALL`, `ADD CONSTRAINT ... CHECK (control >= start AND control < end) NOT VALID`, `ATTACH PARTITION ... FOR VALUES FROM (start) TO (end)`, `DROP CONSTRAINT IF EXISTS tmp_chk_...`. Все идентификаторы через `format()` `%I`/`%L`.
- [x] 5.3 В `create_parent()` заменить `RAISE EXCEPTION` для `p_type <> 'range'` на ветку `IF p_type = 'int'`: `v_step := v_norm_interval::bigint`, `v_anchor := _get_int_anchor(...)`, цикл `FOR v_offset IN -p_premake_past .. p_premake_future` с `start = anchor + offset*step`, `end = start + step`, вызовом bigint-перегрузки `_create_single_partition`. Ветка `range` — без изменений.
- [x] 5.4 Запустить `make test` — тесты групп 2–4 зелёные.

## 6. create_partition для int — красная фаза (тесты)

- [x] 6.1 Тест: int-партиция создаётся по явным границам (start=5000, end=6000) и attach'ится к родителю (ровно одна новая дочерняя таблица, границы `[5000, 6000)`)
- [x] 6.2 Тест: INSERT со значением 5421 маршрутизируется в новую int-партицию, не в DEFAULT
- [x] 6.3 Тест: идемпотентность — повторный вызов с теми же int-границами — no-op, без ошибок
- [x] 6.4 Тест: создание int-партиции работает при наличии строк в DEFAULT на ДРУГОМ диапазоне (строка со значением 12 вне `[5000,6000)` остаётся в DEFAULT)
- [x] 6.5 Тест: конфликт строки DEFAULT со значением в `[5000,6000)` → ошибка, строка остаётся в DEFAULT, партиция не создаётся
- [x] 6.6 Тест: незарегистрированный int-родитель → ошибка
- [x] 6.7 Тест: имя int-родителя без схемы → ошибка

## 7. create_partition для int — зелёная фаза (реализация)

- [x] 7.1 Добавить перегрузку `create_partition(p_parent text, p_range_start bigint, p_range_end bigint) RETURNS void`: разбор имени через `_parse_parent_table`, проверка регистрации в `part_config` (ошибка `42P01`), проверка `partition_type = 'int'` (иначе ошибка `0A000`), валидация `start < end`, вызов bigint-перегрузки `_create_single_partition(v_schema, v_table, v_control, p_range_start, p_range_end, NULL)`. Существующая range-сигнатура (timestamptz) — без изменений.
- [x] 7.2 Запустить `make test` — тесты групп 2–6 зелёные.

## 8. premake_partitions для int — красная фаза (тесты)

- [x] 8.1 Тест: дозаполнение создаёт недостающие int-партиции окна (premake_future=2, premake_past=1 → ровно 4 партиции окна вокруг якоря, шаг 1000)
- [x] 8.2 Тест: идемпотентность — повторный int-premake не меняет число партиций, без ошибок
- [x] 8.3 Тест: частичное int-окно дозаполняется до полного (создана только текущая → добавляются 3 недостающие)
- [x] 8.4 Тест: INSERT в свежедостроенное int-окно попадает в партицию окна, не в DEFAULT
- [x] 8.5 Тест: int-якорь следует за растущим максимумом при premake (данные выросли до max=12500 → якорь 12000; окно вокруг 12000 покрывает 12500)
- [x] 8.6 Тест: конфликт строки DEFAULT с диапазоном int-партиции окна прерывает premake ошибкой
- [x] 8.7 Тест: незарегистрированный int-родитель → ошибка
- [x] 8.8 Тест: имя int-родителя без схемы → ошибка

## 9. premake_partitions для int — зелёная фаза (реализация)

- [x] 9.1 В `premake_partitions()` заменить `RAISE EXCEPTION` для `v_type <> 'range'` на ветку `IF v_type = 'int'`: `v_step := partition_interval::bigint`, `v_anchor := _get_int_anchor(...)`, цикл смещений `-premake_past .. premake_future` с вызовом bigint-перегрузки `_create_single_partition`. Ветка `range` — без изменений.
- [x] 9.2 Запустить `make test` — все тесты (включая `test_create_parent`, `test_config_schema`, `test_premake`, `test_smoke`) зелёные.

## 10. Финализация

- [x] 10.1 Полный прогон `make test` — весь набор зелёный (range и int).
- [x] 10.2 Проверка `openspec validate` — без ошибок.
- [x] 10.3 Ревью SQL-кода: все идентификаторы экранированы через `format()`/`quote_ident`/`quote_literal`, нет SQL-инъекций; int-перегрузки и ветки идемпотентны; поведение range не изменилось (существующие range-тесты зелёные).
