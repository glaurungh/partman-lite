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

-- ============================================================================
-- Этап 3: create_parent — регистрация партиционированной таблицы
-- ============================================================================

-- ----------------------------------------------------------------------------
-- _check_parent_table(text) → void
-- Проверяет, что p_parent существует, партиционирован и стратегией RANGE.
-- ----------------------------------------------------------------------------
CREATE FUNCTION @extschema@._check_parent_table(p_parent text)
RETURNS void
LANGUAGE plpgsql
AS $$
DECLARE
    v_parts text[];
    v_schema name;
    v_table name;
    v_is_partitioned boolean;
    v_partstrat  char;
BEGIN
    -- Разбираем 'schema.table'
    SELECT * INTO v_schema, v_table FROM @extschema@._parse_parent_table(p_parent);

    -- Существует ли relation и партиционирован ли он
    SELECT EXISTS(
        SELECT 1
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE c.relname = v_table
          AND n.nspname = v_schema
    ) INTO v_is_partitioned;

    IF NOT v_is_partitioned THEN
        RAISE EXCEPTION 'Таблица не найдена: %', p_parent
            USING ERRCODE = '42P01';  -- undefined_table
    END IF;

    -- Это PARTITION BY RANGE?
    SELECT pt.partstrat
    INTO v_partstrat
    FROM pg_partitioned_table pt
    JOIN pg_class c ON c.oid = pt.partrelid
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE c.relname = v_table
      AND n.nspname = v_schema;

    IF v_partstrat IS NULL THEN
        RAISE EXCEPTION 'Таблица % не является партиционированной', p_parent
            USING ERRCODE = '42809';  -- wrong_object_type
    END IF;

    IF v_partstrat <> 'r' THEN
        RAISE EXCEPTION 'Поддерживается только PARTITION BY RANGE, таблица % использует стратегию %',
            p_parent, v_partstrat
            USING ERRCODE = '0A000';  -- feature_not_supported
    END IF;
END;
$$;

COMMENT ON FUNCTION @extschema@._check_parent_table(text) IS
    'Проверяет, что таблица существует и PARTITION BY RANGE.';

-- ----------------------------------------------------------------------------
-- _check_control_column(name, name, text, text) → void
-- Проверяет существование контрольной колонки и совместимость типа с p_type.
-- ----------------------------------------------------------------------------
CREATE FUNCTION @extschema@._check_control_column(
    p_schema name,
    p_table  name,
    p_control text,
    p_type   text
)
RETURNS void
LANGUAGE plpgsql
AS $$
DECLARE
    v_data_type text;
    v_datetime_types text[] := ARRAY['date', 'timestamp without time zone', 'timestamp with time zone'];
    v_int_types     text[] := ARRAY['smallint', 'integer', 'bigint'];
BEGIN
    SELECT data_type
    INTO v_data_type
    FROM information_schema.columns
    WHERE table_schema = p_schema
      AND table_name   = p_table
      AND column_name  = p_control;

    IF v_data_type IS NULL THEN
        RAISE EXCEPTION 'Контрольная колонка % не найдена в %.%', p_control, p_schema, p_table
            USING ERRCODE = '42703';  -- undefined_column
    END IF;

    IF p_type = 'range' THEN
        IF v_data_type <> ALL(v_datetime_types) THEN
            RAISE EXCEPTION 'Для range-партиционирования контрольная колонка должна быть date/timestamp; получено %',
                v_data_type
                USING ERRCODE = '42804';  -- datatype_mismatch
        END IF;
    ELSIF p_type = 'int' THEN
        IF v_data_type <> ALL(v_int_types) THEN
            RAISE EXCEPTION 'Для int-партиционирования контрольная колонка должна быть целочисленной; получено %',
                v_data_type
                USING ERRCODE = '42804';
        END IF;
    END IF;
END;
$$;

COMMENT ON FUNCTION @extschema@._check_control_column(name, name, text, text) IS
    'Проверяет существование контрольной колонки и совместимость её типа с типом партиционирования.';

-- ----------------------------------------------------------------------------
-- _register_config(...) → void
-- Вставляет строку в part_config; при дубликате (PK) — ошибка.
-- ----------------------------------------------------------------------------
CREATE FUNCTION @extschema@._register_config(
    p_parent_table      text,
    p_control           text,
    p_type              text,
    p_interval          text,
    p_premake_future    integer,
    p_premake_past      integer,
    p_datetime_string   text,
    p_template          text,
    p_int_start         bigint
)
RETURNS void
LANGUAGE plpgsql
AS $$
DECLARE
    v_existing int;
BEGIN
    -- Проверяем дубликат заранее, чтобы выдать понятное сообщение
    SELECT count(*) INTO v_existing
    FROM @extschema@.part_config
    WHERE parent_table = p_parent_table;

    IF v_existing > 0 THEN
        RAISE EXCEPTION 'Таблица % уже зарегистрирована в part_config', p_parent_table
            USING ERRCODE = '23505';  -- unique_violation
    END IF;

    INSERT INTO @extschema@.part_config (
        parent_table, control, partition_type, partition_interval,
        premake_future, premake_past, datetime_string, template_table, int_start
    )
    VALUES (
        p_parent_table, p_control, p_type, p_interval,
        p_premake_future, p_premake_past, p_datetime_string, p_template, p_int_start
    );
END;
$$;

COMMENT ON FUNCTION @extschema@._register_config(text, text, text, text, integer, integer, text, text, bigint) IS
    'Вставляет строку конфигурации в part_config; отвергает дубликат.';

-- ----------------------------------------------------------------------------
-- _create_default_partition(name, name) → void
-- Создаёт DEFAULT-партицию <parent>_default, если её ещё нет.
-- ----------------------------------------------------------------------------
CREATE FUNCTION @extschema@._create_default_partition(
    p_schema name,
    p_table  name
)
RETURNS void
LANGUAGE plpgsql
AS $$
DECLARE
    v_parent_oid regclass := format('%I.%I', p_schema, p_table)::regclass;
    v_part_name  text := format('%I', p_table || '_default');
    v_full_name  text := format('%I.%I', p_schema, p_table || '_default');
    v_exists     boolean;
BEGIN
    -- Уже существует DEFAULT-партиция у этого родителя?
    SELECT EXISTS (
        SELECT 1
        FROM pg_inherits i
        JOIN pg_class c ON c.oid = i.inhrelid
        JOIN pg_class parent ON parent.oid = i.inhparent
        WHERE i.inhparent = v_parent_oid
          AND c.relname = p_table || '_default'
    ) INTO v_exists;

    IF v_exists THEN
        RETURN;  -- уже есть — пропускаем
    END IF;

    EXECUTE format(
        'CREATE TABLE %s PARTITION OF %s DEFAULT',
        v_full_name,
        format('%I.%I', p_schema, p_table)
    );
