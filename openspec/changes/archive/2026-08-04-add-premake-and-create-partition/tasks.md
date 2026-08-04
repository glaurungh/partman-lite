## 1. Подготовка тестов и фикстур

- [x] 1.1 Создать `tests/test_premake.py` с общими фикстурами: установка расширения, свежая зарегистрированная таблица `public.events` (через `create_parent`) с DEFAULT-партицией; teardown — `DROP TABLE ... CASCADE` и очистка `part_config`. Аналогично фикстуре `events` из `test_create_parent.py`, но уже после регистрации.
- [x] 1.2 Вспомогательные хелперы в тестах: `_child_count(cur, parent)`, `_child_names(cur, parent)`, `_registered(cur, parent)` (проверка наличия строки в `part_config`).

## 2. create_partition — красная фаза (тесты)

- [x] 2.1 Тест: партиция создаётся по явным границам и attach'ится к родителю (ровно одна новая дочерняя таблица, границы `[2025-01-01, 2025-02-01)` через `pg_class.relgrole`/partition bounds)
- [x] 2.2 Тест: INSERT со значением `2025-01-15` маршрутизируется в новую партицию (а не в DEFAULT)
- [x] 2.3 Тест: идемпотентность — повторный вызов с теми же границами не создаёт дубль и не ошибается
- [x] 2.4 Тест: создание работает при наличии строк в DEFAULT на ДРУГОМ диапазоне (без ошибок full scan) — строка DEFAULT вне нового диапазона остаётся в DEFAULT
- [x] 2.5 Тест: конфликт строки DEFAULT с диапазоном новой партиции → ошибка (строка остаётся в DEFAULT, партиция не создаётся)
- [x] 2.6 Тест: незарегистрированный родитель → ошибка
- [x] 2.7 Тест: имя родителя без схемы → ошибка

## 3. create_partition — зелёная фаза (реализация)

- [x] 3.1 Реализовать `create_partition(p_parent text, p_range_start timestamptz, p_range_end timestamptz) RETURNS void`: разбор имени через `_parse_parent_table`, проверка регистрации в `part_config` (ошибка `42P01` если нет), чтение `control`/`partition_interval`/`datetime_string` из конфига, вычисление `fmt = COALESCE(datetime_string, 'YYYY_MM_DD')`, вызов `_create_single_partition`.
- [x] 3.2 Запустить `make test` — все тесты групп 1–2 зелёные

## 4. premake_partitions — красная фаза (тесты)

- [x] 4.1 Тест: дозаполнение создаёт недостающие партиции окна (`premake_future=2`, `premake_past=1` → ровно 4 партиции окна вокруг якоря; непересекающиеся границы)
- [x] 4.2 Тест: идемпотентность — повторный premake не меняет число партиций, без ошибок
- [x] 4.3 Тест: частичное окно дозаполняется до полного (создана только текущая → добавляются 3 недостающие)
- [x] 4.4 Тест: INSERT в свежедостроенное окно попадает в партицию окна, а не в DEFAULT
- [x] 4.5 Тест: конфликт строки DEFAULT с диапазоном партиции окна прерывает premake с ошибкой
- [x] 4.6 Тест: незарегистрированный родитель → ошибка
- [x] 4.7 Тест: имя родителя без схемы → ошибка

## 5. premake_partitions — зелёная фаза (реализация)

- [x] 5.1 Реализовать `premake_partitions(p_parent text) RETURNS void`: разбор имени, проверка регистрации, чтение настроек окна (`partition_interval`, `premake_future`, `premake_past`, `datetime_string`) из `part_config`, якорь через `_get_time_anchor`, цикл смещений `-premake_past .. premake_future` с вызовом `_create_single_partition`.
- [x] 5.2 Запустить `make test` — все тесты групп 1–4 зелёные

## 6. Финализация

- [x] 6.1 Полный прогон `make test` — все тесты (включая `test_create_parent`, `test_config_schema`, `test_smoke`) зелёные
- [x] 6.2 Проверка `openspec validate` — без ошибок
- [x] 6.3 Ревью SQL-кода: все идентификаторы экранированы через `format()`/`quote_ident`/`quote_literal`, нет SQL-инъекций; обе функции идемпотентны
