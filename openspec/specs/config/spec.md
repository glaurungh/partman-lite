# Конфигурация partman-lite

## Purpose
Хранение и валидация настроек партиционированных таблиц, управляемых
partman-lite. Эта спецификация описывает конфигурационную таблицу `part_config`
и вспомогательные функции разбора имён и валидации интервалов.

## Requirements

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

### Requirement: Разбор имени таблицы
Система SHALL предоставлять функцию разбора полного имени таблицы формата
`schema.table` в пару (схема, таблица). Имя SHALL обязательно содержать схему.

#### Scenario: Корректное schema-qualified имя
- GIVEN extension partman_lite установлен
- WHEN вызывается разбор имени для 'public.events'
- THEN возвращается пара ('public', 'events')

#### Scenario: Имя в произвольной схеме
- GIVEN extension partman_lite установлен
- WHEN вызывается разбор имени для 'app.metrics_hourly'
- THEN возвращается пара ('app', 'metrics_hourly')

#### Scenario: Имя без схемы отвергается
- GIVEN extension partman_lite установлен
- WHEN вызывается разбор имени для 'events' (без схемы)
- THEN возбуждается ошибка с требованием указать схему

#### Scenario: Пустое имя отвергается
- GIVEN extension partman_lite установлен
- WHEN вызывается разбор имени для пустой строки
- THEN возбуждается ошибка

### Requirement: Валидация интервала партиционирования
Система SHALL валидировать текстовое значение интервала партиционирования
в зависимости от типа: для `range` — корректность приведения к `interval`;
для `int` — положительное целое число.

#### Scenario: Корректный интервал для range
- GIVEN extension partman_lite установлен
- WHEN валидируется интервал '1 month' для типа 'range'
- THEN валидация проходит и возвращается '1 month'
- AND то же верно для '1 day', '1 week', '1 year', '1 hour'

#### Scenario: Некорректный интервал для range
- GIVEN extension partman_lite установлен
- WHEN валидируется 'not an interval' для типа 'range'
- THEN возбуждается ошибка

#### Scenario: Корректный интервал для int
- GIVEN extension partman_lite установлен
- WHEN валидируется '1000' для типа 'int'
- THEN валидация проходит и возвращается '1000'

#### Scenario: Интервал 1 для int допустим (одна партиция на значение)
- GIVEN extension partman_lite установлен
- WHEN валидируется '1' для типа 'int'
- THEN валидация проходит и возвращается '1'
- AND это соответствует созданию одной партиции на каждое целочисленное значение (RANGE FROM(n) TO(n+1))

#### Scenario: Неположительный интервал для int отвергается
- GIVEN extension partman_lite установлен
- WHEN валидируется '0' для типа 'int'
- THEN возбуждается ошибка
- AND при '−5' также возбуждается ошибка

#### Scenario: Нечисловой интервал для int отвергается
- GIVEN extension partman_lite установлен
- WHEN валидируется 'abc' для типа 'int'
- THEN возбуждается ошибка