END;
$$;

COMMENT ON FUNCTION @extschema@._create_default_partition(name, name) IS
    'Создаёт DEFAULT-партицию <parent>_default, если её ещё нет.';

-- ----------------------------------------------------------------------------
-- _get_time_anchor(text) → timestamptz
-- Вычисляет якорь окна для range: date_trunc по интервалу от now().
-- ----------------------------------------------------------------------------
CREATE FUNCTION @extschema@._get_time_anchor(p_interval interval)
RETURNS timestamptz
LANGUAGE plpgsql
AS $$
DECLARE
    v_sec double precision;
    v_trunc_unit text;
BEGIN
    -- Определяем единицу для date_trunc по первой компоненте интервала
    v_sec := extract(epoch FROM p_interval);

    IF p_interval = interval '1 year' THEN
        v_trunc_unit := 'year';
    ELSIF p_interval = interval '1 month' THEN
        v_trunc_unit := 'month';
    ELSIF p_interval = interval '1 week' THEN
        v_trunc_unit := 'week';
    ELSIF p_interval = interval '1 day' OR v_sec = 86400 THEN
        v_trunc_unit := 'day';
    ELSIF p_interval = interval '1 hour' OR v_sec = 3600 THEN
        v_trunc_unit := 'hour';
    ELSE
        -- Произвольный интервал — округляем до дня
        v_trunc_unit := 'day';
    END IF;

    RETURN date_trunc(v_trunc_unit, now());
END;
$$;

COMMENT ON FUNCTION @extschema@._get_time_anchor(interval) IS
    'Якорь окна для range: date_trunc по интервалу от now().';

-- ----------------------------------------------------------------------------
-- _get_int_anchor(name, name, text, bigint, bigint) → bigint
-- Вычисляет якорь окна для int: floor(max(control)/step)*step по всем строкам
-- родителя (декларативное партиционирование прозрачно учитывает партиции).
-- При отсутствии данных (max IS NULL) возвращает p_int_start.
-- ----------------------------------------------------------------------------
CREATE FUNCTION @extschema@._get_int_anchor(
    p_schema    name,
    p_table     name,
    p_control   text,
    p_step      bigint,
    p_int_start bigint
)
RETURNS bigint
LANGUAGE plpgsql
AS $$
DECLARE
    v_max  bigint;
    v_anchor bigint;
BEGIN
    EXECUTE format(
        'SELECT max(%I) FROM %I.%I',
        p_control, p_schema, p_table
    ) INTO v_max;

    IF v_max IS NULL THEN
        RETURN p_int_start;
    END IF;

    v_anchor := floor(v_max::double precision / p_step::double precision)::bigint * p_step;
    RETURN v_anchor;
END;
$$;

COMMENT ON FUNCTION @extschema@._get_int_anchor(name, name, text, bigint, bigint) IS
    'Якорь окна для int: floor(max(control)/step)*step; при отсутствии данных — int_start.';

-- ----------------------------------------------------------------------------
-- _generate_partition_name(text, timestamptz, text) → text
-- Формирует имя партиции: <table>_<to_char(range_start, fmt)>'.
-- Если формат NULL — выбираем по умолчанию (YYYY_MM для month, YYYY_MM_DD для day).
-- ----------------------------------------------------------------------------
CREATE FUNCTION @extschema@._generate_partition_name(
    p_table   text,
    p_start   timestamptz,
    p_fmt     text
)
RETURNS text
LANGUAGE plpgsql
IMMUTABLE
AS $$
DECLARE
    v_fmt text := p_fmt;
BEGIN
    IF v_fmt IS NULL THEN
        v_fmt := 'YYYY_MM_DD';
    END IF;
    RETURN p_table || '_' || to_char(p_start AT TIME ZONE 'UTC', v_fmt);
END;
$$;

COMMENT ON FUNCTION @extschema@._generate_partition_name(text, timestamptz, text) IS
    'Формирует имя партиции <table>_<to_char(range_start, fmt)>.';

-- ----------------------------------------------------------------------------
-- _generate_partition_name(text, bigint) → text  (перегрузка для int)
-- Формирует имя int-партиции: <table>_<range_start>. Формат datetime_string
-- для int игнорируется (см. part_config.datetime_string).
-- ----------------------------------------------------------------------------
CREATE FUNCTION @extschema@._generate_partition_name(
    p_table text,
    p_start bigint
)
RETURNS text
LANGUAGE plpgsql
IMMUTABLE
AS $$
BEGIN
    RETURN p_table || '_' || p_start::text;
END;
$$;

COMMENT ON FUNCTION @extschema@._generate_partition_name(text, bigint) IS
    'Формирует имя int-партиции <table>_<range_start>.';

-- ----------------------------------------------------------------------------
-- _create_single_partition(name, name, text, timestamptz, timestamptz, text) → void
-- Безопасное создание партиции через ATTACH + CHECK паттерн:
--   1. CREATE TABLE ... (LIKE parent INCLUDING ALL)
--   2. ADD CONSTRAINT CHECK (col >= lo AND col < hi)
--   3. ATTACH PARTITION ... FOR VALUES FROM (lo) TO (hi)
--   4. DROP CONSTRAINT
-- Идемпотентно: если партиция с таким именем уже прикреплена — no-op.
-- ----------------------------------------------------------------------------
CREATE FUNCTION @extschema@._create_single_partition(
    p_schema  name,
    p_table   name,
    p_control text,
    p_start   timestamptz,
    p_end     timestamptz,
    p_fmt     text
)
RETURNS void
LANGUAGE plpgsql
AS $$
DECLARE
    v_parent_oid  regclass := format('%I.%I', p_schema, p_table)::regclass;
    v_part_table  text;
    v_part_full   text;
    v_chk_name    text;
    v_part_oid    oid;
