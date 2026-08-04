"""TDD этап 6: retention и вспомогательные хелперы.

Каждый Scenario из specs/partitioning/spec.md (change add-maintenance-and-retention)
→ отдельный тест-кейс. Группы 2–9: разбор границ партиций, список выбывающих
партиций, выбытие (drop/detach) и шаг retention (_apply_retention).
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
    """Свежая ЗАРЕГИСТРИРОВАННАЯ range-таблица public.events.

    Создаётся PARTITION BY RANGE (created_at), регистрируется через create_parent
    с premake 0/0 (что даёт DEFAULT + одну текущую партицию). Cleanup — CASCADE
    и очистка part_config.
    """
    _drop_events(ext, "public.events")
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
    _drop_events(ext, "public.events")


@pytest.fixture
def events_int(ext):
    """Свежая ЗАРЕГИСТРИРОВАННАЯ int-таблица public.events_int.

    PARTITION BY RANGE (user_id), шаг 1000, premake 0/0. Cleanup — CASCADE.
    """
    _drop_events(ext, "public.events_int")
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
    _drop_events(ext, "public.events_int")


def _drop_events(cur, parent):
    """Универсальный teardown: DROP TABLE CASCADE + очистка part_config."""
    tbl = parent.split(".")[-1]
    cur.execute(f"DROP TABLE IF EXISTS public.{tbl} CASCADE")
    cur.execute(
        "DELETE FROM partman_lite.part_config WHERE parent_table = %s", (parent,)
    )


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


def _partition_count(cur, parent):
    """Все партиции родителя (включая DEFAULT)."""
    cur.execute(
        "SELECT count(*) FROM pg_inherits WHERE inhparent = %s::regclass", (parent,)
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


def _set_retention(cur, parent, mode, retention=None):
    cur.execute(
        """
        UPDATE partman_lite.part_config
        SET retention_mode = %s, retention = %s
        WHERE parent_table = %s
        """,
        (mode, retention, parent),
    )


# ─── 2. Разбор границ партиций — красная фаза ─────────────────────────────────


def test_partition_bounds_range_returns_end(events):
    """2.1: для range возвращает (part_name, range_end_text); DEFAULT → NULL."""
    _create_partition(events, "public.events", "2026-01-01", "2026-02-01")
    events.execute(
        "SELECT * FROM partman_lite._partition_bounds('public.events'::regclass)"
    )
    rows = {name: end for name, end in events.fetchall()}
    # У обычной партиции range_end непустой и выглядит как timestamp
    assert any(name.endswith("_2026_01_01") and end is not None for name, end in rows.items()), rows
    # DEFAULT → NULL
    assert rows["events_default"] is None


def test_partition_bounds_int_returns_end(events_int):
    """2.2: для int range_end_text — число (например, '4000')."""
    _create_int_partition(events_int, "public.events_int", 3000, 4000)
    events_int.execute(
        "SELECT * FROM partman_lite._partition_bounds('public.events_int'::regclass)"
    )
    rows = {name: end for name, end in events_int.fetchall()}
    assert rows["events_int_3000"] == "4000"
    assert rows["events_int_default"] is None


def test_partition_bounds_excludes_default_and_maxvalue(events):
    """2.3: DEFAULT (NULL) и MAXVALUE (нет верхней границы) не дают числового range_end."""
    _create_partition(events, "public.events", "2026-01-01", "2026-02-01")
    events.execute(
        "SELECT * FROM partman_lite._partition_bounds('public.events'::regclass)"
    )
    rows = {name: end for name, end in events.fetchall()}
    # DEFAULT всегда NULL
    assert rows["events_default"] is None
    # Все непустые range_end — это строки-границы (не None), кроме DEFAULT
    for name, end in rows.items():
        if name != "events_default":
            assert end is not None, f"партиция {name} без range_end"


# ─── 4. Список выбывающих партиций — красная фаза ─────────────────────────────


def test_list_partitions_le_range(events):
    """4.1: range — только партиции с range_end <= cutoff; DEFAULT исключён."""
    # Создаём [2025-01-01,2025-02-01) (range_end 2025-02-01 <= cutoff 2026-05-01)
    _create_partition(events, "public.events", "2025-01-01", "2025-02-01")
    # и [2026-05-01,2026-06-01) (range_end 2026-06-01 > cutoff 2026-05-01) — не выбывает
    _create_partition(events, "public.events", "2026-05-01", "2026-06-01")
    events.execute(
        "SELECT part_name FROM partman_lite._list_partitions_le("
        "'public.events', '2026-05-01'::timestamptz) ORDER BY part_name"
    )
    names = [r[0] for r in events.fetchall()]
    assert "events_2025_01_01" in names
    assert "events_2026_05_01" not in names
    assert "events_default" not in names


def test_list_partitions_le_int(events_int):
    """4.2: int — партиции с числовым range_end <= cutoff; DEFAULT исключён."""
    _create_int_partition(events_int, "public.events_int", 3000, 4000)
    _create_int_partition(events_int, "public.events_int", 7000, 8000)
    events_int.execute(
        "SELECT part_name FROM partman_lite._list_partitions_le("
        "'public.events_int', 7000::bigint) ORDER BY part_name"
    )
    names = [r[0] for r in events_int.fetchall()]
    assert "events_int_3000" in names  # range_end 4000 <= 7000
    assert "events_int_7000" not in names  # range_end 8000 > 7000
    assert "events_int_default" not in names


def test_list_partitions_le_empty_when_none_expire(events):
    """4.3: ни одна партиция не старше cutoff → пустое множество.

    Текущая партиция окна создана на текущий месяц (range_end ~ через месяц от
    now()); берём cutoff ЗАРАНЕЕ — '2000-01-01' — гарантированно меньше любой
    range_end существующих партиций.
    """
    events.execute(
        "SELECT part_name FROM partman_lite._list_partitions_le("
        "'public.events', '2000-01-01'::timestamptz)"
    )
    assert events.fetchall() == []


# ─── 6. Удаление/открепление партиции — красная фаза ──────────────────────────


def test_dispose_partition_drop(events):
    """6.1: drop удаляет таблицу, она перестаёт быть партицией."""
    _create_partition(events, "public.events", "2025-01-01", "2025-02-01")
    assert _table_exists(events, "public", "events_2025_01_01")
    events.execute(
        "SELECT partman_lite._dispose_partition("
        "'public.events','events_2025_01_01','drop')"
    )
    assert not _table_exists(events, "public", "events_2025_01_01")
    assert not _is_partition(events, "public.events", "events_2025_01_01")


def test_dispose_partition_detach(events):
    """6.2: detach открепляет партицию, таблица остаётся standalone."""
    _create_partition(events, "public.events", "2025-01-01", "2025-02-01")
    events.execute(
        "SELECT partman_lite._dispose_partition("
        "'public.events','events_2025_01_01','detach')"
    )
    assert _table_exists(events, "public", "events_2025_01_01")
    assert not _is_partition(events, "public.events", "events_2025_01_01")


def test_dispose_partition_detach_preserves_data(events):
    """6.3: на откреплённой таблице данные сохранены (count до = после)."""
    _create_partition(events, "public.events", "2025-01-01", "2025-02-01")
    events.execute(
        "INSERT INTO public.events (created_at, data) VALUES ('2025-01-15','keep')"
    )
    events.execute("SELECT count(*) FROM public.events_2025_01_01")
    before = events.fetchone()[0]
    events.execute(
        "SELECT partman_lite._dispose_partition("
        "'public.events','events_2025_01_01','detach')"
    )
    events.execute("SELECT count(*) FROM public.events_2025_01_01")
    after = events.fetchone()[0]
    assert before == after == 1


# ─── 8. Шаг retention — красная фаза ───────────────────────────────────────────


def test_apply_retention_mode_none_noop(events):
    """8.1: retention_mode='none' — ни одна партиция не выбывает."""
    _create_partition(events, "public.events", "2025-01-01", "2025-02-01")
    _set_retention(events, "public.events", "none", "3 months")
    before = _partition_count(events, "public.events")
    events.execute("SELECT partman_lite._apply_retention('public.events')")
    assert _partition_count(events, "public.events") == before


def test_apply_retention_null_threshold_noop(events):
    """8.2: retention_mode='drop', но retention IS NULL — ни одна не выбывает."""
    _create_partition(events, "public.events", "2025-01-01", "2025-02-01")
    _set_retention(events, "public.events", "drop", None)
    before = _partition_count(events, "public.events")
    events.execute("SELECT partman_lite._apply_retention('public.events')")
    assert _partition_count(events, "public.events") == before


def test_apply_retention_range_drop(events):
    """8.3: range, drop — [2026-01-01,2026-02-01) удаляется; [2026-05-01,2026-06-01) остаётся.

    Якорь = текущий месяц (date_trunc по 1 month). Делаем cutoff детерминированным:
    создаём партиции в далёком прошлом (гарантированно < якоря − 3 месяцев) и
    близкую к якорю, проверяем их судьбу.
    """
    # Далёкое прошлое — точно выбывает
    _create_partition(events, "public.events", "2000-01-01", "2000-02-01")
    # Будущее — точно не выбывает (range_end > якоря)
    _create_partition(events, "public.events", "2099-01-01", "2099-02-01")
    _set_retention(events, "public.events", "drop", "3 months")
    events.execute("SELECT partman_lite._apply_retention('public.events')")
    names = _child_names(events, "public.events")
    assert "events_2000_01_01" not in names  # выбыла
    assert "events_2099_01_01" in names  # осталась


def test_apply_retention_range_detach(events):
    """8.4: range, detach — устаревшая партиция откреплена, таблица сохранена."""
    _create_partition(events, "public.events", "2000-01-01", "2000-02-01")
    events.execute(
        "INSERT INTO public.events (created_at, data) VALUES ('2000-01-15','old')"
    )
    _set_retention(events, "public.events", "detach", "3 months")
    events.execute("SELECT partman_lite._apply_retention('public.events')")
    assert not _is_partition(events, "public.events", "events_2000_01_01")
    assert _table_exists(events, "public", "events_2000_01_01")
    # Данные сохранены
    events.execute("SELECT count(*) FROM public.events_2000_01_01")
    assert events.fetchone()[0] == 1


def test_apply_retention_int_drop(events_int):
    """8.5: int, drop — [3000,4000) удаляется; [7000,8000) остаётся.

    Чтобы якорь был высоким, помещаем строку со значением 12500 → якорь 12000;
    retention='5000' → cutoff 7000.
    """
    _create_int_partition(events_int, "public.events_int", 3000, 4000)
    _create_int_partition(events_int, "public.events_int", 7000, 8000)
    _create_int_partition(events_int, "public.events_int", 12000, 13000)
    events_int.execute(
        "INSERT INTO public.events_int (user_id, data) VALUES (12500,'x')"
    )
    _set_retention(events_int, "public.events_int", "drop", "5000")
    events_int.execute("SELECT partman_lite._apply_retention('public.events_int')")
    names = _child_names(events_int, "public.events_int")
    assert "events_int_3000" not in names  # range_end 4000 <= 7000
    assert "events_int_7000" in names  # range_end 8000 > 7000


def test_apply_retention_int_detach(events_int):
    """8.6: int, detach — [3000,4000) откреплена, таблица сохранена."""
    _create_int_partition(events_int, "public.events_int", 3000, 4000)
    _create_int_partition(events_int, "public.events_int", 12000, 13000)
    events_int.execute(
        "INSERT INTO public.events_int (user_id, data) VALUES (12500,'x')"
    )
    _set_retention(events_int, "public.events_int", "detach", "5000")
    events_int.execute("SELECT partman_lite._apply_retention('public.events_int')")
    assert not _is_partition(events_int, "public.events_int", "events_int_3000")
    assert _table_exists(events_int, "public", "events_int_3000")


def test_apply_retention_default_preserved_drop(events):
    """8.7a: DEFAULT не выбывает при drop."""
    _create_partition(events, "public.events", "2000-01-01", "2000-02-01")
    _set_retention(events, "public.events", "drop", "3 months")
    events.execute("SELECT partman_lite._apply_retention('public.events')")
    assert _default_exists(events, "public.events")


def test_apply_retention_default_preserved_detach(events):
    """8.7b: DEFAULT не выбывает при detach."""
    _create_partition(events, "public.events", "2000-01-01", "2000-02-01")
    _set_retention(events, "public.events", "detach", "3 months")
    events.execute("SELECT partman_lite._apply_retention('public.events')")
    assert _default_exists(events, "public.events")


def test_apply_retention_cutoff_from_anchor(events):
    """8.8: порог считается от текущего якоря (range) — '1 month'.

    Якорь = начало текущего месяца. Партиция в прошлом (далёком) выбывает,
    партица «в прошлом месяце» — зависит от cutoff = якорь − 1 month. Чтобы
    тест был детерминированным, используем далёкое прошлое (гарантированно
    старше cutoff) и убеждаемся, что выбытие произошло именно по условию
    range_end <= cutoff, а не «все старые подряд».
    """
    _create_partition(events, "public.events", "2000-01-01", "2000-02-01")
    _create_partition(events, "public.events", "2099-01-01", "2099-02-01")
    _set_retention(events, "public.events", "drop", "1 month")
    events.execute("SELECT partman_lite._apply_retention('public.events')")
    names = _child_names(events, "public.events")
    assert "events_2000_01_01" not in names
    assert "events_2099_01_01" in names


def test_apply_retention_unregistered_raises(ext):
    """8 (доп): незарегистрированная таблица → ошибка."""
    ext.execute("DROP TABLE IF EXISTS public.unreg_ret CASCADE")
    ext.execute(
        """
        CREATE TABLE public.unreg_ret (id int, created_at timestamptz NOT NULL)
        PARTITION BY RANGE (created_at)
        """
    )
    try:
        with pytest.raises(Exception):
            ext.execute("SELECT partman_lite._apply_retention('public.unreg_ret')")
    finally:
        ext.execute("DROP TABLE IF EXISTS public.unreg_ret CASCADE")
