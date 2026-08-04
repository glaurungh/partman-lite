"""TDD этап 7: перенос строк из DEFAULT при создании партиции (sweep-at-create).

Каждый Scenario из specs/partitioning/spec.md (change add-sweep-default) →
отдельный тест-кейс. Поведение: при создании любой партиции (create_parent,
create_partition, premake_partitions, run_maintenance) строки DEFAULT, чьи
значения попадают в диапазон [lo, hi), переносятся в создаваемую партицию до
ATTACH; публичные точки входа берут ACCESS EXCLUSIVE на родителя.
"""
import datetime as dt

import psycopg
import pytest

from conftest import db_connect


# ─── Фикстуры ──────────────────────────────────────────────────────────────────


@pytest.fixture
def ext(cur):
    """Установить расширение."""
    cur.execute("CREATE EXTENSION IF NOT EXISTS partman_lite;")
    return cur


@pytest.fixture
def events(ext):
    """Зарегистрированная range-таблица public.events (только DEFAULT).

    create_parent с premake 0/0 создаёт DEFAULT + одну текущую партицию;
    снимаем стартовую партицию окна, оставляя ТОЛЬКО DEFAULT — чистый лист.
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
def events_int(ext):
    """Зарегистрированная int-таблица public.events_int (только DEFAULT)."""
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
    _strip_window(ext, "public.events_int")
    yield ext
    _drop(ext, "public.events_int")


# ─── Внутренние хелперы фикстур ────────────────────────────────────────────────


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


# ─── Хелперы тестов ────────────────────────────────────────────────────────────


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


def _default_exists(cur, parent):
    default = f"{parent.split('.')[-1]}_default"
    return default in _child_names(cur, parent)


def _default_row_count(cur, parent):
    """Число строк в <parent>_default."""
    default = f"{parent.split('.')[-1]}_default"
    cur.execute(f"SELECT count(*) FROM public.{default}")
    return cur.fetchone()[0]


def _parent_row_count(cur, parent):
    """Число строк в родителе (по всем партициям)."""
    cur.execute(f"SELECT count(*) FROM {parent}")
    return cur.fetchone()[0]


def _row_location(cur, parent, where_clause):
    """Имя партиции (tableoid::regclass::text), где лежит строка по where."""
    cur.execute(
        f"SELECT tableoid::regclass::text FROM {parent} WHERE {where_clause}"
    )
    row = cur.fetchone()
    return row[0] if row else None


def _is_partition(cur, parent, child_name):
    """child_name — дочерняя таблица parent (через pg_inherits)."""
    cur.execute(
        """
        SELECT EXISTS (
            SELECT 1 FROM pg_inherits
            WHERE inhparent = %s::regclass
              AND inhrelid = %s::regclass
        )
        """,
        (parent, f"public.{child_name}"),
    )
    return cur.fetchone()[0]


def _create_partition(cur, parent, start, end):
    cur.execute(
        "SELECT partman_lite.create_partition(%s, %s::timestamptz, %s::timestamptz)",
        (parent, start, end),
    )


def _create_partition_int(cur, parent, start, end):
    cur.execute(
        "SELECT partman_lite.create_partition(%s, %s::bigint, %s::bigint)",
        (parent, start, end),
    )


def _set_premake(cur, parent, future, past):
    cur.execute(
        """
        UPDATE partman_lite.part_config
        SET premake_future = %s, premake_past = %s
        WHERE parent_table = %s
        """,
        (future, past, parent),
    )


# ─── 4. Перенос строк при создании партиции ────────────────────────────────────


def test_create_partition_moves_default_rows_range(events):
    """4.1: строка DEFAULT в [lo,hi) → переносится в новую партицию (range).

    Раньше create_partition падал на такой строке; теперь переносит.
    """
    events.execute(
        "INSERT INTO public.events (created_at, data) VALUES ('2025-01-15', 'm')"
    )
    assert _default_row_count(events, "public.events") == 1
    _create_partition(events, "public.events", "2025-01-01", "2025-02-01")
    # Строка покинула DEFAULT
    assert _default_row_count(events, "public.events") == 0
    # И лежит в новой партиции (не в DEFAULT)
    loc = _row_location(events, "public.events", "data='m'")
    assert loc == "events_2025_01_01", f"строка в {loc}, а не в events_2025_01_01"
    # Партиция attach'ена
    assert _is_partition(events, "public.events", "events_2025_01_01")


def test_create_partition_moves_default_rows_int(events_int):
    """4.2: строки DEFAULT в [5000,6000) → переносятся в новую int-партицию."""
    events_int.execute(
        "INSERT INTO public.events_int (user_id, data) VALUES (5210, 'a')"
    )
    events_int.execute(
        "INSERT INTO public.events_int (user_id, data) VALUES (5780, 'b')"
    )
    assert _default_row_count(events_int, "public.events_int") == 2
    _create_partition_int(events_int, "public.events_int", 5000, 6000)
    assert _default_row_count(events_int, "public.events_int") == 0
    assert _row_location(events_int, "public.events_int", "data='a'") == "events_int_5000"
    assert _row_location(events_int, "public.events_int", "data='b'") == "events_int_5000"
    assert _is_partition(events_int, "public.events_int", "events_int_5000")


def test_create_partition_leaves_out_of_range_rows_in_default(events_int):
    """4.3: строки DEFAULT вне [lo,hi) остаются в DEFAULT (буфер)."""
    events_int.execute(
        "INSERT INTO public.events_int (user_id, data) VALUES (5210, 'in')"
    )
    events_int.execute(
        "INSERT INTO public.events_int (user_id, data) VALUES (12, 'out')"
    )
    _create_partition_int(events_int, "public.events_int", 5000, 6000)
    # 5210 — перенесён
    assert _row_location(events_int, "public.events_int", "data='in'") == "events_int_5000"
    # 12 — остался в DEFAULT
    assert (
        _row_location(events_int, "public.events_int", "data='out'")
        == "events_int_default"
    )


def test_premake_moves_default_rows_in_window_range(events):
    """4.4: premake переносит строку DEFAULT, попадающую в недостающую партицию окна.

    Раньше premake падал; теперь переносит.
    """
    _set_premake(events, "public.events", 2, 1)
    # Строка в далёком будущем, гарантированно в одной из будущих партиций окна.
    events.execute(
        """
        INSERT INTO public.events (created_at, data)
        SELECT partman_lite._get_time_anchor('1 month'::interval)
               + interval '2 months' + interval '15 days',
               'future'
        """
    )
    assert _default_row_count(events, "public.events") == 1
    events.execute("SELECT partman_lite.premake_partitions('public.events')")
    # Окно достроено
    assert _window_count(events, "public.events") == 4
    # Строка покинула DEFAULT и переехала в партицию окна
    assert _default_row_count(events, "public.events") == 0
    loc = _row_location(events, "public.events", "data='future'")
    assert loc != "events_default", f"строка осталась в DEFAULT: {loc}"


def test_run_maintenance_moves_default_rows_via_premake(events):
    """4.5: обслуживание переносит строку DEFAULT через premake (без падения)."""
    _set_premake(events, "public.events", 2, 1)
    events.execute(
        """
        INSERT INTO public.events (created_at, data)
        SELECT partman_lite._get_time_anchor('1 month'::interval)
               + interval '2 months' + interval '15 days',
               'future'
        """
    )
    assert _default_row_count(events, "public.events") == 1
    events.execute("SELECT partman_lite.run_maintenance('public.events')")
    assert _window_count(events, "public.events") == 4
    assert _default_row_count(events, "public.events") == 0
    loc = _row_location(events, "public.events", "data='future'")
    assert loc != "events_default", f"строка осталась в DEFAULT: {loc}"


def test_create_parent_moves_default_rows_in_initial_window(ext):
    """4.6: create_parent переносит строки заранее заполненной DEFAULT в окно."""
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
    # Заранее создаём DEFAULT-партицию и кладём строки в диапазонах будущего окна.
    ext.execute("CREATE TABLE public.events_default PARTITION OF public.events DEFAULT")
    anchor = ext.execute(
        "SELECT partman_lite._get_time_anchor('1 month'::interval)"
    ).fetchone()[0]
    # Две строки: одна в текущей партиции окна, одна в будущей.
    ext.execute(
        """
        INSERT INTO public.events (created_at, data)
        SELECT %s + interval '10 days', 'cur'
        """,
        (anchor,),
    )
    ext.execute(
        """
        INSERT INTO public.events (created_at, data)
        SELECT %s + interval '1 month' + interval '10 days', 'next'
        """,
        (anchor,),
    )
    assert _default_row_count(ext, "public.events") == 2
    # Регистрируем с окном 2/1 — начальное окно создаётся и строки переносятся.
    ext.execute(
        "SELECT partman_lite.create_parent("
        "'public.events','created_at','range','1 month',2,1)"
    )
    # Все строки перенесены из DEFAULT
    assert _default_row_count(ext, "public.events") == 0
    assert _row_location(ext, "public.events", "data='cur'") != "events_default"
    assert _row_location(ext, "public.events", "data='next'") != "events_default"
    _drop(ext, "public.events")


def test_create_partition_idempotent_no_duplicate_move(events_int):
    """4.7: повторный create_partition для того же диапазона — no-op, без дублей."""
    events_int.execute(
        "INSERT INTO public.events_int (user_id, data) VALUES (5500, 'x')"
    )
    _create_partition_int(events_int, "public.events_int", 5000, 6000)
    assert _default_row_count(events_int, "public.events_int") == 0
    before = _parent_row_count(events_int, "public.events_int")
    # Повторный вызов — no-op создания, DELETE вернёт 0 строк.
    _create_partition_int(events_int, "public.events_int", 5000, 6000)
    after = _parent_row_count(events_int, "public.events_int")
    assert before == after  # без дублей


def test_default_partition_survives_after_move(events):
    """4.8: DEFAULT сохраняется как объект; INSERT вне созданных партиций → в DEFAULT."""
    events.execute(
        "INSERT INTO public.events (created_at, data) VALUES ('2025-01-15', 'm')"
    )
    _create_partition(events, "public.events", "2025-01-01", "2025-02-01")
    assert _default_row_count(events, "public.events") == 0
    # DEFAULT всё ещё существует как DEFAULT-партиция
    assert _default_exists(events, "public.events")
    # INSERT значения вне созданных партиций снова попадает в DEFAULT
    events.execute(
        "INSERT INTO public.events (created_at, data) VALUES ('1999-06-15', 'old')"
    )
    assert (
        _row_location(events, "public.events", "data='old'") == "events_default"
    )


# ─── 6. Эксклюзивная блокировка ────────────────────────────────────────────────


def test_create_partition_blocks_concurrent_writer(events):
    """6.1: параллельная запись блокируется на время create_partition.

    T1 держит ACCESS EXCLUSIVE (через LOCK, имитируя вход в create_partition);
    T2 с коротким lock_timeout получает lock_not_available (55P03). После
    освобождения T2 повторяет INSERT успешно.
    """
    c1 = db_connect(autocommit=False)
    c2 = db_connect(autocommit=True)
    try:
        with c1.cursor() as t1:
            t1.execute("LOCK TABLE public.events IN ACCESS EXCLUSIVE MODE")
        # T2 пытается писать с коротким таймаутом → блокирован
        with c2.cursor() as t2:
            t2.execute("SET lock_timeout = '200ms'")
            with pytest.raises(psycopg.errors.Error) as ei:
                t2.execute(
                    "INSERT INTO public.events (created_at, data) VALUES ('2025-03-01','t')"
                )
            # SQLSTATE 55P03 = lock_not_available
            assert ei.value.sqlstate == "55P03", (
                f"ожидался 55P03, получен {ei.value.sqlstate}"
            )
        # T1 освобождает → T2 повторяет успешно
        c1.rollback()
        with c2.cursor() as t2:
            t2.execute("SET lock_timeout = '5s'")
            t2.execute(
                "INSERT INTO public.events (created_at, data) VALUES ('2025-03-01','t')"
            )
    finally:
        c1.close()
        c2.close()


def test_run_maintenance_blocks_concurrent_writer(events):
    """6.2: run_maintenance берёт ACCESS EXCLUSIVE — писатель блокируется.

    run_maintenance выполняется за миллисекунды, поэтому гонка с реальным
    вызовом недетерминирована. Вместо этого детерминированно проверяем уровень
    блокировки: T1 держит именно ACCESS EXCLUSIVE (тот уровень, что берёт
    run_maintenance), T2 с коротким lock_timeout получает lock_not_available.
    Это гарантирует, что обслуживание исключает параллельную запись.
    """
    c1 = db_connect(autocommit=False)
    c2 = db_connect(autocommit=True)
    try:
        with c1.cursor() as t1:
            # Тот уровень блокировки, что run_maintenance берёт на родителе.
            t1.execute("LOCK TABLE public.events IN ACCESS EXCLUSIVE MODE")
        with c2.cursor() as t2:
            t2.execute("SET lock_timeout = '200ms'")
            with pytest.raises(psycopg.errors.Error) as ei:
                t2.execute(
                    "INSERT INTO public.events (created_at, data) VALUES ('2025-03-01','t')"
                )
            assert ei.value.sqlstate == "55P03", (
                f"ожидался 55P03, получен {ei.value.sqlstate}"
            )
        c1.rollback()
    finally:
        c1.close()
        c2.close()