BEGIN
    v_part_table := @extschema@._generate_partition_name(p_table, p_start, p_fmt);
    v_part_full  := format('%I.%I', p_schema, v_part_table);
    v_chk_name   := 'tmp_chk_' || v_part_table;

    -- OID потенциально существующей таблицы с таким именем (или NULL)
    SELECT c.oid
    INTO v_part_oid
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE c.relname = v_part_table
      AND n.nspname = p_schema;

    -- Уже прикреплена как партиция родителя? (идемпотентность)
    IF v_part_oid IS NOT NULL AND EXISTS (
        SELECT 1 FROM pg_inherits
        WHERE inhparent = v_parent_oid AND inhrelid = v_part_oid
    ) THEN
        RETURN;
    END IF;

    IF v_part_oid IS NULL THEN
        -- 1. Создаём standalone-таблицу как LIKE parent INCLUDING ALL
        EXECUTE format(
            'CREATE TABLE %s (LIKE %I.%I INCLUDING ALL)',
            v_part_full, p_schema, p_table
        );
    END IF;

    -- 2. Перенос строк из DEFAULT-партиции, попадающих в [p_start, p_end), в
    --    создаваемую standalone-таблицу. Идёт ДО ATTACH: к моменту ATTACH DEFAULT
    --    чист в этом диапазоне, поэтому ATTACH проходит без ошибки конфликта и
    --    без full scan. Атомарно: DELETE и INSERT в одном выражении (Crunchy).
    --    DEFAULT-партиция называется <table>_default (см. _create_default_partition).
    EXECUTE format(
        'WITH moved AS ('
            ' DELETE FROM %I.%I WHERE %I >= %L AND %I < %L RETURNING *'
        ') INSERT INTO %s SELECT * FROM moved',
        p_schema, p_table || '_default',
        p_control, p_start, p_control, p_end,
        v_part_full
    );

    -- 3. Добавляем временный CHECK на диапазон (нужен для ATTACH без full scan)
    EXECUTE format(
        'ALTER TABLE %s ADD CONSTRAINT %I CHECK (%I >= %L AND %I < %L) NOT VALID',
        v_part_full, v_chk_name, p_control, p_start, p_control, p_end
    );

    -- 4. ATTACH к родителю
    EXECUTE format(
        'ALTER TABLE %I.%I ATTACH PARTITION %s FOR VALUES FROM (%L) TO (%L)',
        p_schema, p_table, v_part_full, p_start, p_end
    );

    -- 5. Убираем временный CHECK (ATTACH оставил своё partition constraint)
    EXECUTE format(
        'ALTER TABLE %s DROP CONSTRAINT IF EXISTS %I',
        v_part_full, v_chk_name
    );
END;
$$;

COMMENT ON FUNCTION @extschema@._create_single_partition(name, name, text, timestamptz, timestamptz, text) IS
    'Безопасное создание партиции: перенос строк DEFAULT в диапазоне в новую партицию, затем ATTACH + временный CHECK.';

-- ----------------------------------------------------------------------------
-- _create_single_partition(name, name, text, bigint, bigint, text) → void
-- Перегрузка для int: тот же безопасный ATTACH+CHECK-паттерн, что и для time,
-- но с целочисленными границами [p_start, p_end). p_fmt игнорируется (имя
-- int-партиции формируется по числовой нижней границе). Идемпотентно.
-- ----------------------------------------------------------------------------
CREATE FUNCTION @extschema@._create_single_partition(
    p_schema  name,
    p_table   name,
    p_control text,
    p_start   bigint,
    p_end     bigint,
    p_fmt     text
)
RETURNS void
LANGUAGE plpgsql
AS $$
DECLARE
    v_parent_oid  regclass := format('%I.%I', p_schema, p_table)::regclass;
    v_part_table  text;
    v_part_full   text;
    v_chk_name    text;
    v_part_oid    oid;
BEGIN
    v_part_table := @extschema@._generate_partition_name(p_table, p_start);
    v_part_full  := format('%I.%I', p_schema, v_part_table);
    v_chk_name   := 'tmp_chk_' || v_part_table;

    -- OID потенциально существующей таблицы с таким именем (или NULL)
    SELECT c.oid
    INTO v_part_oid
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE c.relname = v_part_table
      AND n.nspname = p_schema;

    -- Уже прикреплена как партиция родителя? (идемпотентность)
    IF v_part_oid IS NOT NULL AND EXISTS (
        SELECT 1 FROM pg_inherits
        WHERE inhparent = v_parent_oid AND inhrelid = v_part_oid
    ) THEN
        RETURN;
    END IF;

    IF v_part_oid IS NULL THEN
        -- 1. Создаём standalone-таблицу как LIKE parent INCLUDING ALL
        EXECUTE format(
            'CREATE TABLE %s (LIKE %I.%I INCLUDING ALL)',
            v_part_full, p_schema, p_table
        );
    END IF;

    -- 2. Перенос строк из DEFAULT-партиции, попадающих в [p_start, p_end), в
    --    создаваемую standalone-таблицу (до ATTACH — см. range-перегрузку).
    --    Границы bigint подставляются как числа (%s, без кавычек).
    EXECUTE format(
        'WITH moved AS ('
            ' DELETE FROM %I.%I WHERE %I >= %s AND %I < %s RETURNING *'
        ') INSERT INTO %s SELECT * FROM moved',
        p_schema, p_table || '_default',
        p_control, p_start, p_control, p_end,
        v_part_full
    );

    -- 3. Добавляем временный CHECK на диапазон (нужен для ATTACH без full scan)
    EXECUTE format(
        'ALTER TABLE %s ADD CONSTRAINT %I CHECK (%I >= %s AND %I < %s) NOT VALID',
        v_part_full, v_chk_name, p_control, p_start, p_control, p_end
    );

    -- 4. ATTACH к родителю
    EXECUTE format(
        'ALTER TABLE %I.%I ATTACH PARTITION %s FOR VALUES FROM (%s) TO (%s)',
        p_schema, p_table, v_part_full, p_start, p_end
    );

    -- 5. Убираем временный CHECK (ATTACH оставил своё partition constraint)
    EXECUTE format(
        'ALTER TABLE %s DROP CONSTRAINT IF EXISTS %I',
        v_part_full, v_chk_name
    );
END;
$$;

COMMENT ON FUNCTION @extschema@._create_single_partition(name, name, text, bigint, bigint, text) IS
    'Безопасное создание int-партиции: перенос строк DEFAULT в диапазоне в новую партицию, затем ATTACH + временный CHECK.';

-- ----------------------------------------------------------------------------
-- create_parent(text, text, text, text, ...) → void
-- Публичная точка входа: регистрирует партиционированную таблицу в partman-lite,
-- создаёт DEFAULT-партицию и начальное окно партиций.
-- ----------------------------------------------------------------------------
CREATE FUNCTION @extschema@.create_parent(
    p_parent          text,
    p_control         text,
    p_type            text,
    p_interval        text,
    p_premake_future  integer  DEFAULT 4,
    p_premake_past    integer  DEFAULT 1,
    p_datetime_string text    DEFAULT NULL,
    p_template        text    DEFAULT NULL,
    p_int_start       bigint  DEFAULT 0
)
RETURNS void
LANGUAGE plpgsql
AS $$
DECLARE
    v_schema     name;
    v_table      name;
    v_norm_interval text;
    v_fmt        text;
    v_offset     integer;
    -- range
    v_interval   interval;
    v_anchor     timestamptz;
    v_start      timestamptz;
    v_end        timestamptz;
    -- int
    v_step       bigint;
    v_int_anchor bigint;
    v_int_start  bigint;
    v_int_start_lo bigint;
    v_int_end_lo bigint;
