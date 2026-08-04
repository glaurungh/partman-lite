## 1. Валидация родительской таблицы (красная фаза — тесты)

- [x] 1.1 Создать `tests/test_create_parent.py` — фикстура для создания PARTITION BY RANGE таблицы `public.events`
- [x] 1.2 Тест: успешная валидация существующей PARTITION BY RANGE таблицы
- [x] 1.3 Тест: ошибка при несуществующей таблице
- [x] 1.4 Тест: ошибка при непартиционированной таблице
- [x] 1.5 Тест: ошибка при PARTITION BY LIST (не RANGE)
- [x] 1.6 Тест: ошибка при имени без схемы

## 2. Валидация родительской таблицы (зелёная фаза — реализация)

- [x] 2.1 Реализовать `_check_parent_table(p_parent text)` — проверка существования, PARTITION BY, стратегии RANGE через `pg_class` / `pg_partitioned_table`
- [x] 2.2 Реализовать публичную обёртку `create_parent()` с сигнатурой из PLAN.md, вызывающую `_parse_parent_table` + `_check_parent_table`
- [x] 2.3 Запустить `make test` — все тесты группы 1 зелёные

## 3. Валидация контрольной колонки (красная фаза — тесты)

- [x] 3.1 Тест: контрольная колонка существует и совместима с range (timestamp)
- [x] 3.2 Тест: ошибка при несуществующей контрольной колонке
- [x] 3.3 Тест: ошибка при неподходящем типе колонки для range (integer вместо timestamp)

## 4. Валидация контрольной колонки (зелёная фаза — реализация)

- [x] 4.1 Реализовать `_check_control_column(p_parent_schema name, p_parent_table name, p_control text, p_type text)` — проверка существования и типа через `information_schema.columns`
- [x] 4.2 Интегрировать `_check_control_column` в `create_parent()`
- [x] 4.3 Запустить `make test` — все тесты групп 1–3 зелёные

## 5. Регистрация конфигурации (красная фаза — тесты)

- [x] 5.1 Тест: конфигурация создаётся с корректными параметрами в `part_config`
- [x] 5.2 Тест: повторная регистрация той же таблицы → ошибка

## 6. Регистрация конфигурации (зелёная фаза — реализация)

- [x] 6.1 Реализовать `_register_config(...)` — INSERT в `part_config` с проверкой дублирования через `INSERT ... ON CONFLICT DO NOTHING` + проверка затронутых строк
- [x] 6.2 Интегрировать `_register_config` в `create_parent()`
- [x] 6.3 Запустить `make test` — все тесты групп 1–5 зелёные

## 7. Создание DEFAULT-партиции (красная фаза — тесты)

- [x] 7.1 Тест: DEFAULT-партиция создаётся с именем `<parent>_default`
- [x] 7.2 Тест: если DEFAULT-партиция уже существует — пропускается без ошибки

## 8. Создание DEFAULT-партиции (зелёная фаза — реализация)

- [x] 8.1 Реализовать `_create_default_partition(p_parent_schema name, p_parent_table name)` — проверка через `pg_inherits`, `CREATE TABLE ... PARTITION OF parent DEFAULT` через `EXECUTE format()`
- [x] 8.2 Интегрировать в `create_parent()`
- [x] 8.3 Запустить `make test` — все тесты групп 1–7 зелёные

## 9. Безопасное создание партиции — ATTACH + CHECK паттерн (красная фаза — тесты)

- [x] 9.1 Тест: партиция создаётся как standalone, затем ATTACH к родителю
- [x] 9.2 Тест: партиция создается при наличии строк в DEFAULT (без full scan)

## 10. Безопасное создание партиции (зелёная фаза — реализация)

- [x] 10.1 Реализовать `_create_single_partition(p_parent_schema, p_parent_table, p_control, p_range_start, p_range_end, p_datetime_string)` — CREATE TABLE LIKE, ADD CHECK, ATTACH PARTITION, DROP CHECK
- [x] 10.2 Запустить `make test` — все тесты групп 1–9 зелёные

## 11. Начальное окно партиций (красная фаза — тесты)

- [x] 11.1 Тест: при регистрации создаётся `premake_future + premake_past + 1` партиций
- [x] 11.2 Тест: INSERT в окно → попадает в нужную партицию
- [x] 11.3 Тест: INSERT вне окна → попадает в DEFAULT-партицию
- [x] 11.4 Тест: параметры premake влияют на размер окна
- [x] 11.5 Тест: имена партиций детерминированы (идемпотентность)

## 12. Начальное окно партиций (зелёная фаза — реализация)

- [x] 12.1 Реализовать `_get_time_anchor(p_interval text)` — `date_trunc` по интервалу от `now()`
- [x] 12.2 Реализовать `_generate_partition_name(p_parent_table, p_range_start, p_datetime_string)` — формат имени через `to_char`
- [x] 12.3 Реализовать цикл создания окна: от `якорь - premake_past * interval` до `якорь + premake_future * interval`, вызов `_create_single_partition` для каждого шага
- [x] 12.4 Интегрировать создание окна в `create_parent()`
- [x] 12.5 Запустить `make test` — все тесты групп 1–11 зелёные

## 13. Финализация

- [x] 13.1 Полный прогон `make test` — все тесты зелёные
- [x] 13.2 Проверка `openspec validate` — без ошибок
- [x] 13.3 Ревью SQL-кода: все идентификаторы экранированы через `quote_ident`/`format()`, нет SQL-инъекций
