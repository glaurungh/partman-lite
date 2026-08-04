## 1. Подготовка тестов и фикстур

- [x] 1.1 Создать `tests/test_sweep_default.py` с общими фикстурами: установка расширения (`ext`), range-таблица `public.events` (`PARTITION BY RANGE (created_at)`, `created_at timestamptz`, колонка `data text`) и int-таблица `public.events_int` (`PARTITION BY RANGE (user_id)`, `user_id bigint`), регистрируемые через `create_parent`. Teardown — `DROP TABLE ... CASCADE` и очистка `part_config`. Переиспользовать хелперы `_child_count`/`_child_names`/`_table_exists`/`_is_partition`/`_bounds_of` из `test_create_parent.py`/`test_maintenance.py`/`test_premake.py` (при дублировании — вынести общие в `conftest.py`).
- [x] 1.2 Вспомогательные хелперы в тестах: `_default_row_count(cur, parent)` (число строк в `<parent>_default`), `_parent_row_count(cur, parent)` (число строк в родителе), `_row_in_default(cur, parent, where_clause)` / `_row_in_partition(cur, parent, part_name, where_clause)` (проверка нахождения конкретной строки в DEFAULT/конкретной партиции).
- [x] 1.3 Хелпер `_row_location(cur, parent, where_clause)` — возвращает имя партиции (`tableoid::regclass::text`), в которой лежит строка, удовлетворяющая `where_clause`; используется для проверки «строка переехала из DEFAULT в новую партицию».

## 2. Удаление колонки sweep_default — красная фаза (тесты)

- [x] 2.1 В `tests/test_config_schema.py` убрать `"sweep_default": "boolean"` из `REQUIRED_COLUMNS` (строка 45) — колонки больше нет. (Сценарий config: Структура part_config — sweep_default НЕ существует.)
- [x] 2.2 В `tests/test_config_schema.py` убрать `assert defaults["sweep_default"] == "false"` (строка 89) из `test_defaults`. (Сценарий config: Дефолтные значения настроек — без sweep_default.)
- [x] 2.3 Добавить позитивный тест: `information_schema.columns` для `part_config` НЕ содержит колонки `sweep_default` (защита от случайного возврата колонки).

## 3. Удаление колонки sweep_default — зелёная фаза (реализация)

- [x] 3.1 В `sql/partman_lite--1.0.sql` убрать строку `sweep_default boolean NOT NULL DEFAULT false,` из `CREATE TABLE part_config`.
- [x] 3.2 Убрать `COMMENT ON COLUMN @extschema@.part_config.sweep_default IS ...` блок.
- [x] 3.3 Запустить `make test` — тесты группы 2 зелёные (конфиг-тесты проходят без `sweep_default`); существующие тесты, не ссылающиеся на колонку, не сломаны.

## 4. Перенос строк при создании партиции — красная фаза (тесты, range)

- [x] 4.1 Тест: в DEFAULT `public.events` (`1 month`) строка `created_at='2025-01-15'`; `create_partition('public.events', '2025-01-01', '2025-02-01')` → строка удалена из DEFAULT, лежит в новой партиции `[2025-01-01, 2025-02-01)`, ошибок нет (раньше падало). (Сценарий: Строки DEFAULT в диапазоне создаваемой партиции переносятся в неё (range).)
- [x] 4.2 Тест: DEFAULT содержит `5210` и `5780` (оба в `[5000,6000)`); `create_partition('public.events_int', 5000, 6000)` → обе строки перенесены, DEFAULT пуст для этого диапазона. (Сценарий: Строки DEFAULT в диапазоне создаваемой int-партиции переносятся в неё.)
- [x] 4.3 Тест: DEFAULT содержит `5210` (в `[5000,6000)`) и `12` (вне); `create_partition('public.events_int', 5000, 6000)` → `5210` перенесён, `12` остался в DEFAULT. (Сценарий: Строки DEFAULT вне диапазона создаваемой партиции остаются в DEFAULT.)
- [x] 4.4 Тест: `premake_partitions('public.events')` при неполном окне и строке DEFAULT, попадающей в диапазон недостающей партиции → партиция создана, строка перенесена, ошибок нет (раньше premake падал). (Сценарий: Перенос срабатывает при дозаполнении окна (premake).)
- [x] 4.5 Тест: `run_maintenance('public.events')` при неполным окне и строке DEFAULT в диапазоне недостающей партиции → окно достроено, строка перенесена, обслуживание не прервалось. (Сценарий: Перенос срабатывает в обслуживании через premake.)
- [x] 4.6 Тест: `create_parent` на таблице с заранее заполненной DEFAULT (строки в диапазонах начального окна) → для каждой партиции окна соответствующие строки перенесены; DEFAULT содержит только строки вне созданных диапазонов. (Сценарий: Перенос срабатывает при начальном создании окна (create_parent).)
- [x] 4.7 Тест: повторный `create_partition('public.events_int', 5000, 6000)` для уже созданной партиции (DEFAULT пуст в этом диапазоне) → no-op создания, строки не дублируются, ошибок нет. (Сценарий: Идемпотентность — повторное создание для того же диапазона не двигает строки повторно.)
- [x] 4.8 Тест: после переноса строк DEFAULT продолжает существовать как DEFAULT-партиция родителя (`pg_inherits`); INSERT значения вне любых созданных партиций попадает в DEFAULT. (Сценарий: DEFAULT-партиция сохраняется как объект после переноса попадающих строк.)

## 5. Перенос строк при создании партиции — зелёная фаза (реализация)