BEGIN
    -- Валидация
    PERFORM @extschema@._check_parent_table(p_parent);
    SELECT * INTO v_schema, v_table FROM @extschema@._parse_parent_table(p_parent);
    PERFORM @extschema@._check_control_column(v_schema, v_table, p_control, p_type);
    v_norm_interval := @extschema@._validate_interval(p_interval, p_type);

    -- Эксклюзивная блокировка родителя на всю операцию: создание DEFAULT,
    -- перенос строк и ATTACH начального окна атомарны относительно параллельных
    -- писателей (иначе писатель между переносом и ATTACH испортит DEFAULT).
    -- Обслуживание/создание проводятся в сервисное окно.
    EXECUTE format('LOCK TABLE %I.%I IN ACCESS EXCLUSIVE MODE', v_schema, v_table);

    -- Регистрируем конфигурацию
    PERFORM @extschema@._register_config(
        p_parent, p_control, p_type, v_norm_interval,
        p_premake_future, p_premake_past, p_datetime_string, p_template, p_int_start
    );

    -- Создаём DEFAULT-партицию (общая для range и int)
    PERFORM @extschema@._create_default_partition(v_schema, v_table);

    IF p_type = 'range' THEN
        -- Окно партиций (range): date_trunc от now()
        v_interval := v_norm_interval::interval;
        v_anchor   := @extschema@._get_time_anchor(v_interval);
        v_fmt      := COALESCE(p_datetime_string, 'YYYY_MM_DD');

        FOR v_offset IN -p_premake_past .. p_premake_future LOOP
            v_start := v_anchor + (v_offset    ) * v_interval;
            v_end   := v_anchor + (v_offset + 1) * v_interval;
            PERFORM @extschema@._create_single_partition(
                v_schema, v_table, p_control, v_start, v_end, v_fmt
            );
        END LOOP;

    ELSIF p_type = 'int' THEN
        -- Окно партиций (int): вокруг якоря floor(max/step)*step (или int_start)
        v_step       := v_norm_interval::bigint;
        v_int_start  := COALESCE(p_int_start, 0);
        v_int_anchor := @extschema@._get_int_anchor(
            v_schema, v_table, p_control, v_step, v_int_start
        );

        FOR v_offset IN -p_premake_past .. p_premake_future LOOP
            v_int_start_lo := v_int_anchor + (v_offset    ) * v_step;
            v_int_end_lo   := v_int_anchor + (v_offset + 1) * v_step;
            PERFORM @extschema@._create_single_partition(
                v_schema, v_table, p_control, v_int_start_lo, v_int_end_lo, NULL
            );
        END LOOP;

    ELSE
        RAISE EXCEPTION 'Неизвестный тип партиционирования: %', p_type
            USING ERRCODE = '0A000';
    END IF;
END;
$$;

COMMENT ON FUNCTION @extschema@.create_parent(text, text, text, text, integer, integer, text, text, bigint) IS
    'Регистрирует партиционированную таблицу: валидация, конфиг, DEFAULT-партиция, окно партиций.';

-- ============================================================================
-- Этап 4: create_partition + premake_partitions
-- ============================================================================

-- ----------------------------------------------------------------------------
-- create_partition(text, timestamptz, timestamptz) → void
-- Создаёт одну партицию по явно заданным границам [p_range_start, p_range_end)
-- для уже зарегистрированной таблицы. Идемпотентно (см. _create_single_partition).
-- Если DEFAULT содержит строки, чьи значения попадают в диапазон, они
-- переносятся в создаваемую партицию до ATTACH (см. _create_single_partition),
-- поэтому ошибки конфликта ATTACH не возникает.
-- ----------------------------------------------------------------------------
CREATE FUNCTION @extschema@.create_partition(
    p_parent       text,
    p_range_start  timestamptz,
    p_range_end    timestamptz
)
RETURNS void
LANGUAGE plpgsql
AS $$
DECLARE
    v_schema    name;
    v_table     name;
    v_control   text;
    v_fmt       text;
    v_type      text;
BEGIN
    -- Разбор имени (даёт и проверку schema-qualified)
    SELECT * INTO v_schema, v_table FROM @extschema@._parse_parent_table(p_parent);

    -- Должна быть зарегистрирована в part_config
    SELECT control, partition_type, datetime_string
      INTO v_control, v_type, v_fmt
    FROM @extschema@.part_config
    WHERE parent_table = p_parent;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Таблица % не зарегистрирована в part_config', p_parent
            USING ERRCODE = '42P01';  -- undefined_table
    END IF;

    -- На этом этапе поддерживается только range
    IF v_type <> 'range' THEN
        RAISE EXCEPTION 'create_partition поддерживает только range (зарегистрирован тип: %)', v_type
            USING ERRCODE = '0A000';
    END IF;

    IF p_range_start IS NULL OR p_range_end IS NULL OR p_range_start >= p_range_end THEN
        RAISE EXCEPTION 'Некорректные границы партиции: [%, %)', p_range_start, p_range_end
            USING ERRCODE = '22023';  -- invalid_parameter_value
    END IF;

    -- Эксклюзивная блокировка: перенос строк + ATTACH атомарны относительно
    -- параллельных писателей (сервисное окно).
    EXECUTE format('LOCK TABLE %I.%I IN ACCESS EXCLUSIVE MODE', v_schema, v_table);

    v_fmt := COALESCE(v_fmt, 'YYYY_MM_DD');
    PERFORM @extschema@._create_single_partition(
        v_schema, v_table, v_control, p_range_start, p_range_end, v_fmt
    );
END;
$$;

COMMENT ON FUNCTION @extschema@.create_partition(text, timestamptz, timestamptz) IS
    'Создаёт одну партицию по явным границам [start, end) для зарегистрированной таблицы.';

-- ----------------------------------------------------------------------------
-- create_partition(text, bigint, bigint) → void  (перегрузка для int)
-- Создаёт одну int-партицию по явно заданным целочисленным границам
-- [p_range_start, p_range_end) для уже зарегистрированной int-таблицы.
-- Идемпотентно; безопасный ATTACH+CHECK-паттерн. Перегрузка диспетчеризуется
-- по типу аргументов (bigint вместо timestamptz).
-- ----------------------------------------------------------------------------
CREATE FUNCTION @extschema@.create_partition(
    p_parent       text,
    p_range_start  bigint,
    p_range_end    bigint
)
RETURNS void
LANGUAGE plpgsql
AS $$
DECLARE
    v_schema    name;
    v_table     name;
    v_control   text;
    v_type      text;
