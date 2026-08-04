"""TDD этап 3: create_parent() — регистрация партиционированной таблицы.

Красная фаза: эти тесты падают, пока не реализован create_parent и его хелперы.
Каждый Scenario из spec/create-parent/spec.md → отдельный тест-кейс.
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
    """Свежая PARTITION BY RANGE таблица public.events; очистка после теста."""
    ext.execute("DROP TABLE IF EXISTS public.events CASCADE")
    ext.execute(
        "DELETE FROM partman_lite.part_config WHERE parent_table = 'public.events'"
    )
    ext.execute(
        """
        CREATE TABLE public.events (
            id      serial,
            created_at timestamptz NOT NULL,
            data    text
        ) PARTITION BY RANGE (created_at)
        """
    )
    yield ext
    ext.execute("DROP TABLE IF EXISTS public.events CASCADE")
    ext.execute(
        "DELETE FROM partman_lite.part_config WHERE parent_table = 'public.events'"
    )


def _call(cur, parent, **kw):
    """Вызвать create_parent с параметрами по умолчанию."""
    defaults = dict(
        control="created_at",
        ptype="range",
        interval="1 month",
        premake_future=4,
        premake_past=1,
        datetime_string=None,
        template=None,
        int_start=0,
    )
    defaults.update(kw)
    d = defaults
    cur.execute(
        "SELECT partman_lite.create_parent(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (
            parent,
            d["control"],
            d["ptype"],
            d["interval"],
            d["premake_future"],
            d["premake_past"],
            d["datetime_string"],
            d["template"],
            d["int_start"],
        ),
    )
    return cur.fetchone()


def _child_count(cur, parent="public.events"):
    """Количество дочерних таблиц (партиций) родителя."""
    cur.execute(
        "SELECT count(*) FROM pg_inherits WHERE inhparent = %s::regclass", (parent,)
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


# ─── 1. Валидация родительской таблицы ─────────────────────────────────────────


def test_create_parent_accepts_range_partitioned(events):
    """1.2: PARTITION BY RANGE таблица проходит валидацию."""
    _call(events, "public.events")


def test_create_parent_rejects_nonexistent(ext):
    """1.3: несуществующая таблица → ошибка."""
    with pytest.raises(Exception):
        ext.execute("SELECT partman_lite.create_parent('public.no_such', 'x', 'range', '1 month')")


def test_create_parent_rejects_non_partitioned(ext):
    """1.4: обычная (непартиционированная) таблица → ошибка."""
    ext.execute("DROP TABLE IF EXISTS public.plain_t")
    ext.execute("CREATE TABLE public.plain_t (id int, d timestamptz)")
    try:
        with pytest.raises(Exception):
            ext.execute(
                "SELECT partman_lite.create_parent('public.plain_t', 'd', 'range', '1 month')"
            )
    finally:
        ext.execute("DROP TABLE IF EXISTS public.plain_t")


def test_create_parent_rejects_list_partitioned(ext):
    """1.5: PARTITION BY LIST → ошибка (поддерживается только RANGE)."""
    ext.execute("DROP TABLE IF EXISTS public.list_t CASCADE")
    ext.execute("CREATE TABLE public.list_t (id int, region text) PARTITION BY LIST (region)")
    try:
        with pytest.raises(Exception):
            ext.execute(
                "SELECT partman_lite.create_parent('public.list_t', 'region', 'range', '1 month')"
            )
    finally:
        ext.execute("DROP TABLE IF EXISTS public.list_t CASCADE")


def test_create_parent_rejects_unqualified_name(ext):
    """1.6: имя без схемы → ошибка."""
    with pytest.raises(Exception):
        ext.execute("SELECT partman_lite.create_parent('events', 'created_at', 'range', '1 month')")


# ─── 3. Валидация контрольной колонки ──────────────────────────────────────────


def test_control_column_valid_for_range(events):
    """3.1: колонка timestamptz совместима с range."""
    _call(events, "public.events")


def test_control_column_nonexistent(events):
    """3.2: несуществующая колонка → ошибка."""
    with pytest.raises(Exception):
        _call(events, "public.events", control="no_such_col")


def test_control_column_wrong_type_for_range(ext):
    """3.3: целочисленная колонка для range → ошибка."""
    ext.execute("DROP TABLE IF EXISTS public.int_ctrl CASCADE")
    ext.execute(
        """
        CREATE TABLE public.int_ctrl (id int, val integer NOT NULL)
        PARTITION BY RANGE (val)
        """
    )
    try:
        with pytest.raises(Exception):
            ext.execute(
                "SELECT partman_lite.create_parent('public.int_ctrl', 'val', 'range', '1 month')"
            )
    finally:
        ext.execute("DROP TABLE IF EXISTS public.int_ctrl CASCADE")
        ext.execute("DELETE FROM partman_lite.part_config WHERE parent_table = 'public.int_ctrl'")


# ─── 5. Регистрация конфигурации ───────────────────────────────────────────────


def test_config_row_created(events):
    """5.1: в part_config появляется строка с корректными параметрами."""
    _call(events, "public.events", premake_future=4, premake_past=1)
    events.execute(
        """
        SELECT partition_type, partition_interval, premake_future, premake_past,
               retention_mode, automatic_maintenance
        FROM partman_lite.part_config WHERE parent_table = 'public.events'
        """
    )
    row = events.fetchone()
    assert row == ("range", "1 month", 4, 1, "none", True)


def test_duplicate_registration_raises(events):
    """5.2: повторная регистрация той же таблицы → ошибка."""
    _call(events, "public.events")
    with pytest.raises(Exception):
        _call(events, "public.events")


# ─── 7. Создание DEFAULT-партиции ──────────────────────────────────────────────


def test_default_partition_created(events):
    """7.1: DEFAULT-партиция создаётся с именем <parent>_default."""
    _call(events, "public.events")
    assert "events_default" in _child_names(events)


def test_default_partition_is_default(events):
    """7.1 (доп): events_default — действительно DEFAULT-партиция."""
    _call(events, "public.events")
    events.execute(
        """
        SELECT pg_get_expr(c.relpartbound, c.oid)
        FROM pg_class c
        WHERE c.relname = 'events_default'
        """
    )
    expr = events.fetchone()[0]
    assert expr is not None and "DEFAULT" in expr.upper()


def test_existing_default_partition_ok(events):
    """7.2: если DEFAULT-партиция уже существует — пропускается без ошибки."""
    events.execute(
        "CREATE TABLE public.events_default PARTITION OF public.events DEFAULT"
    )
    _call(events, "public.events")  # не должно вызвать ошибку
    assert "events_default" in _child_names(events)


# ─── 9. Безопасное создание партиции (ATTACH + CHECK) ──────────────────────────


def test_partitions_are_children(events):
    """9.1: партиции создаются и attach'ятся к родителю."""
    _call(events, "public.events", premake_future=2, premake_past=1)
    # 2 future + 1 current + 1 past + 1 default = 5 партиций
    assert _child_count(events) == 5


