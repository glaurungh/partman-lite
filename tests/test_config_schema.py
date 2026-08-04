"""TDD этап 2: конфигурационная таблица part_config и хелперы валидации.

Красная фаза: эти тесты падают, пока не реализована схема part_config
и функции _parse_parent_table / _validate_interval.
"""
import pytest


# ─── part_config: структура ─────────────────────────────────────────────────


def _columns(cur, schema, table):
    """Вернуть {colname: data_type} для таблицы."""
    cur.execute(
        """
        SELECT column_name, data_type
        FROM information_schema.columns
        WHERE table_schema = %s AND table_name = %s
        """,
        (schema, table),
    )
    return dict(cur.fetchall())


@pytest.fixture
def ext(cur):
    cur.execute("CREATE EXTENSION IF NOT EXISTS partman_lite;")
    return cur


def test_part_config_exists(ext):
    cols = _columns(ext, "partman_lite", "part_config")
    assert cols, "таблица partman_lite.part_config должна существовать"


REQUIRED_COLUMNS = {
    "parent_table": "text",
    "control": "text",
    "partition_type": "text",
    "partition_interval": "text",
    "premake_future": "integer",
    "premake_past": "integer",
    "retention_mode": "text",
    "retention": "text",
    "int_start": "bigint",
    "datetime_string": "text",
    "template_table": "text",
    "automatic_maintenance": "boolean",
    "created_at": "timestamp with time zone",
}


@pytest.mark.parametrize("col,dtype", sorted(REQUIRED_COLUMNS.items()))
def test_part_config_has_column(ext, col, dtype):
    cols = _columns(ext, "partman_lite", "part_config")
    assert col in cols, f"колонка {col} отсутствует"
    assert cols[col] == dtype, f"колонка {col}: ожидался {dtype}, получилось {cols[col]}"


def test_parent_table_is_primary_key(ext):
    ext.execute(
        """
        SELECT a.attname
        FROM pg_index i
        JOIN pg_attribute a
          ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)
        WHERE i.indrelid = 'partman_lite.part_config'::regclass
          AND i.indisprimary
        """
    )
    pk_cols = [r[0] for r in ext.fetchall()]
    assert pk_cols == ["parent_table"]


def test_defaults(ext):
    """Дефолты ключевых колонок."""
    ext.execute(
        """
        SELECT column_name, column_default
        FROM information_schema.columns
        WHERE table_schema = 'partman_lite' AND table_name = 'part_config'
        """
    )
    defaults = dict(ext.fetchall())
    assert defaults["premake_future"] == "4"
    assert defaults["premake_past"] == "1"
    assert defaults["retention_mode"] == "'none'::text"
    assert defaults["automatic_maintenance"] == "true"


def test_sweep_default_column_does_not_exist(ext):
    """Колонка sweep_default удалена — переноса строк всегда включён."""
    ext.execute(
        """
        SELECT count(*)
        FROM information_schema.columns
        WHERE table_schema = 'partman_lite'
          AND table_name = 'part_config'
          AND column_name = 'sweep_default'
        """
    )
    assert ext.fetchone()[0] == 0


# ─── хелпер _parse_parent_table ──────────────────────────────────────────────


def test_parse_parent_table_schema_qualified(ext):
    ext.execute("SELECT * FROM partman_lite._parse_parent_table('public.events')")
    schema, name = ext.fetchone()
    assert (schema, name) == ("public", "events")


def test_parse_parent_table_other_schema(ext):
    ext.execute(
        "SELECT * FROM partman_lite._parse_parent_table('app.metrics_hourly')"
    )
    schema, name = ext.fetchone()
    assert (schema, name) == ("app", "metrics_hourly")


def test_parse_parent_table_rejects_unqualified(ext):
    """Без указания схемы — ошибка (требуем schema.table)."""
    with pytest.raises(Exception):
        ext.execute("SELECT partman_lite._parse_parent_table('events')")


def test_parse_parent_table_rejects_empty(ext):
    with pytest.raises(Exception):
        ext.execute("SELECT partman_lite._parse_parent_table('')")


# ─── хелпер _validate_interval ───────────────────────────────────────────────


def test_validate_interval_time_ok(ext):
    """Для type='range' валидны календарные интервалы."""
    for iv in ("1 day", "1 week", "1 month", "1 year", "1 hour"):
        ext.execute(
            "SELECT partman_lite._validate_interval(%s, 'range')", (iv,)
        )
        assert ext.fetchone() == (iv,)


def test_validate_interval_time_bad(ext):
    with pytest.raises(Exception):
        ext.execute(
            "SELECT partman_lite._validate_interval('not an interval', 'range')"
        )


def test_validate_interval_int_ok(ext):
    ext.execute("SELECT partman_lite._validate_interval('1000', 'int')")
    assert ext.fetchone() == ("1000",)


def test_validate_interval_int_must_be_positive(ext):
    with pytest.raises(Exception):
        ext.execute("SELECT partman_lite._validate_interval('0', 'int')")
    with pytest.raises(Exception):
        ext.execute("SELECT partman_lite._validate_interval('-5', 'int')")


def test_validate_interval_int_not_numeric(ext):
    with pytest.raises(Exception):
        ext.execute("SELECT partman_lite._validate_interval('abc', 'int')")
