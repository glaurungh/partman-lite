"""TDD этап 4: create_partition() и premake_partitions().

Красная фаза: эти тесты падают, пока не реализованы публичные функции
create_partition и premake_partitions. Каждый Scenario из
specs/partitioning/spec.md (change add-premake-and-create-partition) →
отдельный тест-кейс.
"""
import datetime as dt

import pytest


# ─── Фикстуры ──────────────────────────────────────────────────────────────────


@pytest.fixture
def ext(cur):
    """Установить расширение."""
    cur.execute("CREATE EXTENSION IF NOT EXISTS partman_lite;")
    return cur


@pytest.fixture
def events(ext):
    """Свежая ЗАРЕГИСТРИРОВАННАЯ таблица public.events.

    Создаёт PARTITION BY RANGE (created_at), регистрирует через create_parent
    (что создаёт DEFAULT-партицию и стартовое окно), затем СНИМАЕТ партиции
    окна, оставляя только DEFAULT — чистый лист для тестов дозаполнения/явного
    создания. Cleanup — CASCADE + очистка part_config.
    """
    ext.execute("DROP TABLE IF EXISTS public.events CASCADE")
    ext.execute(
        "DELETE FROM partman_lite.part_config WHERE parent_table = 'public.events'"
    )
    ext.execute(
        """
        CREATE TABLE public.events (
            id         serial,
            created_at timestamptz NOT NULL,
            data       text
        ) PARTITION BY RANGE (created_at)
        """
    )
    # Регистрируем с минимальным окном, чтобы получить DEFAULT-партицию.
    ext.execute(
        "SELECT partman_lite.create_parent("
        "'public.events','created_at','range','1 month',0,0)"
    )
    # Снимаем стартовое окно (detached + drop), DEFAULT-партицию оставляем.
    # create_parent с premake_future=0,premake_past=0 создаёт ровно одну
    # текущую партицию — снимаем её, чтобы получить «только DEFAULT».
    ext.execute(
        """
        SELECT c.relname
        FROM pg_inherits i
        JOIN pg_class c ON c.oid = i.inhrelid
        WHERE i.inhparent = 'public.events'::regclass
          AND c.relname <> 'events_default'
        """
    )
    for (relname,) in ext.fetchall():
        ext.execute(
            f"ALTER TABLE public.events DETACH PARTITION public.{relname}"
        )
        ext.execute(f"DROP TABLE public.{relname}")
    yield ext
    ext.execute("DROP TABLE IF EXISTS public.events CASCADE")
    ext.execute(
        "DELETE FROM partman_lite.part_config WHERE parent_table = 'public.events'"
    )


# ─── Хелперы ───────────────────────────────────────────────────────────────────


def _child_count(cur, parent="public.events"):
    """Количество дочерних таблиц (партиций) родителя."""
    cur.execute(
        "SELECT count(*) FROM pg_inherits WHERE inhparent = %s::regclass",
        (parent,),
    )
    return cur.fetchone()[0]


def _child_names(cur, parent="public.events"):
    """Список имён дочерних таблиц родителя."""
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


def _registered(cur, parent="public.events"):
    """ True — строка для parent есть в part_config. """
    cur.execute(
        "SELECT exists(SELECT 1 FROM partman_lite.part_config WHERE parent_table=%s)",
        (parent,),
    )
    return cur.fetchone()[0]


def _window_count(cur, parent="public.events"):
    """Число партиций окна (= все дочерние минус DEFAULT)."""
    names = _child_names(cur, parent)
    default = f"{parent.split('.')[-1]}_default"
    return len([n for n in names if n != default])


def _create_partition(cur, parent, start, end):
    """Вызвать create_partition для одной партиции [start, end)."""
    cur.execute(
        "SELECT partman_lite.create_partition(%s, %s::timestamptz, %s::timestamptz)",
        (parent, start, end),
    )
    return cur.fetchone()


# ─── 2. create_partition — красная фаза ───────────────────────────────────────


def test_create_partition_attaches_to_parent(events):
    """2.1: партиция создаётся по явным границам и attach'ится к родителю."""
    before = _child_count(events, "public.events")
    _create_partition(events, "public.events", "2025-01-01", "2025-02-01")
    after = _child_count(events, "public.events")
    assert after == before + 1
    # Границы покрывают в точности [2025-01-01, 2025-02-01)
    # Имя по дефолтному формату YYYY_MM_DD → events_2025_01_01
    events.execute(
        """
        SELECT pg_get_expr(c.relpartbound, c.oid)
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE c.relname = 'events_2025_01_01'
        """
    )
    expr = events.fetchone()[0]
    assert expr is not None
    assert "2025-01-01" in expr and "2025-02-01" in expr


