## 1. Подготовка тестов и фикстур

- [x] 1.1 Создать `tests/test_utils.py` с общими фикстурами (переиспользовать стиль `test_retention.py`): `ext` (установка расширения), `events` (зарегистрированная range-таблица `public.events`, `PARTITION BY RANGE (created_at)`, `create_parent(...,'range','1 month',0,0)`), `events_int` (зарегистрированная int-таблица `public.events_int`, шаг 1000, premake 0/0), `events_with_window` (range-таблица с ненулевым окном, напр. premake 2/1). Teardown — `DROP TABLE ... CASCADE` + очистка `part_config` (вынести общий `_drop_events`).
- [x] 1.2 Вспомогательные хелперы в `test_utils.py`: `_child_names(cur, parent)`, `_is_partition(cur, parent, child)` (через `pg_inherits`), `_table_exists(cur, schema, table)` (через `pg_class`), `_default_exists(cur, parent)` (переиспользовать из `test_retention.py`/вынести в `conftest.py`, если дублируется).

## 2. show_partitions — красная фаза (тесты)

- [x] 2.1 Тест (range): `show_partitions('public.events_with_window')` возвращает по одной строке на каждую партицию окна плюс DEFAULT; каждая строка окна имеет непустые `range_start`/`range_end`, покрывающие `[start, end)` этой партиции; DEFAULT имеет `range_start`/`range_end` = NULL и признак `is_default = true`.
- [x] 2.2 Тест (int): `show_partitions('public.events_int')` (после создания партиции через `create_partition('public.events_int', 5000, 6000)`) возвращает эту int-партицию с числовыми (в text) `range_start='5000'`, `range_end='6000'`, плюс DEFAULT с NULL-границами.
- [x] 2.3 Тест: `show_partitions('public.unregistered')` для незарегистрированной таблицы → возбуждает ошибку с сообщением о незарегистрированности (проверить через `pytest.raises`).
- [x] 2.4 Тест: `show_partitions('events')` — имя без схемы → возбуждает ошибку с требованием `schema.table`.

## 3. show_partitions — зелёная фаза (реализация)

- [x] 3.1 Реализовать внутренний хелпер `_partition_bounds_full(p_parent_oid regclass) RETURNS TABLE(part_name text, range_start text, range_end text, is_default boolean)`: обход `pg_inherits`+`pg_class` родителя, для каждого наследника `pg_get_expr(c.relpartbound, c.oid)`; разбор нижней границы (после `FROM (`, до `)`, `MINVALUE` → NULL), верхней (`TO (` … `)`, `MAXVALUE`/нет `TO` → NULL); `is_default` — точное равенство выражения `'DEFAULT'`.
- [x] 3.2 Реализовать `show_partitions(p_parent text) RETURNS TABLE(part_name text, range_start text, range_end text, is_default boolean)`: проверка регистрации (`part_config`, иначе `RAISE EXCEPTION ... USING ERRCODE='42P01'`), `_parse_parent_table` (проверка schema-qualified), `RETURN QUERY SELECT * FROM _partition_bounds_full(p_parent::regclass)`.
- [x] 3.3 Запустить `make test` — тесты группы 2 зелёные.

## 4. check_default — красная фаза (тесты)

- [x] 4.1 Тест (range): `check_default('public.events_with_window')` при пустом DEFAULT возвращает `0`.
- [x] 4.2 Тест (range): вставить 3 строки со значениями `created_at` ЗА пределами окна (попадающими в DEFAULT) → `check_default('public.events_with_window')` возвращает `3`.
- [x] 4.3 Тест (int): вставить строку со значением `user_id`, попадающим в созданную int-партицию (она уходит в партицию), и строку вне окна (остаётся в DEFAULT) → `check_default('public.events_int')` возвращает только счётчик строк вне окна (не всех вставленных).
- [x] 4.4 Тест: `check_default` не модифицирует DEFAULT — после вызова счётчик и сами строки те же; DEFAULT остаётся DEFAULT-партицией родителя (`_default_exists = true`).
- [x] 4.5 Тест: `check_default('public.unregistered')` для незарегистрированной таблицы → возбуждает ошибку о незарегистрированности.
- [x] 4.6 Тест: `check_default('events')` — имя без схемы → возбуждает ошибку с требованием `schema.table`.

