## MODIFIED Requirements

### Requirement: Реестр партиционированных таблиц
Система SHALL хранить настройки каждой управляемой партиционированной таблицы
в таблице `partman_lite.part_config`. Строка реестра однозначно идентифицируется
полным именем родителя (`schema.table`), которое SHALL быть первичным ключом.
Колонка `sweep_default` больше не существует — перенос строк из DEFAULT при
создании партиции всегда включён и не настраивается (см. capability
`partitioning`).

#### Scenario: Структура part_config
- GIVEN extension partman_lite установлен
- WHEN выполняется `CREATE EXTENSION partman_lite`
- THEN таблица `partman_lite.part_config` существует
- AND содержит колонки: `parent_table` (text), `control` (text), `partition_type` (text), `partition_interval` (text), `premake_future` (integer), `premake_past` (integer), `retention_mode` (text), `retention` (text), `int_start` (bigint), `datetime_string` (text), `template_table` (text), `automatic_maintenance` (boolean), `created_at` (timestamptz)
- AND колонка `parent_table` является первичным ключом
- AND колонка `sweep_default` НЕ существует (перенос строк при создании партиции всегда включён)

#### Scenario: Дефолтные значения настроек
- GIVEN таблица `part_config` существует
- WHEN новая строка создаётся без явного указания опциональных колонок
- THEN `premake_future` по умолчанию равно 4
- AND `premake_past` по умолчанию равно 1
- AND `retention_mode` по умолчанию равно 'none'
- AND `automatic_maintenance` по умолчанию равно true
- AND `created_at` по умолчанию равно текущему моменту

#### Scenario: Допустимые типы партиционирования
- GIVEN таблица `part_config` существует
- WHEN в колонку `partition_type` пытаются записать значение
- THEN принимаются только 'range' и 'int'
- AND любое иное значение отвергается ограничением целостности

#### Scenario: Допустимые режимы retention
- GIVEN таблица `part_config` существует
- WHEN в колонку `retention_mode` пытаются записать значение
- THEN принимаются только 'drop', 'detach' и 'none'
- AND любое иное значение отвергается ограничением целостности

#### Scenario: Незначительные premake не могут быть отрицательными
- GIVEN таблица `part_config` существует
- WHEN в `premake_future` или `premake_past` пытаются записать отрицательное значение
- THEN операция отвергается ограничением целостности
