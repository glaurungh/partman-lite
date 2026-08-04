"""TDD этап 8: утилиты show_partitions / check_default / detach_partition.

Каждый Scenario из specs/partitioning/spec.md (change add-utils-show-check-detach)
→ отдельный тест-кейс. Группы:
  2 — show_partitions (красная фаза),  3 — реализация
  4 — check_default   (красная фаза),  5 — реализация
  6 — detach_partition обычный (красная), 7 — реализация
  8 — detach_partition конкурентный (красная), 9 — реализация
"""
import psycopg
import pytest


# ─── Фикстуры ──────────────────────────────────────────────────────────────────


@pytest.fixture
def ext(cur):
    """Установить расширение."""
    cur.execute("CREATE EXTENSION IF NOT EXISTS partman_lite;")
    return cur


@pytest.fixture
def events(ext):
    """Зарегистрированная range-таблица public.events (premake 0/0 → DEFAULT + 1 текущая).

    Используется для негативных тестов (DEFAULT-открепление, ошибки входа).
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
    yield ext
    _drop(ext, "public.events")


@pytest.fixture
def events_with_window(ext):
    """Зарегистрированная range-таблица public.events с окном premake 2/1.

    create_parent создаёт DEFAULT + 4 партиции окна (2 будущих + текущая + 1 прошлая).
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
        "'public.events','created_at','range','1 month',2,1)"
    )
    yield ext
    _drop(ext, "public.events")


@pytest.fixture
def events_int(ext):
    """Зарегистрированная int-таблица public.events_int (premake 0/0 → DEFAULT + 1)."""
    _drop(ext, "public.events_int")
    ext.execute(
        """
        CREATE TABLE public.events_int (
            id      serial,
            user_id bigint NOT NULL,
            data    text
        ) PARTITION BY RANGE (user_id)
        """
    )
    ext.execute(
        "SELECT partman_lite.create_parent("
        "'public.events_int','user_id','int','1000',0,0)"
    )
    yield ext
    _drop(ext, "public.events_int")


# ─── Внутренние хелперы фикстур ────────────────────────────────────────────────


def _drop(cur, parent):
    """Универсальный teardown: DROP TABLE CASCADE + очистка part_config."""
    tbl = parent.split(".")[-1]
    cur.execute(f"DROP TABLE IF EXISTS public.{tbl} CASCADE")
    cur.execute(
        "DELETE FROM partman_lite.part_config WHERE parent_table = %s", (parent,)
    )


# ─── Хелперы тестов ───────────────────────────────────────────────────────────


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


def _is_partition(cur, parent, child):
    cur.execute(
        """
        SELECT EXISTS (
            SELECT 1 FROM pg_inherits i
            JOIN pg_class c ON c.oid = i.inhrelid
            WHERE i.inhparent = %s::regclass AND c.relname = %s
        )
        """,
        (parent, child),
    )
    return cur.fetchone()[0]


def _table_exists(cur, schema, table):
    cur.execute(
        """
        SELECT EXISTS (
            SELECT 1 FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE c.relname = %s AND n.nspname = %s
        )
        """,
        (table, schema),
    )
    return cur.fetchone()[0]


def _default_exists(cur, parent):
    """Существует ли DEFAULT-партиция и остаётся ли она DEFAULT-партицией родителя."""
    cur.execute(
        """
        SELECT COALESCE(pg_get_expr(c.relpartbound, c.oid), '') LIKE 'DEFAULT'
        FROM pg_inherits i
        JOIN pg_class c ON c.oid = i.inhrelid
        WHERE i.inhparent = %s::regclass
          AND c.relname = (%s::text || '_default')
        """,
        (parent, parent.split(".")[-1]),
    )
    row = cur.fetchone()
    return bool(row and row[0])


def _create_partition(cur, parent, start, end):
    cur.execute(
        "SELECT partman_lite.create_partition(%s, %s::timestamptz, %s::timestamptz)",
        (parent, start, end),
    )


def _create_int_partition(cur, parent, start, end):
    cur.execute(
        "SELECT partman_lite.create_partition(%s, %s::bigint, %s::bigint)",
        (parent, start, end),
    )


# ─── 2. show_partitions — красная фаза ─────────────────────────────────────────