def test_partition_created_with_data_in_default(events):
    """9.2: партиции создаются при наличии строк в DEFAULT."""
    events.execute(
        "CREATE TABLE public.events_default PARTITION OF public.events DEFAULT"
    )
    events.execute("INSERT INTO public.events (created_at, data) VALUES ('2000-01-01', 'old')")
    _call(events, "public.events", premake_future=2, premake_past=0)
    # 2 future + 1 current + 0 past + 1 default = 4
    assert _child_count(events) == 4
    # Старая строка осталась в DEFAULT
    events.execute(
        "SELECT tableoid::regclass::text FROM public.events WHERE data = 'old'"
    )
    assert events.fetchone()[0] == "events_default"


# ─── 11. Начальное окно партиций ───────────────────────────────────────────────


def test_window_partition_count(events):
    """11.1: создаётся ровно premake_future + premake_past + 1 партиций."""
    _call(events, "public.events", premake_future=2, premake_past=1)
    # Всего партиций минус default = окно
    total = _child_count(events)
    names = _child_names(events)
    window = total - (1 if "events_default" in names else 0)
    assert window == 4  # 2 + 1 + 1


def test_insert_in_window_routes_to_partition(events):
    """11.2: INSERT в окно → попадает в партицию (не в default)."""
    _call(events, "public.events", premake_future=4, premake_past=1)
    events.execute("INSERT INTO public.events (created_at, data) VALUES (now(), 'in-win')")
    events.execute(
        "SELECT tableoid::regclass::text FROM public.events WHERE data = 'in-win'"
    )
    table = events.fetchone()[0]
    assert table != "events_default", f"строка попала в default: {table}"


def test_insert_outside_window_routes_to_default(events):
    """11.3: INSERT вне окна → DEFAULT-партиция."""
    _call(events, "public.events", premake_future=1, premake_past=1)
    events.execute(
        "INSERT INTO public.events (created_at, data) VALUES ('2000-01-01', 'old')"
    )
    events.execute(
        "SELECT tableoid::regclass::text FROM public.events WHERE data = 'old'"
    )
    assert events.fetchone()[0] == "events_default"


def test_premake_affects_window_size(events):
    """11.4: premake_future=1, premake_past=0 → 2 партиции окна."""
    _call(events, "public.events", premake_future=1, premake_past=0)
    total = _child_count(events)
    names = _child_names(events)
    window = total - (1 if "events_default" in names else 0)
    assert window == 2  # 1 + 0 + 1


def test_partition_creation_idempotent(events):
    """11.5: повторное создание партиции для того же диапазона — no-op."""
    _call(events, "public.events", premake_future=1, premake_past=0)
    count_before = _child_count(events)

    # Повторно создаём ту же партицию (тот же якорь, тот же формат по умолчанию)
    events.execute(
        """
        WITH a AS (SELECT partman_lite._get_time_anchor('1 month'::interval) AS anchor)
        SELECT partman_lite._create_single_partition(
            'public'::name, 'events'::name, 'created_at',
            a.anchor, a.anchor + interval '1 month', 'YYYY_MM_DD'
        ) FROM a
        """
    )
    events.fetchone()
    count_after = _child_count(events)
    assert count_before == count_after, "идемпотентный вызов не должен добавлять партиции"


# ─── Хелперы: якорь и имена ────────────────────────────────────────────────────


def test_time_anchor_monthly(ext):
    """Якорь для monthly — начало текущего месяца."""
    ext.execute(
        "SELECT partman_lite._get_time_anchor('1 month'), date_trunc('month', now())"
    )
    anchor, expected = ext.fetchone()
    assert anchor == expected


def test_time_anchor_daily(ext):
    """Якорь для daily — начало текущего дня."""
    ext.execute(
        "SELECT partman_lite._get_time_anchor('1 day'), date_trunc('day', now())"
    )
    anchor, expected = ext.fetchone()
    assert anchor == expected


def test_partition_name_format(events):
    """Имя партиции для monthly следует формату <table>_YYYY_MM (явный fmt)."""
    _call(
        events,
        "public.events",
        premake_future=0,
        premake_past=0,
        interval="1 month",
        datetime_string="YYYY_MM",
    )
    names = [n for n in _child_names(events) if n != "events_default"]
    assert len(names) == 1
    # Имя должно содержать '_' и год-месяц
    assert names[0].startswith("events_")
    import re

    assert re.match(r"events_\d{4}_\d{2}$", names[0]), f"неожиданное имя партиции: {names[0]}"
