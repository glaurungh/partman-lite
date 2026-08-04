"""TDD этап 6: run_maintenance (обслуживание одной и всех таблиц).

Каждый Scenario из specs/partitioning/spec.md (change add-maintenance-and-retention)
→ отдельный тест-кейс. Группы 10–13: обслуживание одной таблицы и обход всех.
"""
import pytest


# ─── Фикстуры ──────────────────────────────────────────────────────────────────


@pytest.fixture
def ext(cur):
    """Установить расширение."""
    cur.execute("CREATE EXTENSION IF NOT EXISTS partman_lite;")
    return cur


@pytest.fixture
def events(ext):
    """Зарегистрированная range-таблица public.events.

    create_parent с premake 0/0 создаёт DEFAULT + одну текущую партицию; мы
    снимаем стартовую партицию окна, оставляя ТОЛЬКО DEFAULT — чистый лист
    (window_count == 0) для тестов обслуживания. Cleanup — CASCADE.
    """
    _drop(ext, "public.events")
    ext.execute(
        """
        CREATE TABLE public.events (
            id         serial,
            created_at timestamptz NOT NULL,
            data       text
        ) PARTITION BY RANGE (created_at)
        """
    )
    ext.execute(
        "SELECT partman_lite.create_parent("
        "'public.events','created_at','range','1 month',0,0)"
    )
    _strip_window(ext, "public.events")
    yield ext
    _drop(ext, "public.events")


@pytest.fixture
def two_tables(ext):
    """Две зарегистрированные range-таблицы events_a, events_b (только DEFAULT).

    Cleanup — CASCADE и очистка part_config для обеих.
    """
    for t in ("public.events_a", "public.events_b"):
        _drop(ext, t)
    for t in ("events_a", "events_b"):
        ext.execute(
            f"""
            CREATE TABLE public.{t} (
                id         serial,
                created_at timestamptz NOT NULL,
                data       text
            ) PARTITION BY RANGE (created_at)
            """
        )
        ext.execute(
            f"SELECT partman_lite.create_parent("
            f"'public.{t}','created_at','range','1 month',0,0)"
        )
        _strip_window(ext, f"public.{t}")
    yield ext
    for t in ("public.events_a", "public.events_b"):
        _drop(ext, t)


def _drop(cur, parent):
    tbl = parent.split(".")[-1]
    cur.execute(f"DROP TABLE IF EXISTS public.{tbl} CASCADE")
    cur.execute(
        "DELETE FROM partman_lite.part_config WHERE parent_table = %s", (parent,)
    )


def _strip_window(cur, parent):
    """Снять все партиции окна (detached + drop), оставив только DEFAULT."""
    tbl = parent.split(".")[-1]
    cur.execute(
        """
        SELECT c.relname
        FROM pg_inherits i
        JOIN pg_class c ON c.oid = i.inhrelid
        WHERE i.inhparent = %s::regclass
          AND c.relname <> %s
        """,
        (parent, f"{tbl}_default"),
    )
    for (relname,) in cur.fetchall():
        cur.execute(f"ALTER TABLE {parent} DETACH PARTITION public.{relname}")
        cur.execute(f"DROP TABLE public.{relname}")


# ─── Хелперы ───────────────────────────────────────────────────────────────────


def _child_names(cur, parent):
    cur.execute(
        """
        SELECT c.relname
        FROM pg_inherits i
        JOIN pg_class c ON c.oid = i.inhrelid
        WHERE i.inhparent = %s::regclass
        ORDER BY c.relname
        """,
        (parent,),
    )
    return [r[0] for r in cur.fetchall()]


def _window_count(cur, parent):
    names = _child_names(cur, parent)
    default = f"{parent.split('.')[-1]}_default"
    return len([n for n in names if n != default])


def _set_premake(cur, parent, future, past):
    cur.execute(
        """
        UPDATE partman_lite.part_config
        SET premake_future = %s, premake_past = %s
        WHERE parent_table = %s
        """,
        (future, past, parent),
    )


def _set_retention(cur, parent, mode, retention=None):
    cur.execute(
        """
        UPDATE partman_lite.part_config
        SET retention_mode = %s, retention = %s
        WHERE parent_table = %s
        """,
        (mode, retention, parent),
    )


def _create_partition(cur, parent, start, end):
    cur.execute(
        "SELECT partman_lite.create_partition(%s, %s::timestamptz, %s::timestamptz)",
        (parent, start, end),
    )


def _set_automatic(cur, parent, flag):
    cur.execute(
        """
        UPDATE partman_lite.part_config
        SET automatic_maintenance = %s
        WHERE parent_table = %s
        """,
        (flag, parent),
    )


# ─── 10. Обслуживание одной таблицы — красная фаза ─────────────────────────────