## 5. check_default — зелёная фаза (реализация)

- [x] 5.1 Реализовать `check_default(p_parent text) RETURNS bigint`: проверка регистрации (`part_config` → `42P01`), `_parse_parent_table` → `(schema, table)`, `EXECUTE format('SELECT count(*) FROM %I.%I', schema, table || '_default')` → вернуть как `bigint`.
- [x] 5.2 Запустить `make test` — тесты групп 2–4 зелёные.

## 6. detach_partition — красная фаза (тесты)

- [x] 6.1 Тест (range): создать партицию окна с данными, вызвать `detach_partition('public.events_with_window', '<part_name>')` → партиция перестаёт быть партицией родителя (`_is_partition = false`), таблица существует (`_table_exists = true`), данные сохранены (count до = count после).
- [x] 6.2 Тест (int): `detach_partition('public.events_int', '<int_part_name>')` → int-партиция откреплена, таблица существует с данными.
- [x] 6.3 Тест: `detach_partition('public.events', 'public.events_default')` (открепление DEFAULT) → возбуждает ошибку с указанием, что DEFAULT не может быть откреплён; DEFAULT остаётся DEFAULT-партицией (`_default_exists = true`).
- [x] 6.4 Тест: `detach_partition('public.events', 'public.nonexistent_part')` (несуществующая партиция) → возбуждает ошибку с указанием, что указанная партиция не является партицией родителя.
- [x] 6.5 Тест: `detach_partition('public.unregistered', '<part>')` → возбуждает ошибку о незарегистрированности.
- [x] 6.6 Тест: `detach_partition('events', '<part>')` — имя без схемы → возбуждает ошибку с требованием `schema.table`.


## 7. detach_partition — зелёная фаза (реализация)

- [x] 7.1 Реализовать `detach_partition(p_parent text, p_partition text) RETURNS void`: `_parse_parent_table` **до** проверки регистрации (так имя без схемы даёт `22023`, а не «не зарегистрирована»); проверка регистрации (`part_config` → `42P01`); защита DEFAULT (последний компонент `p_partition` = `<table>_default` → `RAISE EXCEPTION ... USING ERRCODE='55000'`); проверка через `pg_inherits`, что `p_partition` — партиция `p_parent` (иначе `RAISE EXCEPTION ... USING ERRCODE='42P01'`); делегировать в `_dispose_partition(p_parent, <последний компонент p_partition>, 'detach')`. Конкурентный путь (`CONCURRENTLY`) не реализуется — невозможен (см. design.md Decision 4).
- [x] 7.2 Запустить `make test` — тесты групп 2–6 зелёные.

## 8. Финализация

- [x] 8.1 Полный прогон `make test` — весь набор зелёный (`test_utils`, `test_create_parent`, `test_config_schema`, `test_premake`, `test_int_partitioning`, `test_maintenance`, `test_retention`, `test_sweep_default`, `test_smoke`); существующие тесты не сломаны аддитивным добавлением функций.
- [x] 8.2 Проверка `openspec validate` — без ошибок; каждый `#### Scenario` из `specs/partitioning/spec.md` (change) покрыт отдельным тест-кейсом в `test_utils.py`.
- [x] 8.3 Ревью SQL-кода: все идентификаторы экранированы через `format()`/`quote_ident`/`quote_literal`, нет SQL-инъекций; DEFAULT защищён от открепления; `_partition_bounds_full` корректно разбирает range/int/DEFAULT/MINVALUE/MAXVALUE; конкурентный detach осознанно отсутствует (design.md Decision 4); поведение существующих функций не изменилось.