def test_show_partitions_range_window_and_default(events_with_window):
    """2.1: range — все партиции окна + DEFAULT; границы окна непустые, DEFAULT NULL."""
    events_with_window.execute(
        "SELECT part_name, range_start, range_end, is_default "
        "FROM partman_lite.show_partitions('public.events') ORDER BY part_name"
    )
    rows = events_with_window.fetchall()
    # DEFAULT + окно (2 будущих + текущая + 1 прошлая = 4) → 5 строк
    names = [r[0] for r in rows]
    assert "events_default" in names
    assert len(rows) == 5

    by_name = {r[0]: r for r in rows}
    # DEFAULT: границы NULL, is_default = true
    d = by_name["events_default"]
    assert d[1] is None and d[2] is None and d[3] is True
    # Все партиции окна: границы непустые, is_default = false
    for name, rstart, rend, isdef in rows:
        if name == "events_default":
            continue
        assert rstart is not None, f"{name}: range_start пуст"
        assert rend is not None, f"{name}: range_end пуст"
        assert isdef is False, f"{name}: is_default должно быть false"


def test_show_partitions_int_bounds(events_int):
    """2.2: int — партиция [3000,4000) даёт range_start='3000', range_end='4000'."""
    _create_int_partition(events_int, "public.events_int", 3000, 4000)
    events_int.execute(
        "SELECT part_name, range_start, range_end, is_default "
        "FROM partman_lite.show_partitions('public.events_int') ORDER BY part_name"
    )
    by_name = {r[0]: r for r in events_int.fetchall()}
    assert "events_int_3000" in by_name
    name, rstart, rend, isdef = by_name["events_int_3000"]
    assert rstart == "3000"
    assert rend == "4000"
    assert isdef is False
    # DEFAULT присутствует с NULL-границами
    d = by_name["events_int_default"]
    assert d[1] is None and d[2] is None and d[3] is True


def test_show_partitions_unregistered_raises(events):
    """2.3: незарегистрированная таблица → ошибка о незарегистрированности."""
    with pytest.raises(psycopg.errors.Error) as ei:
        events.execute("SELECT * FROM partman_lite.show_partitions('public.nope')")
    assert ei.value.sqlstate == "42P01"
    assert "не зарегистрирован" in ei.value.diag.message_primary.lower()


def test_show_partitions_unqualified_name_raises(events):
    """2.4: имя без схемы → ошибка с требованием schema.table."""
    with pytest.raises(psycopg.errors.Error) as ei:
        events.execute("SELECT * FROM partman_lite.show_partitions('events')")
    assert ei.value.sqlstate == "22023"


# ─── 4. check_default — красная фаза ───────────────────────────────────────────


def test_check_default_empty_returns_zero(events_with_window):
    """4.1: пустой DEFAULT-буфер → 0."""
    events_with_window.execute(
        "SELECT partman_lite.check_default('public.events')"
    )
    assert events_with_window.fetchone()[0] == 0


def test_check_default_counts_strays_range(events_with_window):
    """4.2: 3 строки вне окна в DEFAULT → 3."""
    events_with_window.execute(
        "INSERT INTO public.events (created_at, data) VALUES "
        "('2000-01-15','a'),('2000-02-15','b'),('2000-03-15','c')"
    )
    events_with_window.execute(
        "SELECT partman_lite.check_default('public.events')"
    )
    assert events_with_window.fetchone()[0] == 3


def test_check_default_int_counts_only_outside_window(events_int):
    """4.3: int — строки в созданных партициях не учитываются, вне их — учитываются.

    После create_parent(0,0) существует [0,1000) (вокруг якоря 0 для пустой
    таблицы) + DEFAULT. Создаём ещё [3000,4000). Вставляем:
      - 3500 → уходит в [3000,4000) (не DEFAULT);
      - 12   → уходит в [0,1000) (не DEFAULT);
      - 2000 → вне любых созданных партиций → DEFAULT (стрэй).
    check_default должен вернуть 1 (только строка вне окна).
    """
    _create_int_partition(events_int, "public.events_int", 3000, 4000)
    events_int.execute(
        "INSERT INTO public.events_int (user_id, data) VALUES "
        "(3500,'in-new'),(12,'in-anchor'),(2000,'stray')"
    )
    events_int.execute(
        "SELECT partman_lite.check_default('public.events_int')"
    )
    assert events_int.fetchone()[0] == 1