def test_create_partition_routes_insert(events):
    """2.2: INSERT со значением 2025-01-15 → в новую партицию, не в DEFAULT."""
    _create_partition(events, "public.events", "2025-01-01", "2025-02-01")
    events.execute(
        "INSERT INTO public.events (created_at, data) VALUES ('2025-01-15', 'x')"
    )
    events.execute(
        "SELECT tableoid::regclass::text FROM public.events WHERE data='x'"
    )
    loc = events.fetchone()[0]
    assert loc == "events_2025_01_01", f"строка попала в {loc}, а не в events_2025_01_01"


def test_create_partition_idempotent(events):
    """2.3: повторный вызов с теми же границами — no-op, без ошибок."""
    _create_partition(events, "public.events", "2025-01-01", "2025-02-01")
    count_before = _child_count(events, "public.events")
    _create_partition(events, "public.events", "2025-01-01", "2025-02-01")
    count_after = _child_count(events, "public.events")
    assert count_before == count_after


def test_create_partition_with_default_rows_other_range(events):
    """2.4: строки DEFAULT на ДРУГОМ диапазоне не мешают созданию партиции."""
    # Строка далеко за пределами [2025-01-01, 2025-02-01) — в DEFAULT.
    events.execute(
        "INSERT INTO public.events (created_at, data) VALUES ('2000-06-15', 'old')"
    )
    before = _child_count(events, "public.events")
    _create_partition(events, "public.events", "2025-01-01", "2025-02-01")
    after = _child_count(events, "public.events")
    assert after == before + 1  # партиция создалась
    # Старая строка осталась в DEFAULT
    events.execute(
        "SELECT tableoid::regclass::text FROM public.events WHERE data='old'"
    )
    assert events.fetchone()[0] == "events_default"


def test_create_partition_conflict_default_row_moves(events):
    """2.5 (пересмотрено): строка DEFAULT в диапазоне новой партиции переносится.

    Раньше (этап 4) ATTACH падал на конфликтующей строке. Теперь create_partition
    переносит такие строки в создаваемую партицию до ATTACH (change
    add-sweep-default) — ошибки нет, строка переезжает.
    """
    events.execute(
        "INSERT INTO public.events (created_at, data) VALUES ('2025-01-15', 'conflict')"
    )
    before = _child_count(events, "public.events")
    _create_partition(events, "public.events", "2025-01-01", "2025-02-01")
    # Партиция создалась
    assert _child_count(events, "public.events") == before + 1
    # Строка покинула DEFAULT и переехала в новую партицию
    events.execute(
        "SELECT tableoid::regclass::text FROM public.events WHERE data='conflict'"
    )
    assert events.fetchone()[0] == "events_2025_01_01"


def test_create_partition_unregistered_parent_raises(ext):
    """2.6: незарегистрированный родитель → ошибка."""
    ext.execute("DROP TABLE IF EXISTS public.unreg CASCADE")
    ext.execute(
        """
        CREATE TABLE public.unreg (id int, created_at timestamptz NOT NULL)
        PARTITION BY RANGE (created_at)
        """
    )
    try:
        with pytest.raises(Exception):
            ext.execute(
                "SELECT partman_lite.create_partition("
                "'public.unreg','2025-01-01','2025-02-01')"
            )
    finally:
        ext.execute("DROP TABLE IF EXISTS public.unreg CASCADE")


def test_create_partition_unqualified_name_raises(ext):
    """2.7: имя без схемы → ошибка."""
    with pytest.raises(Exception):
        ext.execute(
            "SELECT partman_lite.create_partition("
            "'events','2025-01-01','2025-02-01')"
        )


# ─── 4. premake_partitions — красная фаза ─────────────────────────────────────


def _premake(cur, parent="public.events"):
    cur.execute("SELECT partman_lite.premake_partitions(%s)", (parent,))
    return cur.fetchone()


def test_premake_creates_full_window(events):
    """4.1: дозаполнение создаёт premake_future+premake_past+1 партиций окна.

    Фикстура events регистрирует таблицу с premake 0/0 и снимает стартовое окно.
    Обновляем конфиг на premake_future=2,premake_past=1 → ожидаем 4 партиции.
    """
    events.execute(
        """
        UPDATE partman_lite.part_config
        SET premake_future=2, premake_past=1
        WHERE parent_table='public.events'
        """
    )
    assert _window_count(events, "public.events") == 0  # только DEFAULT
    _premake(events, "public.events")
    assert _window_count(events, "public.events") == 4  # 2+1+1


