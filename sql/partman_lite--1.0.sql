-- partman_lite--1.0.sql
-- Lightweight pg_partman alternative: фиксированное «окно» партиций вокруг
-- текущего значения; всё вне окна попадает в DEFAULT-партицию-буфер.
--
-- Все объекты создаются в схеме `partman_lite` (см. partman_lite.control).
-- Целевая СУБД: PostgreSQL 14+ (нужен DETACH PARTITION CONCURRENTLY).

-- \echo Nonetheless, отключаем вывод информационных сообщений в regress.

-- ============================================================================
-- Этап 2: конфигурационная таблица + хелперы валидации
-- ============================================================================

-- ----------------------------------------------------------------------------
-- part_config: одна строка на партиционированную таблицу-родитель
-- ----------------------------------------------------------------------------
CREATE TABLE @extschema@.part_config (
    parent_table          text        NOT NULL,
    control               text        NOT NULL,
    -- 'range' — по дате/времени; 'int' — по целочисленной колонке
    partition_type        text        NOT NULL DEFAULT 'range'
        CHECK (partition_type IN ('range', 'int')),
    -- '1 day' / '1 month' для range; '1000' для int
    partition_interval    text        NOT NULL,
    premake_future        integer     NOT NULL DEFAULT 4 CHECK (premake_future >= 0),
    premake_past          integer     NOT NULL DEFAULT 1 CHECK (premake_past >= 0),
    -- 'drop' | 'detach' | 'none'
    retention_mode        text        NOT NULL DEFAULT 'none'
        CHECK (retention_mode IN ('drop', 'detach', 'none')),
    -- порог: '30 days' (range) / '10000' (int); NULL => retention выключен
    retention             text,
    sweep_default         boolean     NOT NULL DEFAULT false,
    -- точка отсчёта для int при отсутствии данных
    int_start             bigint      NOT NULL DEFAULT 0,
    -- формат имени партиции для to_char (time); для int игнорируется
    datetime_string       text,
    -- (опц.) таблица-шаблон: LIKE-опции копируются при создании партиции
    template_table        text,
    automatic_maintenance boolean     NOT NULL DEFAULT true,
    created_at            timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT part_config_pk PRIMARY KEY (parent_table)
);

COMMENT ON TABLE  @extschema@.part_config IS
    'Реестр партиционированных таблиц, управляемых partman-lite.';
COMMENT ON COLUMN @extschema@.part_config.parent_table IS
    'Полное имя родителя: schema.table.';
COMMENT ON COLUMN @extschema@.part_config.control IS
    'Колонка-якорь партиционирования (date/timestamp для range, целый тип для int).';
COMMENT ON COLUMN @extschema@.part_config.partition_type IS
    'range = по дате/времени; int = по целочисленной колонке.';
COMMENT ON COLUMN @extschema@.part_config.partition_interval IS
    'Шаг партиции: text, приводимый к interval (range) или bigint (int).';
COMMENT ON COLUMN @extschema@.part_config.premake_future IS
    'Сколько партиций создавать ВПЕРЁД от текущего якоря.';
COMMENT ON COLUMN @extschema@.part_config.premake_past IS
    'Сколько партиций создавать НАЗАД от текущего якоря.';
COMMENT ON COLUMN @extschema@.part_config.retention_mode IS
    'drop = удалять старые партиции; detach = откреплять (оставлять таблицу); none = не трогать.';
COMMENT ON COLUMN @extschema@.part_config.retention IS
    'Порог выбытия (interval для range / bigint для int); NULL => retention выключен.';
COMMENT ON COLUMN @extschema@.part_config.sweep_default IS
    'true => run_maintenance переносит строки из DEFAULT в подходящие партиции (поведение partman).';
COMMENT ON COLUMN @extschema@.part_config.int_start IS
    'Стартовое значение якоря для int при отсутствии данных.';
COMMENT ON COLUMN @extschema@.part_config.datetime_string IS
    'Формат to_char для генерации имён партиций (range); для int игнорируется.';
COMMENT ON COLUMN @extschema@.part_config.template_table IS
    '(Опц.) schema.table — таблица-шаблон, чьи опции копируются при создании партиций.';
COMMENT ON COLUMN @extschema@.part_config.automatic_maintenance IS
    'Учитывается run_maintenance() при обходе всех таблиц.';

-- ----------------------------------------------------------------------------
-- _parse_parent_table(text) → (schema name, table name)
-- Разбирает 'schema.table', требует обязательной схемы.
-- ----------------------------------------------------------------------------
CREATE FUNCTION @extschema@._parse_parent_table(p_parent text)
RETURNS TABLE (schema_name name, table_name name)
LANGUAGE plpgsql
AS $$
DECLARE
    v_parts text[];
BEGIN
    IF p_parent IS NULL OR btrim(p_parent) = '' THEN
        RAISE EXCEPTION 'Имя таблицы не может быть пустым'
            USING ERRCODE = '22023';  -- invalid_parameter_value
    END IF;

    v_parts := parse_ident(p_parent);
    IF array_length(v_parts, 1) <> 2 THEN
        RAISE EXCEPTION 'Требуется полное имя schema.table, получено: %', p_parent
            USING ERRCODE = '22023';
    END IF;

    schema_name := v_parts[1]::name;
    table_name  := v_parts[2]::name;
    RETURN NEXT;
END;
$$;

COMMENT ON FUNCTION @extschema@._parse_parent_table(text) IS
    'Разбирает schema.table → (schema, table). Требует указания схемы.';

-- ----------------------------------------------------------------------------
-- _validate_interval(text, text) → text
-- Проверяет, что интервал корректен для данного типа партиционирования.
-- Возвращает нормализованное текстовое значение.
-- ----------------------------------------------------------------------------
CREATE FUNCTION @extschema@._validate_interval(p_interval text, p_type text)
RETURNS text
LANGUAGE plpgsql
AS $$
DECLARE
    v_int interval;   -- для range
    v_num bigint;     -- для int
BEGIN
    IF p_interval IS NULL OR btrim(p_interval) = '' THEN
        RAISE EXCEPTION 'Интервал не может быть пустым'
            USING ERRCODE = '22023';
    END IF;

    IF p_type = 'range' THEN
        -- Должен приводиться к interval
        BEGIN
            v_int := p_interval::interval;
        EXCEPTION WHEN OTHERS THEN
            RAISE EXCEPTION 'Некорректный interval для range: %', p_interval
                USING ERRCODE = '22023';
        END;
        RETURN p_interval;

    ELSIF p_type = 'int' THEN
        -- Должен быть положительным целым
        BEGIN
            v_num := p_interval::bigint;
        EXCEPTION WHEN OTHERS THEN
            RAISE EXCEPTION 'Интервал для int должен быть числом: %', p_interval
                USING ERRCODE = '22023';
        END;
        IF v_num <= 0 THEN
            RAISE EXCEPTION 'Интервал для int должен быть положительным: %', p_interval
                USING ERRCODE = '22023';
        END IF;
        RETURN v_num::text;

    ELSE
        RAISE EXCEPTION 'Неизвестный тип партиционирования: %', p_type
            USING ERRCODE = '22023';
    END IF;
END;
$$;

COMMENT ON FUNCTION @extschema@._validate_interval(text, text) IS
    'Валидирует partition_interval для данного partition_type. Возвращает нормализованный текст.';