BEGIN
    -- Разбор имени (даёт и проверку schema-qualified)
    SELECT * INTO v_schema, v_table FROM @extschema@._parse_parent_table(p_parent);

    -- Должна быть зарегистрирована в part_config
    SELECT control, partition_type
      INTO v_control, v_type
    FROM @extschema@.part_config
    WHERE parent_table = p_parent;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Таблица % не зарегистрирована в part_config', p_parent
            USING ERRCODE = '42P01';  -- undefined_table
    END IF;

    -- Перегрузка int: таблица должна быть зарегистрирована как int
    IF v_type <> 'int' THEN
        RAISE EXCEPTION 'create_partition(bigint) применим только к int-таблице (зарегистрирован тип: %)', v_type
            USING ERRCODE = '0A000';
    END IF;

    IF p_range_start IS NULL OR p_range_end IS NULL OR p_range_start >= p_range_end THEN
        RAISE EXCEPTION 'Некорректные границы партиции: [%, %)', p_range_start, p_range_end
            USING ERRCODE = '22023';  -- invalid_parameter_value
    END IF;

    -- Эксклюзивная блокировка: перенос строк + ATTACH атомарны (сервисное окно).
    EXECUTE format('LOCK TABLE %I.%I IN ACCESS EXCLUSIVE MODE', v_schema, v_table);

    PERFORM @extschema@._create_single_partition(
        v_schema, v_table, v_control, p_range_start, p_range_end, NULL
    );
END;
$$;

COMMENT ON FUNCTION @extschema@.create_partition(text, bigint, bigint) IS
    'Создаёт одну int-партицию по явным границам [start, end) для зарегистрированной int-таблицы.';

-- ----------------------------------------------------------------------------
-- premake_partitions(text) → void
-- Дозаполняет окно партиций вокруг текущего якоря (premake_future вперёд,
-- premake_past назад) по настройкам part_config. Идемпотентно: уже существующие
-- партиции сохраняются, повторный вызов — no-op. Строки DEFAULT, попадающие в
-- диапазоны недостающих партиций, переносятся в них при создании (ошибки
-- ATTACH-конфликта больше не возникает).
-- ----------------------------------------------------------------------------
CREATE FUNCTION @extschema@.premake_partitions(p_parent text)
RETURNS void
LANGUAGE plpgsql
AS $$
DECLARE
    v_schema     name;
    v_table      name;
    v_control    text;
    v_type       text;
    v_interval_text text;
    v_fmt        text;
    v_future     integer;
    v_past       integer;
    v_offset     integer;
    -- range
    v_interval   interval;
    v_anchor     timestamptz;
    v_start      timestamptz;
    v_end        timestamptz;
    -- int
    v_step       bigint;
    v_int_anchor bigint;
    v_int_start  bigint;
    v_int_start_lo bigint;
    v_int_end_lo bigint;
BEGIN
    SELECT * INTO v_schema, v_table FROM @extschema@._parse_parent_table(p_parent);

    SELECT control, partition_type, partition_interval,
           datetime_string, premake_future, premake_past
      INTO v_control, v_type, v_interval_text, v_fmt, v_future, v_past
    FROM @extschema@.part_config
    WHERE parent_table = p_parent;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Таблица % не зарегистрирована в part_config', p_parent
            USING ERRCODE = '42P01';  -- undefined_table
    END IF;

    -- Эксклюзивная блокировка: создание нескольких партиций окна с переносом
    -- строк и ATTACH атомарно относительно параллельных писателей (сервисное
    -- окно). Держится всю функцию; снимается по завершении транзакции.
    EXECUTE format('LOCK TABLE %I.%I IN ACCESS EXCLUSIVE MODE', v_schema, v_table);

    IF v_type = 'range' THEN
        v_interval := v_interval_text::interval;
        v_anchor   := @extschema@._get_time_anchor(v_interval);
        v_fmt      := COALESCE(v_fmt, 'YYYY_MM_DD');

        FOR v_offset IN -v_past .. v_future LOOP
            v_start := v_anchor + (v_offset    ) * v_interval;
            v_end   := v_anchor + (v_offset + 1) * v_interval;
            PERFORM @extschema@._create_single_partition(
                v_schema, v_table, v_control, v_start, v_end, v_fmt
            );
        END LOOP;

    ELSIF v_type = 'int' THEN
        v_step       := v_interval_text::bigint;
        SELECT int_start INTO v_int_start
          FROM @extschema@.part_config
         WHERE parent_table = p_parent;
        v_int_start  := COALESCE(v_int_start, 0);
        v_int_anchor := @extschema@._get_int_anchor(
            v_schema, v_table, v_control, v_step, v_int_start
        );

        FOR v_offset IN -v_past .. v_future LOOP
            v_int_start_lo := v_int_anchor + (v_offset    ) * v_step;
            v_int_end_lo   := v_int_anchor + (v_offset + 1) * v_step;
            PERFORM @extschema@._create_single_partition(
                v_schema, v_table, v_control, v_int_start_lo, v_int_end_lo, NULL
            );
        END LOOP;

    ELSE
        RAISE EXCEPTION 'Неизвестный тип партиционирования: %', v_type
            USING ERRCODE = '0A000';
    END IF;
END;
$$;

COMMENT ON FUNCTION @extschema@.premake_partitions(text) IS
    'Дозаполняет окно партиций вокруг текущего якоря по настройкам part_config (range).';

-- ============================================================================
-- Этап 6: run_maintenance + retention
-- ============================================================================

-- ----------------------------------------------------------------------------
-- _partition_bounds(regclass) → TABLE(part_name text, range_end text)
-- Для каждой дочерней таблицы (партиции) родителя возвращает имя и текстовую
-- верхнюю границу диапазона, извлечённую из relpartbound. Для DEFAULT-партиции
-- и партиций с MINVALUE/MAXVALUE (без числовой/датной верхней границы)
-- range_end = NULL. Формат relpartbound (pg_get_expr):
--   FOR VALUES FROM ('...') TO ('...')   — обычная партиция
--   DEFAULT                              — DEFAULT-партиция (нет TO)
--   ... TO (MAXVALUE)                    — нет верхней границы → NULL
-- ----------------------------------------------------------------------------
CREATE FUNCTION @extschema@._partition_bounds(p_parent_oid regclass)
RETURNS TABLE (part_name text, range_end text)
LANGUAGE plpgsql
AS $$
DECLARE
    v_expr text;
    v_match text[];
BEGIN
    FOR part_name, v_expr IN
        SELECT c.relname, pg_get_expr(c.relpartbound, c.oid)
        FROM pg_inherits i
        JOIN pg_class c ON c.oid = i.inhrelid
        WHERE i.inhparent = p_parent_oid
        ORDER BY c.relname
    LOOP
        v_match := regexp_match(v_expr, ' TO \(''([^'']*)''\)');
        -- Нет ' TO ('...')' (DEFAULT) или внутри MAXVALUE → NULL
        range_end := v_match[1];
        RETURN NEXT;
    END LOOP;