def test_premake_idempotent(events):
    """4.2: повторный premake не создаёт дубликатов."""
    events.execute(
        """
        UPDATE partman_lite.part_config
        SET premake_future=2, premake_past=1
        WHERE parent_table='public.events'
        """
    )
    _premake(events, "public.events")
    count_after_first = _window_count(events, "public.events")
    _premake(events, "public.events")
    count_after_second = _window_count(events, "public.events")
    assert count_after_first == count_after_second == 4


def test_premake_fills_partial_window(events):
    """4.3: частичное окно дозаполняется до полного.

    Обновляем конфиг на premake_future=2,premake_past=1 (полное окно = 4).
    Создаём только одну (текущую) партицию вручную → premake добавляет 3.
    """
    events.execute(
        """
        UPDATE partman_lite.part_config
        SET premake_future=2, premake_past=1
        WHERE parent_table='public.events'
        """
    )
    # Создаём только текущую партицию (offset 0) через create_partition.
    events.execute(
        """
        WITH a AS (SELECT partman_lite._get_time_anchor('1 month'::interval) AS anchor)
        SELECT partman_lite.create_partition(
            'public.events', a.anchor, a.anchor + interval '1 month'
        ) FROM a
        """
    )
    events.fetchone()
    assert _window_count(events, "public.events") == 1
    _premake(events, "public.events")
    assert _window_count(events, "public.events") == 4


def test_premake_routes_insert_into_window(events):
    """4.4: INSERT в свежедостроенное окно → в партицию окна, не в DEFAULT."""
    events.execute(
        """
        UPDATE partman_lite.part_config
        SET premake_future=4, premake_past=1
        WHERE parent_table='public.events'
        """
    )
    _premake(events, "public.events")
    events.execute(
        "INSERT INTO public.events (created_at, data) VALUES (now(), 'in-win')"
    )
    events.execute(
        "SELECT tableoid::regclass::text FROM public.events WHERE data='in-win'"
    )
    loc = events.fetchone()[0]
    assert loc != "events_default", f"строка попала в DEFAULT: {loc}"


def test_premake_conflict_default_row_moves(events):
    """4.5 (пересмотрено): строка DEFAULT в диапазоне партиции окна переносится.

    Раньше (этап 4) premake падал на конфликтующей строке. Теперь premake
    переносит такие строки в создаваемую партицию окна до ATTACH (change
    add-sweep-default) — ошибки нет, окно достраивается, строка переезжает.
    """
    events.execute(
        """
        UPDATE partman_lite.part_config
        SET premake_future=2, premake_past=1
        WHERE parent_table='public.events'
        """
    )
    # Значение, гарантированно попадающее в одну из будущих партиций окна
    # (якорь месяца + 2 месяца вперёд).
    events.execute(
        """
        INSERT INTO public.events (created_at, data)
        SELECT partman_lite._get_time_anchor('1 month'::interval)
               + interval '2 months' + interval '15 days',
               'conflict'
        """
    )
    _premake(events, "public.events")
    # Окно достроено (premake 2/1 → 4 партиции)
    assert _window_count(events, "public.events") == 4
    # Строка покинула DEFAULT и переехала в партицию окна
    events.execute(
        "SELECT tableoid::regclass::text FROM public.events WHERE data='conflict'"
    )
    loc = events.fetchone()[0]
    assert loc != "events_default", f"строка осталась в DEFAULT: {loc}"


def test_premake_unregistered_parent_raises(ext):
    """4.6: незарегистрированный родитель → ошибка."""
    ext.execute("DROP TABLE IF EXISTS public.unreg CASCADE")
    ext.execute(
        """
        CREATE TABLE public.unreg (id int, created_at timestamptz NOT NULL)
        PARTITION BY RANGE (created_at)
        """
    )
    try:
        with pytest.raises(Exception):
            ext.execute("SELECT partman_lite.premake_partitions('public.unreg')")
    finally:
        ext.execute("DROP TABLE IF EXISTS public.unreg CASCADE")


def test_premake_unqualified_name_raises(ext):
    """4.7: имя без схемы → ошибка."""
    with pytest.raises(Exception):
        ext.execute("SELECT partman_lite.premake_partitions('events')")