def test_run_maintenance_single_builds_window(events):
    """10.1: run_maintenance('public.events') достраивает окно (premake 2/1 → 4)."""
    _set_premake(events, "public.events", 2, 1)
    assert _window_count(events, "public.events") == 0  # только DEFAULT
    events.execute("SELECT partman_lite.run_maintenance('public.events')")
    assert _window_count(events, "public.events") == 4  # 2 + 1 + 1


def test_run_maintenance_single_unregistered_raises(ext):
    """10.2: незарегистрированная таблица → ошибка."""
    ext.execute("DROP TABLE IF EXISTS public.unreg_maint CASCADE")
    ext.execute(
        """
        CREATE TABLE public.unreg_maint (id int, created_at timestamptz NOT NULL)
        PARTITION BY RANGE (created_at)
        """
    )
    try:
        with pytest.raises(Exception):
            ext.execute("SELECT partman_lite.run_maintenance('public.unreg_maint')")
    finally:
        ext.execute("DROP TABLE IF EXISTS public.unreg_maint CASCADE")


def test_run_maintenance_single_unqualified_raises(ext):
    """10.3: имя без схемы → ошибка."""
    with pytest.raises(Exception):
        ext.execute("SELECT partman_lite.run_maintenance('events')")


def test_run_maintenance_single_premake_then_retention(events):
    """10.4: окно достроено И устаревшая партиция удалена (порядок premake → retention).

    retention drop + далёкое прошлое → устаревшая партиция удаляется; при этом
    окно достроено (появляются новые партиции будущего).
    """
    # Старая партиция, гарантированно старше cutoff = якорь − 3 месяца
    _create_partition(events, "public.events", "2000-01-01", "2000-02-01")
    _set_premake(events, "public.events", 2, 1)
    _set_retention(events, "public.events", "drop", "3 months")
    events.execute("SELECT partman_lite.run_maintenance('public.events')")
    names = _child_names(events, "public.events")
    assert "events_2000_01_01" not in names  # выбыла
    # Окно достроено: 4 партиции (premake 2/1) + DEFAULT
    assert _window_count(events, "public.events") == 4


# ─── 12. Обход всех таблиц — красная фаза ──────────────────────────────────────


def test_run_maintenance_all_builds_both_windows(two_tables):
    """12.1: run_maintenance(NULL) с двумя automatic-таблицами → окно у обеих."""
    _set_premake(two_tables, "public.events_a", 2, 1)
    _set_premake(two_tables, "public.events_b", 2, 1)
    two_tables.execute("SELECT partman_lite.run_maintenance(NULL)")
    assert _window_count(two_tables, "public.events_a") == 4
    assert _window_count(two_tables, "public.events_b") == 4


def test_run_maintenance_all_skips_automatic_false(two_tables):
    """12.2: таблица с automatic_maintenance=false пропускается."""
    _set_premake(two_tables, "public.events_a", 2, 1)
    _set_premake(two_tables, "public.events_b", 2, 1)
    _set_automatic(two_tables, "public.events_b", False)
    two_tables.execute("SELECT partman_lite.run_maintenance()")
    assert _window_count(two_tables, "public.events_a") == 4  # обслужена
    assert _window_count(two_tables, "public.events_b") == 0  # пропущена


def test_run_maintenance_all_noop_when_none_automatic(ext):
    """12.3: нет таблиц с automatic_maintenance=true → no-op без ошибок."""
    _drop(ext, "public.events_solo")
    ext.execute(
        """
        CREATE TABLE public.events_solo (
            id serial, created_at timestamptz NOT NULL, data text
        ) PARTITION BY RANGE (created_at)
        """
    )
    ext.execute(
        "SELECT partman_lite.create_parent("
        "'public.events_solo','created_at','range','1 month',0,0)"
    )
    _strip_window(ext, "public.events_solo")
    _set_automatic(ext, "public.events_solo", False)
    try:
        ext.execute("SELECT partman_lite.run_maintenance()")
        # no-op: ни одной ошибки, партиций не прибавилось
        assert _window_count(ext, "public.events_solo") == 0
    finally:
        _drop(ext, "public.events_solo")


def test_run_maintenance_all_aborts_on_error(two_tables):
    """12.4: ошибка обслуживания одной таблицы прерывает обход.

    Помещаем в DEFAULT events_a строку, попадающую в диапазон одной из будущих
    партиций окна (якорь + 2 месяца) → ATTACH-конфликт при premake прерывает обход.
    """
    _set_premake(two_tables, "public.events_a", 2, 1)
    _set_premake(two_tables, "public.events_b", 2, 1)
    # Значение в диапазоне партиции окна «якорь + 2 месяца» (premake_future=2):
    # ATTACH для неё упадёт на конфликтующей строке в DEFAULT.
    two_tables.execute(
        """
        INSERT INTO public.events_a (created_at, data)
        SELECT partman_lite._get_time_anchor('1 month'::interval)
               + interval '2 months' + interval '15 days',
               'conflict'
        """
    )
    with pytest.raises(Exception):
        two_tables.execute("SELECT partman_lite.run_maintenance(NULL)")