def test_check_default_does_not_modify_buffer(events_with_window):
    """4.4: check_default не модифицирует DEFAULT — счётчик и строки те же; DEFAULT сохранён."""
    events_with_window.execute(
        "INSERT INTO public.events (created_at, data) VALUES "
        "('2000-01-15','a'),('2000-02-15','b')"
    )
    events_with_window.execute(
        "SELECT partman_lite.check_default('public.events')"
    )
    assert events_with_window.fetchone()[0] == 2
    # Снова — те же 2
    events_with_window.execute(
        "SELECT partman_lite.check_default('public.events')"
    )
    assert events_with_window.fetchone()[0] == 2
    # Строки физически на месте
    events_with_window.execute(
        "SELECT count(*) FROM public.events_default"
    )
    assert events_with_window.fetchone()[0] == 2
    # DEFAULT остаётся DEFAULT-партицией
    assert _default_exists(events_with_window, "public.events")


def test_check_default_unregistered_raises(events):
    """4.5: незарегистрированная таблица → ошибка."""
    with pytest.raises(psycopg.errors.Error) as ei:
        events.execute("SELECT partman_lite.check_default('public.nope')")
    assert ei.value.sqlstate == "42P01"
    assert "не зарегистрирован" in ei.value.diag.message_primary.lower()


def test_check_default_unqualified_name_raises(events):
    """4.6: имя без схемы → ошибка."""
    with pytest.raises(psycopg.errors.Error) as ei:
        events.execute("SELECT partman_lite.check_default('events')")
    assert ei.value.sqlstate == "22023"


# ─── 6. detach_partition (обычный путь) — красная фаза ─────────────────────────


def test_detach_partition_range_preserves_table_and_data(events_with_window):
    """6.1: range, обычный — партиция откреплена, таблица и данные сохранены."""
    _create_partition(events_with_window, "public.events", "2000-01-01", "2000-02-01")
    events_with_window.execute(
        "INSERT INTO public.events (created_at, data) VALUES ('2000-01-15','keep')"
    )
    events_with_window.execute("SELECT count(*) FROM public.events_2000_01_01")
    before = events_with_window.fetchone()[0]
    assert before == 1

    events_with_window.execute(
        "SELECT partman_lite.detach_partition("
        "'public.events','events_2000_01_01')"
    )
    assert not _is_partition(events_with_window, "public.events", "events_2000_01_01")
    assert _table_exists(events_with_window, "public", "events_2000_01_01")
    events_with_window.execute("SELECT count(*) FROM public.events_2000_01_01")
    assert events_with_window.fetchone()[0] == 1


def test_detach_partition_int(events_int):
    """6.2: int, обычный — int-партиция откреплена, таблица сохранена."""
    _create_int_partition(events_int, "public.events_int", 3000, 4000)
    events_int.execute(
        "INSERT INTO public.events_int (user_id, data) VALUES (3500,'keep')"
    )
    events_int.execute(
        "SELECT partman_lite.detach_partition("
        "'public.events_int','events_int_3000')"
    )
    assert not _is_partition(events_int, "public.events_int", "events_int_3000")
    assert _table_exists(events_int, "public", "events_int_3000")
    events_int.execute("SELECT count(*) FROM public.events_int_3000")
    assert events_int.fetchone()[0] == 1


def test_detach_partition_default_rejected(events):
    """6.3: открепление DEFAULT → ошибка; DEFAULT сохранён."""
    with pytest.raises(psycopg.errors.Error) as ei:
        events.execute(
            "SELECT partman_lite.detach_partition("
            "'public.events','events_default')"
        )
    assert ei.value.sqlstate == "55000"
    assert _default_exists(events, "public.events")


def test_detach_partition_nonexistent_rejected(events):
    """6.4: несуществующая партиция → ошибка, что не является партицией родителя."""
    with pytest.raises(psycopg.errors.Error) as ei:
        events.execute(
            "SELECT partman_lite.detach_partition("
            "'public.events','events_no_such')"
        )
    assert ei.value.sqlstate == "42P01"


def test_detach_partition_unregistered_raises(events):
    """6.5: незарегистрированная таблица → ошибка о незарегистрированности."""
    with pytest.raises(psycopg.errors.Error) as ei:
        events.execute(
            "SELECT partman_lite.detach_partition("
            "'public.nope','whatever')"
        )
    assert ei.value.sqlstate == "42P01"
    assert "не зарегистрирован" in ei.value.diag.message_primary.lower()


def test_detach_partition_unqualified_name_raises(events):
    """6.6: имя без схемы → ошибка."""
    with pytest.raises(psycopg.errors.Error) as ei:
        events.execute(
            "SELECT partman_lite.detach_partition('events','whatever')"
        )
    assert ei.value.sqlstate == "22023"