END;
$$;

COMMENT ON FUNCTION @extschema@._partition_bounds(regclass) IS
    'Имя и текстовая верхняя граница для каждой партиции родителя; NULL для DEFAULT/MAXVALUE.';

-- ----------------------------------------------------------------------------
-- _list_partitions_le(text, timestamptz) → TABLE(part_name text)
-- Имена партиций родителя, чья верхняя граница (range_end) не превышает порога
-- p_cutoff. DEFAULT-партиция никогда не возвращается (её range_end = NULL).
-- ----------------------------------------------------------------------------
CREATE FUNCTION @extschema@._list_partitions_le(
    p_parent text,
    p_cutoff timestamptz
)
RETURNS TABLE (part_name text)
LANGUAGE plpgsql
AS $$
BEGIN
    RETURN QUERY
    SELECT b.part_name
    FROM @extschema@._partition_bounds(p_parent::regclass) b
    WHERE b.range_end IS NOT NULL
      AND b.range_end::timestamptz <= p_cutoff;
END;
$$;

COMMENT ON FUNCTION @extschema@._list_partitions_le(text, timestamptz) IS
    'Партиции родителя с range_end <= cutoff (range); DEFAULT исключается.';

-- ----------------------------------------------------------------------------
-- _list_partitions_le(text, bigint) → TABLE(part_name text)
-- Перегрузка для int-партиционирования: числовая верхняя граница <= cutoff.
-- ----------------------------------------------------------------------------
CREATE FUNCTION @extschema@._list_partitions_le(
    p_parent text,
    p_cutoff bigint
)
RETURNS TABLE (part_name text)
LANGUAGE plpgsql
AS $$
BEGIN
    RETURN QUERY
    SELECT b.part_name
    FROM @extschema@._partition_bounds(p_parent::regclass) b
    WHERE b.range_end IS NOT NULL
      AND b.range_end::bigint <= p_cutoff;
END;
$$;

COMMENT ON FUNCTION @extschema@._list_partitions_le(text, bigint) IS
    'Int-партиции родителя с range_end <= cutoff (int); DEFAULT исключается.';

-- ----------------------------------------------------------------------------
-- _dispose_partition(text, text, text) → void
-- Выбытие одной партиции согласно режиму:
--   'drop'   → DROP TABLE (таблица удаляется вместе с данными)
--   'detach' → DETACH PARTITION (таблица остаётся standalone, данные сохранены)
--   'none'   → невозможный путь (отсечён в _apply_retention); защита от
--              неизвестного режима — RAISE EXCEPTION.
-- Все идентификаторы экранируются через format('%I').
-- ----------------------------------------------------------------------------
CREATE FUNCTION @extschema@._dispose_partition(
    p_parent    text,
    p_part_name text,
    p_mode      text
)
RETURNS void
LANGUAGE plpgsql
AS $$
DECLARE
    v_schema name;
    v_parent name;
BEGIN
    SELECT * INTO v_schema, v_parent FROM @extschema@._parse_parent_table(p_parent);

    IF p_mode = 'drop' THEN
        EXECUTE format('DROP TABLE %I.%I', v_schema, p_part_name);

    ELSIF p_mode = 'detach' THEN
        EXECUTE format('ALTER TABLE %I.%I DETACH PARTITION %I.%I',
                       v_schema, v_parent, v_schema, p_part_name);

    ELSIF p_mode = 'none' THEN
        -- Должно быть отсечено ранним RETURN в _apply_retention; если мы здесь —
        -- это ошибка вызывающей стороны.
        RAISE EXCEPTION '_dispose_partition вызван с режимом none для %.%', v_schema, p_part_name
            USING ERRCODE = '55000';  -- object_not_in_prerequisite_state

    ELSE
        RAISE EXCEPTION 'Неизвестный режим retention: %', p_mode
            USING ERRCODE = '22023';  -- invalid_parameter_value
    END IF;
END;
$$;

COMMENT ON FUNCTION @extschema@._dispose_partition(text, text, text) IS
    'Выбытие партиции: drop (DROP TABLE) или detach (DETACH PARTITION, таблица остаётся).';

-- ----------------------------------------------------------------------------
-- _apply_retention(text) → void
-- Применяет retention к зарегистрированной таблице по её part_config:
--   - retention_mode='none' ИЛИ retention IS NULL → ранний RETURN (no-op).
--   - range: cutoff = time_anchor − retention::interval
--   - int:   cutoff = int_anchor  − retention::bigint
-- Партиции (не DEFAULT) с range_end <= cutoff выбывают согласно retention_mode.
-- Якорь вычисляется здесь же и совпадает с якорем premake_partitions (оба
-- используют _get_time_anchor / _get_int_anchor в одной транзакции).
-- ----------------------------------------------------------------------------
CREATE FUNCTION @extschema@._apply_retention(p_parent text)
RETURNS void
LANGUAGE plpgsql
AS $$
DECLARE
    v_schema     name;
    v_table      name;
    v_mode       text;
    v_retention  text;
    v_type       text;
    v_interval_text text;
    v_control    text;
    v_int_start  bigint;
    v_parts      text[];
    v_part       text;
    -- anchor / cutoff
    v_time_anchor timestamptz;
    v_cutoff_ts   timestamptz;
    v_step        bigint;
    v_int_anchor  bigint;
    v_cutoff_int  bigint;
BEGIN
    SELECT retention_mode, retention, partition_type, partition_interval,
           control, int_start
      INTO v_mode, v_retention, v_type, v_interval_text, v_control, v_int_start
    FROM @extschema@.part_config
    WHERE parent_table = p_parent;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Таблица % не зарегистрирована в part_config', p_parent
            USING ERRCODE = '42P01';  -- undefined_table
    END IF;

    -- Ранний выход: retention выключен
    IF v_mode = 'none' OR v_retention IS NULL THEN
        RETURN;
    END IF;

    SELECT * INTO v_schema, v_table FROM @extschema@._parse_parent_table(p_parent);

    -- Список выбывающих партиций материализуем ВНЕ цикла: выбытие (DROP/DETACH)
    -- меняет pg_inherits, и курсор поверх него внутри цикла ненадёжен.
    IF v_type = 'range' THEN
        v_time_anchor := @extschema@._get_time_anchor(v_interval_text::interval);
        v_cutoff_ts   := v_time_anchor - v_retention::interval;
        SELECT array_agg(part_name) INTO v_parts
        FROM @extschema@._list_partitions_le(p_parent, v_cutoff_ts);

    ELSIF v_type = 'int' THEN
        v_step       := v_interval_text::bigint;
        v_int_anchor := @extschema@._get_int_anchor(
            v_schema, v_table, v_control, v_step, COALESCE(v_int_start, 0)
        );
        v_cutoff_int := v_int_anchor - v_retention::bigint;
        SELECT array_agg(part_name) INTO v_parts
        FROM @extschema@._list_partitions_le(p_parent, v_cutoff_int);

    ELSE
        RAISE EXCEPTION 'Неизвестный тип партиционирования: %', v_type
            USING ERRCODE = '0A000';
    END IF;

    FOREACH v_part IN ARRAY COALESCE(v_parts, ARRAY[]::text[]) LOOP
        PERFORM @extschema@._dispose_partition(p_parent, v_part, v_mode);
    END LOOP;