- [x] 5.1 В `_create_single_partition(name, name, text, timestamptz, timestamptz, text)` (range-перегрузка): между `CREATE standalone LIKE parent` и `ADD CHECK NOT VALID` вставить шаг переноса строк — `EXECUTE format('WITH moved AS (DELETE FROM %I.%I_default WHERE %I >= %L AND %I < %L RETURNING *) INSERT INTO %I.%I SELECT * FROM moved', schema, parent, control, lo, control, hi, schema, standalone)`. Перенос выполняется ПОСЛЕ раннего `RETURN` идемпотентности (чтобы no-op создания не делал лишнего DELETE). Все идентификаторы через `format('%I')`, границы через `%L`.
- [x] 5.2 В `_create_single_partition(name, name, text, bigint, bigint, text)` (int-перегрузка): тот же шаг, но границы `lo`/`hi` через `%s` (bigint) в `WHERE control >= %s AND control < %s`.
- [x] 5.3 Запустить `make test` — тесты группы 4 зелёные (перенос работает во всех путях создания: create_parent, create_partition, premake, maintenance).

## 6. Эксклюзивная блокировка — красная фаза (тесты)

- [x] 6.1 Тест (блокировка при создании): открыть два соединения `c1`, `c2`; `c1` начинает транзакцию и `LOCK TABLE public.events IN ACCESS EXCLUSIVE MODE` (имитирует вход в `create_partition`); `c2` пытается `INSERT INTO public.events ...` с коротким `lock_timeout` (напр. `'200ms'`) → `c2` получает ошибку `lock_not_available` (55P03), подтверждая, что писатель блокируется. Затем `c1` откатывает, `c2` повторяет INSERT успешно. (Сценарий: Параллельная запись блокируется на время создания партиции.)
- [x] 6.2 Тест (блокировка при обслуживании): аналогично, но `c1` вызывает `run_maintenance('public.events')` внутри транзакции (или имитирует `LOCK`), `c2` с `lock_timeout` получает блокировку-ошибку → подтверждает, что обслуживание берёт `ACCESS EXCLUSIVE`. (Сценарий: Параллельная запись блокируется на время обслуживания.)

## 7. Эксклюзивная блокировка — зелёная фаза (реализация)

- [x] 7.1 В каждую публичную точку входа добавить `EXECUTE format('LOCK TABLE %I.%I IN ACCESS EXCLUSIVE MODE', v_schema, v_table)` в начале (после разбора имени через `_parse_parent_table`): `create_parent`, `create_partition` (range-перегрузка), `create_partition` (int-перегрузка), `premake_partitions`. Идентификаторы через `format('%I')`.
- [x] 7.2 В `_run_maintenance_one(p_parent text)` добавить `LOCK TABLE ... ACCESS EXCLUSIVE` для обслуживаемой таблици перед `premake_partitions`/`_apply_retention`. При обходе всех таблиц (`run_maintenance(NULL)`) блокировка берётся поочерёдно на каждую таблицу (внутри `_run_maintenance_one`, вызываемого в цикле).
- [x] 7.3 Запустить `make test` — тесты групп 4 и 6 зелёные.

## 8. Исправление ранее заархивированных «конфликт-падающих» тестов

- [x] 8.1 В `tests/test_premake.py` найти `test_premake_conflict_default_row_raises` (сценарий 4.5 этапа 4: premake падает на конфликтной строке). Изменить ожидание: вместо `with pytest.raises(Exception)` — проверить, что premake проходит успешно и конфликтная строка перенесена из DEFAULT в созданную партицию. (Это осознанная правка ранее заархивированного поведения — теперь перенос вместо ошибки.)
- [x] 8.2 В `tests/test_premake.py` найти `test_create_partition_conflict_default_row_raises` (сценарий 2.5 этапа 4: create_partition падает). Изменить ожидание: вместо `raises` — успешный перенос конфликтующей строки в новую партицию.
- [x] 8.3 Проверить `tests/test_int_partitioning.py` на наличие аналогичных «конфликт-падающих» тестов для int-перегрузок (`create_partition(bigint)`, premake int); если есть — изменить на ожидание успешного переноса.
- [x] 8.4 Запустить `make test` — все изменённые тесты зелёные; ни один тест не ожидает старого поведения «конфликт → ошибка».

## 9. Финализация

- [x] 9.1 Полный прогон `make test` — весь набор зелёный: перенос строк работает в create_parent/create_partition/premake/run_maintenance (range и int); DEFAULT сохраняется как буфер; идемпотентность; блокировка ACCESS EXCLUSIVE; `sweep_default` колонки нет; ранее «падающие» конфликт-тесты теперь ожидают перенос.
- [x] 9.2 Проверка `openspec validate` — без ошибок; каждый `#### Scenario` из `specs/config/spec.md` и `specs/partitioning/spec.md` (ADDED и MODIFIED) покрыт отдельным тест-кейсом.
- [x] 9.3 Ревью SQL-кода: перенос `DELETE ... RETURNING → INSERT` атомарен и идёт до ATTACH; `LOCK TABLE ... ACCESS EXCLUSIVE` во всех публичных точках входа; колонки `sweep_default` нет ни в `CREATE TABLE`, ни в `COMMENT`; все идентификаторы экранированы через `format()`/`quote_ident`/`quote_literal`, нет SQL-инъекций; DEFAULT никогда не удаляется и не открепляется; поведение retention/якорей вне путей создания партиций не изменилось (существующие тесты retention/maintenance/int зелёные).