END;
$$;

COMMENT ON FUNCTION @extschema@._apply_retention(text) IS
    'Применяет retention: выбытие партиций с range_end <= cutoff относительно текущего якоря.';

-- ----------------------------------------------------------------------------
-- _run_maintenance_one(text) → void
-- Обслуживание одной таблицы: чтение конфига (проверка регистрации),
-- premake_partitions (достроение окна), _apply_retention. Порядок шагов
-- зафиксирован: сначала окно, затем retention на одном текущем якоре.
-- ----------------------------------------------------------------------------
CREATE FUNCTION @extschema@._run_maintenance_one(p_parent text)
RETURNS void
LANGUAGE plpgsql
AS $$
DECLARE
    v_dummy  text;
    v_schema name;
    v_table  name;
BEGIN
    SELECT parent_table INTO v_dummy
    FROM @extschema@.part_config
    WHERE parent_table = p_parent;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Таблица % не зарегистрирована в part_config', p_parent
            USING ERRCODE = '42P01';  -- undefined_table
    END IF;

    -- Эксклюзивная блокировка на всю операцию обслуживания (premake + retention):
    -- создание партиций с переносом строк и retention-выбытие атомарны
    -- относительно параллельных писателей (сервисное окно). Держится до конца
    -- транзакции; premake_partitions внутри переукрепляет её (idempotent LOCK).
    SELECT * INTO v_schema, v_table FROM @extschema@._parse_parent_table(p_parent);
    EXECUTE format('LOCK TABLE %I.%I IN ACCESS EXCLUSIVE MODE', v_schema, v_table);

    -- (1) достроение окна партиций (переносит строки DEFAULT в новые партиции)
    PERFORM @extschema@.premake_partitions(p_parent);
    -- (2) retention
    PERFORM @extschema@._apply_retention(p_parent);
END;
$$;

COMMENT ON FUNCTION @extschema@._run_maintenance_one(text) IS
    'Обслуживание одной таблицы: premake, затем retention.';

-- ----------------------------------------------------------------------------
-- run_maintenance(text DEFAULT NULL) → void
-- Единая точка обслуживания:
--   p_parent = NULL → обходит все строки part_config с automatic_maintenance,
--                     вызывает _run_maintenance_one для каждой.
--   p_parent задан  → обслуживание одной таблицы (должна быть зарегистрирована).
-- При ошибке обслуживания одной таблицы обход прерывается (v1 не маскирует ошибки).
-- ----------------------------------------------------------------------------
CREATE FUNCTION @extschema@.run_maintenance(p_parent text DEFAULT NULL)
RETURNS void
LANGUAGE plpgsql
AS $$
DECLARE
    v_parent text;
BEGIN
    IF p_parent IS NULL THEN
        FOR v_parent IN
            SELECT parent_table
            FROM @extschema@.part_config
            WHERE automatic_maintenance
            ORDER BY parent_table
        LOOP
            PERFORM @extschema@._run_maintenance_one(v_parent);
        END LOOP;
        RETURN;
    END IF;

    -- Проверка schema-qualified имени (даёт понятную ошибку при отсутствии схемы)
    PERFORM @extschema@._parse_parent_table(p_parent);
    -- Проверка регистрации и само обслуживание — в _run_maintenance_one
    PERFORM @extschema@._run_maintenance_one(p_parent);
END;
$$;

COMMENT ON FUNCTION @extschema@.run_maintenance(text) IS
    'Обслуживание одной таблицы (p_parent) или всех с automatic_maintenance (NULL): premake + retention.';

-- ============================================================================
-- Этап 8: утилиты — show_partitions / check_default / detach_partition
-- ============================================================================

-- ----------------------------------------------------------------------------
-- _partition_bounds_full(regclass) → TABLE(part_name text, range_start text,
--                                          range_end text, is_default boolean)
-- Для каждой дочерней таблицы (партиции) родителя возвращает имя, ОБЕ границы
-- диапазона (range_start, range_end) и признак DEFAULT-партиции. Границы
-- извлекаются из relpartbound через pg_get_expr:
--   FOR VALUES FROM ('...') TO ('...')  — обычная партиция
--   DEFAULT                             — DEFAULT-партиция (обе границы NULL)
--   FROM (MINVALUE) / TO (MAXVALUE)     — соответствующая граница NULL
-- В отличие от _partition_bounds (только range_end, для retention), этот хелпер
-- нужен для инспекции (show_partitions): отдаёт и нижнюю границу, и is_default.
-- ----------------------------------------------------------------------------
CREATE FUNCTION @extschema@._partition_bounds_full(p_parent_oid regclass)
RETURNS TABLE (part_name text, range_start text, range_end text, is_default boolean)
LANGUAGE plpgsql
AS $$
DECLARE
    v_expr     text;
    v_m_start  text[];
    v_m_end    text[];
BEGIN
    FOR part_name, v_expr IN
        SELECT c.relname, pg_get_expr(c.relpartbound, c.oid)
        FROM pg_inherits i
        JOIN pg_class c ON c.oid = i.inhrelid
        WHERE i.inhparent = p_parent_oid
        ORDER BY c.relname
    LOOP
        is_default := (v_expr = 'DEFAULT');
        IF is_default THEN
            range_start := NULL;
            range_end   := NULL;
        ELSE
            -- Нижняя граница: текст между FROM (' и '). MINVALUE → NULL.
            v_m_start := regexp_match(v_expr, ' FROM \(''([^'']*)''\)');
            range_start := v_m_start[1];
            -- Верхняя граница: текст между TO (' и '). MAXVALUE/нет TO → NULL.
            v_m_end := regexp_match(v_expr, ' TO \(''([^'']*)''\)');
            range_end := v_m_end[1];
        END IF;
        RETURN NEXT;
    END LOOP;
END;
$$;

COMMENT ON FUNCTION @extschema@._partition_bounds_full(regclass) IS
    'Имя, обе границы диапазона и признак DEFAULT для каждой партиции родителя; NULL-границы для DEFAULT/MINVALUE/MAXVALUE.';

-- ----------------------------------------------------------------------------
-- show_partitions(text) → TABLE(part_name text, range_start text,
--                                 range_end text, is_default boolean)
-- Публичная инспекция партиций зарегистрированной таблицы: имя, нижняя и
-- верхняя границы (text, как в _partition_bounds — приведение к типу на стороне
-- вызывающего), признак DEFAULT-партиции. DEFAULT включается в результат с
-- NULL-границами. Поддерживает range и int единообразно.
-- ----------------------------------------------------------------------------
CREATE FUNCTION @extschema@.show_partitions(p_parent text)
RETURNS TABLE (part_name text, range_start text, range_end text, is_default boolean)
LANGUAGE plpgsql
AS $$
DECLARE
    v_dummy text;
BEGIN
    -- Проверка schema-qualified имени В ПЕРВУЮ ОЧЕРЕДЬ: так имя без схемы
    -- (напр. 'events') получает осмысленную ошибку 22023 «требуется schema.table»,
    -- а не «не зарегистрирована» (ведь part_config хранит полные имена).
    PERFORM @extschema@._parse_parent_table(p_parent);

    -- Проверка регистрации
    SELECT parent_table INTO v_dummy
    FROM @extschema@.part_config
    WHERE parent_table = p_parent;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Таблица % не зарегистрирована в part_config', p_parent
            USING ERRCODE = '42P01';  -- undefined_table
    END IF;

    RETURN QUERY
    SELECT * FROM @extschema@._partition_bounds_full(p_parent::regclass);
END;
$$;

COMMENT ON FUNCTION @extschema@.show_partitions(text) IS
    'Список партиций зарегистрированной таблицы с границами и признаком DEFAULT (range/int).';

-- ----------------------------------------------------------------------------
-- check_default(text) → bigint
-- Количество «стрэй»-строк в DEFAULT-партиции зарегистрированной таблицы —
-- строк, чьи значения контрольной колонки не попали ни в одну созданную
-- партицию окна и остались в DEFAULT-буфере. Диагностика health'а буфера.
-- Прямой count(*) по <parent>_default (планировщик не расширяет имя до
-- родителя); не модифицирует данные и не трогает объект DEFAULT.
-- ----------------------------------------------------------------------------
CREATE FUNCTION @extschema@.check_default(p_parent text)
RETURNS bigint
LANGUAGE plpgsql
AS $$
DECLARE
    v_schema name;
    v_table  name;
    v_dummy  text;
    v_cnt    bigint;
BEGIN
    -- Проверка schema-qualified имени В ПЕРВУЮ ОЧЕРЕДЬ (см. show_partitions).
    SELECT * INTO v_schema, v_table FROM @extschema@._parse_parent_table(p_parent);

    -- Проверка регистрации
    SELECT parent_table INTO v_dummy
    FROM @extschema@.part_config
    WHERE parent_table = p_parent;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Таблица % не зарегистрирована в part_config', p_parent
            USING ERRCODE = '42P01';  -- undefined_table
    END IF;

    -- Прямой count по DEFAULT-партиции (имя фиксировано конвенцией <table>_default)
    EXECUTE format('SELECT count(*) FROM %I.%I', v_schema, v_table || '_default')
        INTO v_cnt;

    RETURN v_cnt;
END;
$$;

COMMENT ON FUNCTION @extschema@.check_default(text) IS
    'Количество строк в DEFAULT-партиции зарегистрированной таблицы (диагностика буфера).';

-- ----------------------------------------------------------------------------
-- detach_partition(text, text) → void
-- Публичное ручное открепление одной партиции от родителя. Использует обычный
-- DETACH PARTITION (через _dispose_partition; короткая ACCESS EXCLUSIVE
-- блокировка, как в retention — операция сервисного окна). Конкурентный режим
-- (DETACH PARTITION CONCURRENTLY) сознательно НЕ поддерживается: он запрещён
-- Postgres из тела функции/процедуры и невозможен при наличии DEFAULT-партиции,
-- которую partman-lite всегда создаёт (см. change add-utils-show-check-detach,
-- design.md Decision 4).
-- DEFAULT-партиция защищена от открепления (она сохраняет роль буфера).
-- p_partition принимается как text; для сравнения/DDL берётся последний
-- компонент имени — можно передавать как с указанием схемы, так и без.
-- Все идентификаторы экранируются через format('%I').
-- ----------------------------------------------------------------------------
CREATE FUNCTION @extschema@.detach_partition(
    p_parent    text,
    p_partition text
)
RETURNS void
LANGUAGE plpgsql
AS $$
DECLARE
    v_schema    name;
    v_parent    name;
    v_dummy     text;
    v_part_name name;
    v_is_part   boolean;
BEGIN
    -- Проверка schema-qualified имени В ПЕРВУЮ ОЧЕРЕДЬ (см. show_partitions).
    SELECT * INTO v_schema, v_parent FROM @extschema@._parse_parent_table(p_parent);

    -- Проверка регистрации
    SELECT parent_table INTO v_dummy
    FROM @extschema@.part_config
    WHERE parent_table = p_parent;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Таблица % не зарегистрирована в part_config', p_parent
            USING ERRCODE = '42P01';  -- undefined_table
    END IF;

    -- Последний компонент p_partition (поддержка имени со схемой и без).
    v_part_name := split_part(p_partition, '.',
                              array_length(string_to_array(p_partition, '.'), 1));

    -- Защита DEFAULT: имя партиции, равное <table>_default, нельзя откреплять.
    IF v_part_name = (v_parent || '_default') THEN
        RAISE EXCEPTION 'DEFAULT-партиция не может быть откреплена: %', p_partition
            USING ERRCODE = '55000';  -- object_not_in_prerequisite_state
    END IF;

    -- Проверка, что p_partition — действительно партиция p_parent (по relname).
    SELECT EXISTS (
        SELECT 1
        FROM pg_inherits i
        JOIN pg_class c ON c.oid = i.inhrelid
        WHERE i.inhparent = p_parent::regclass
          AND c.relname = v_part_name
    ) INTO v_is_part;

    IF NOT v_is_part THEN
        RAISE EXCEPTION 'Партиция % не является партицией таблицы %', p_partition, p_parent
            USING ERRCODE = '42P01';  -- undefined_table
    END IF;

    -- Обычный DETACH — делегируем в существующий _dispose_partition (там
    -- format('%I') и ACCESS EXCLUSIVE на родителя, идентично retention).
    PERFORM @extschema@._dispose_partition(p_parent, v_part_name, 'detach');
END;
$$;

COMMENT ON FUNCTION @extschema@.detach_partition(text, text) IS
    'Ручное открепление партиции (обычный DETACH, как в retention). DEFAULT защищён. Конкурентный режим не поддерживается.';

