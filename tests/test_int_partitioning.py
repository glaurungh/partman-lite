"""TDD этап 5: int-партиционирование.

Красная фаза: эти тесты падают, пока не реализованы int-ветки в
create_parent / create_partition / premake_partitions и хелпер
_get_int_anchor. Каждый Scenario из
specs/partitioning/spec.md (change add-int-partitioning) → отдельный тест-кейс.
"""
import pytest


# ─── Фикстуры ──────────────────────────────────────────────────────────────────


@pytest.fixture
def ext(cur):
    """Установить расширение."""
    cur.execute("CREATE EXTENSION IF NOT EXISTS partman_lite;")
    return cur


@pytest.fixture
def events_int(ext):
    """Свежая ЗАРЕГИСТРИРОВАННАЯ int-таблица public.events_int.

    Создаёт PARTITION BY RANGE (user_id), регистрирует через create_parent
    (type=int) с минимальным окном 0/0 (что даёт DEFAULT + 1 текущую партицию).
    Cleanup — CASCADE + очистка part_config.
    """
    ext.execute("DROP TABLE IF EXISTS public.events_int CASCADE")
    ext.execute(
        "DELETE FROM partman_lite.part_config WHERE parent_table = 'public.events_int'"
    )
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
        "'public.events_int','user_id','int','1000',0,0,NULL,NULL,0)"
    )
    yield ext
    ext.execute("DROP TABLE IF EXISTS public.events_int CASCADE")
    ext.execute(
        "DELETE FROM partman_lite.part_config WHERE parent_table = 'public.events_int'"
    )


@pytest.fixture
def events_int_plain(ext):
    """Свежая НЕзарегистрированная int-таблица public.events_int (только DDL).

    Удобна для тестов create_parent с произвольными параметрами и для тестов,
    где регистрация не нужна. Cleanup — CASCADE.
    """
    ext.execute("DROP TABLE IF EXISTS public.events_int CASCADE")
    ext.execute(
        "DELETE FROM partman_lite.part_config WHERE parent_table = 'public.events_int'"
    )
    ext.execute(
        """
        CREATE TABLE public.events_int (
            id      serial,
            user_id bigint NOT NULL,
            data    text
        ) PARTITION BY RANGE (user_id)
        """
    )
    yield ext
    ext.execute("DROP TABLE IF EXISTS public.events_int CASCADE")
    ext.execute(
        "DELETE FROM partman_lite.part_config WHERE parent_table = 'public.events_int'"
    )


# ─── Хелперы ───────────────────────────────────────────────────────────────────


def _child_count(cur, parent="public.events_int"):
    """Количество дочерних таблиц (партиций) родителя."""
    cur.execute(
        "SELECT count(*) FROM pg_inherits WHERE inhparent = %s::regclass",
        (parent,),
    )
    return cur.fetchone()[0]


def _child_names(cur, parent="public.events_int"):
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


def _window_count(cur, parent="public.events_int"):
    """Число партиций окна (= все дочерние минус DEFAULT)."""
    names = _child_names(cur, parent)
    default = f"{parent.split('.')[-1]}_default"
    return len([n for n in names if n != default])


def _registered(cur, parent="public.events_int"):
    """ True — строка для parent есть в part_config. """
    cur.execute(
        "SELECT exists(SELECT 1 FROM partman_lite.part_config WHERE parent_table=%s)",
        (parent,),
    )
    return cur.fetchone()[0]


def _call_create_parent(cur, parent="public.events_int", **kw):
    """Вызвать create_parent с параметрами по умолчанию для int."""
    defaults = dict(
        control="user_id",
        ptype="int",
        interval="1000",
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


def _create_int_partition(cur, parent, start, end):
    cur.execute(
        "SELECT partman_lite.create_partition(%s, %s::bigint, %s::bigint)",
        (parent, start, end),
    )
    return cur.fetchone()


def _premake(cur, parent="public.events_int"):
    cur.execute("SELECT partman_lite.premake_partitions(%s)", (parent,))
    return cur.fetchone()


# ─── 2. Int-якорь — красная фаза ───────────────────────────────────────────────


def test_int_anchor_with_data(events_int):
    """2.1: якорь = floor(max/step)*step при наличии данных (max=5500 → 5000)."""
    # Вставляем строки до 5500; окно было создано с premake 0/0 вокруг int_start=0.
    events_int.execute(
        "INSERT INTO public.events_int (user_id, data) VALUES (5500, 'a')"
    )
    events_int.execute(
        "SELECT partman_lite._get_int_anchor("
        "'public','events_int','user_id',1000::bigint,0::bigint)"
    )
    anchor = events_int.fetchone()[0]
    assert anchor == 5000


def test_int_anchor_empty_uses_int_start(events_int_plain):
    """2.2: пустая таблица → якорь = int_start."""
    events_int_plain.execute(
        "SELECT partman_lite._get_int_anchor("
        "'public','events_int','user_id',1000::bigint,0::bigint)"
    )
    anchor = events_int_plain.fetchone()[0]
    assert anchor == 0


def test_int_anchor_aligns_down(events_int):
    """2.3: max=9999, step=1000 → якорь 9000 (floor вниз от максимума)."""
    events_int.execute(
        "INSERT INTO public.events_int (user_id, data) VALUES (9999, 'a')"
    )
    events_int.execute(
        "SELECT partman_lite._get_int_anchor("
        "'public','events_int','user_id',1000::bigint,0::bigint)"
    )
    anchor = events_int.fetchone()[0]
    assert anchor == 9000


# ─── 4. create_parent для int — красная фаза ───────────────────────────────────


def test_create_parent_int_creates_window(events_int_plain):
    """4.1: регистрация int с premake 2/1 → DEFAULT + ровно 4 партиции окна."""
    _call_create_parent(
        events_int_plain,
        "public.events_int",
        premake_future=2,
        premake_past=1,
    )
    names = _child_names(events_int_plain, "public.events_int")
    assert "events_int_default" in names
    # Окно = все дочерние минус DEFAULT
    assert _window_count(events_int_plain, "public.events_int") == 4


def test_create_parent_int_insert_into_window(events_int_plain):
    """4.2: INSERT значения в окно → в партицию окна, не в DEFAULT."""
    _call_create_parent(
        events_int_plain,
        "public.events_int",
        premake_future=2,
        premake_past=1,
        int_start=0,
    )
    # int_start=0 → якорь 0 → окно содержит партицию [0,1000)
    events_int_plain.execute(
        "INSERT INTO public.events_int (user_id, data) VALUES (500, 'in-win')"
    )
    events_int_plain.execute(
        "SELECT tableoid::regclass::text FROM public.events_int WHERE data='in-win'"
    )
    loc = events_int_plain.fetchone()[0]
    assert loc != "events_int_default", f"строка попала в DEFAULT: {loc}"


def test_create_parent_int_insert_outside_window_into_default(events_int_plain):
    """4.3: INSERT значения вне окна → в DEFAULT."""
    _call_create_parent(
        events_int_plain,
        "public.events_int",
        premake_future=0,
        premake_past=0,
        int_start=0,
    )
    # Окно: одна партиция вокруг якоря 0 → [0,1000). Значение 9000 — вне.
    events_int_plain.execute(
        "INSERT INTO public.events_int (user_id, data) VALUES (9000, 'out')"
    )
    events_int_plain.execute(
        "SELECT tableoid::regclass::text FROM public.events_int WHERE data='out'"
    )
    assert events_int_plain.fetchone()[0] == "events_int_default"


def test_create_parent_int_partition_name_by_lower_bound(events_int_plain):
    """4.4: имя int-партиции детерминировано по нижней границе (оканчивается на _5000)."""
    _call_create_parent(
        events_int_plain,
        "public.events_int",
        premake_future=0,
        premake_past=0,
        int_start=5000,
    )
    names = _child_names(events_int_plain, "public.events_int")
    window = [n for n in names if n != "events_int_default"]
    assert any(n.endswith("_5000") for n in window), f"нет партиции с суффиксом _5000: {window}"


def test_create_parent_int_premake_size(events_int_plain):
    """4.5: premake_future=1, premake_past=0 → ровно 2 партиции окна."""
    _call_create_parent(
        events_int_plain,
        "public.events_int",
        premake_future=1,
        premake_past=0,
        int_start=0,
    )
    assert _window_count(events_int_plain, "public.events_int") == 2


def test_create_parent_int_invalid_step_raises(events_int_plain):
    """4.6: некорректный шаг (0 или отрицательный) → ошибка."""
    with pytest.raises(Exception):
        _call_create_parent(
            events_int_plain, "public.events_int", interval="0"
        )
    # отрицательный
    ext = events_int_plain
    ext.execute("DROP TABLE IF EXISTS public.events_int CASCADE")
    ext.execute(
        """
        CREATE TABLE public.events_int (
            id serial, user_id bigint NOT NULL, data text
        ) PARTITION BY RANGE (user_id)
        """
    )
    with pytest.raises(Exception):
        _call_create_parent(
            ext, "public.events_int", interval="-1000"
        )


# ─── 6. create_partition для int — красная фаза ────────────────────────────────


def test_create_partition_int_attaches_to_parent(events_int_plain):
    """6.1: int-партиция создаётся по явным границам и attach'ится."""
    _call_create_parent(
        events_int_plain,
        "public.events_int",
        premake_future=0,
        premake_past=0,
        int_start=0,
    )
    before = _child_count(events_int_plain, "public.events_int")
    _create_int_partition(events_int_plain, "public.events_int", 5000, 6000)
    after = _child_count(events_int_plain, "public.events_int")
    assert after == before + 1
    # Границы [5000, 6000)
    events_int_plain.execute(
        """
        SELECT pg_get_expr(c.relpartbound, c.oid)
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE c.relname = 'events_int_5000'
        """
    )
    expr = events_int_plain.fetchone()[0]
    assert expr is not None
    assert "5000" in expr and "6000" in expr


def test_create_partition_int_routes_insert(events_int_plain):
    """6.2: INSERT значения 5421 → в новую int-партицию, не в DEFAULT."""
    _call_create_parent(
        events_int_plain,
        "public.events_int",
        premake_future=0,
        premake_past=0,
        int_start=0,
    )
    _create_int_partition(events_int_plain, "public.events_int", 5000, 6000)
    events_int_plain.execute(
        "INSERT INTO public.events_int (user_id, data) VALUES (5421, 'x')"
    )
    events_int_plain.execute(
        "SELECT tableoid::regclass::text FROM public.events_int WHERE data='x'"
    )
    loc = events_int_plain.fetchone()[0]
    assert loc == "events_int_5000", f"строка попала в {loc}, а не в events_int_5000"


def test_create_partition_int_idempotent(events_int_plain):
    """6.3: повторный вызов с теми же int-границами — no-op."""
    _call_create_parent(
        events_int_plain,
        "public.events_int",
        premake_future=0,
        premake_past=0,
        int_start=0,
    )
    _create_int_partition(events_int_plain, "public.events_int", 5000, 6000)
    count_before = _child_count(events_int_plain, "public.events_int")
    _create_int_partition(events_int_plain, "public.events_int", 5000, 6000)
    count_after = _child_count(events_int_plain, "public.events_int")
    assert count_before == count_after


def test_create_partition_int_with_default_rows_other_range(events_int_plain):
    """6.4: строка DEFAULT на ДРУГОМ диапазоне не мешает созданию int-партиции."""
    _call_create_parent(
        events_int_plain,
        "public.events_int",
        premake_future=0,
        premake_past=0,
        int_start=0,
    )
    # Окно [0,1000), туда уйдёт строка со значением 12; затем создаём [5000,6000).
    events_int_plain.execute(
        "INSERT INTO public.events_int (user_id, data) VALUES (12, 'near')"
    )
    # 12 попадает в [0,1000) — партиция окна, не DEFAULT. Чтобы гарантированно
    # получить строку в DEFAULT, вставим значение далеко вне окна.
    events_int_plain.execute(
        "DELETE FROM public.events_int WHERE data='near'"
    )
    events_int_plain.execute(
        "INSERT INTO public.events_int (user_id, data) VALUES (999999, 'far')"
    )
    before = _child_count(events_int_plain, "public.events_int")
    _create_int_partition(events_int_plain, "public.events_int", 5000, 6000)
    after = _child_count(events_int_plain, "public.events_int")
    assert after == before + 1
    events_int_plain.execute(
        "SELECT tableoid::regclass::text FROM public.events_int WHERE data='far'"
    )
    assert events_int_plain.fetchone()[0] == "events_int_default"


def test_create_partition_int_conflict_default_row_moves(events_int_plain):
    """6.5 (пересмотрено): строка DEFAULT в [5000,6000) переносится в новую int-партицию.

    Раньше (этап 5) ATTACH падал на конфликтующей строке. Теперь create_partition
    переносит её в создаваемую партицию до ATTACH (change add-sweep-default).
    """
    _call_create_parent(
        events_int_plain,
        "public.events_int",
        premake_future=0,
        premake_past=0,
        int_start=0,
    )
    events_int_plain.execute(
        "INSERT INTO public.events_int (user_id, data) VALUES (5500, 'conflict')"
    )
    before = _child_count(events_int_plain, "public.events_int")
    _create_int_partition(events_int_plain, "public.events_int", 5000, 6000)
    # Партиция создалась
    assert _child_count(events_int_plain, "public.events_int") == before + 1
    # Строка покинула DEFAULT и переехала в новую int-партицию
    events_int_plain.execute(
        "SELECT tableoid::regclass::text FROM public.events_int WHERE data='conflict'"
    )
    assert events_int_plain.fetchone()[0] == "events_int_5000"


def test_create_partition_int_unregistered_parent_raises(ext):
    """6.6: незарегистрированный int-родитель → ошибка."""
    ext.execute("DROP TABLE IF EXISTS public.unreg_int CASCADE")
    ext.execute(
        """
        CREATE TABLE public.unreg_int (id int, user_id bigint NOT NULL)
        PARTITION BY RANGE (user_id)
        """
    )
    try:
        with pytest.raises(Exception):
            ext.execute(
                "SELECT partman_lite.create_partition("
                "'public.unreg_int', 5000::bigint, 6000::bigint)"
            )
    finally:
        ext.execute("DROP TABLE IF EXISTS public.unreg_int CASCADE")


def test_create_partition_int_unqualified_name_raises(ext):
    """6.7: имя без схемы → ошибка."""
    with pytest.raises(Exception):
        ext.execute(
            "SELECT partman_lite.create_partition("
            "'events_int', 5000::bigint, 6000::bigint)"
        )


# ─── 8. premake_partitions для int — красная фаза ──────────────────────────────


def test_premake_int_creates_full_window(events_int_plain):
    """8.1: premake int (2/1) → ровно 4 партиции окна вокруг якоря."""
    _call_create_parent(
        events_int_plain,
        "public.events_int",
        premake_future=0,
        premake_past=0,
        int_start=0,
    )
    # Снимаем стартовую партицию окна, оставляя только DEFAULT.
    for relname in _child_names(events_int_plain, "public.events_int"):
        if relname != "events_int_default":
            events_int_plain.execute(
                f"ALTER TABLE public.events_int DETACH PARTITION public.{relname}"
            )
            events_int_plain.execute(f"DROP TABLE public.{relname}")
    assert _window_count(events_int_plain, "public.events_int") == 0
    events_int_plain.execute(
        """
        UPDATE partman_lite.part_config
        SET premake_future=2, premake_past=1
        WHERE parent_table='public.events_int'
        """
    )
    _premake(events_int_plain, "public.events_int")
    assert _window_count(events_int_plain, "public.events_int") == 4


def test_premake_int_idempotent(events_int_plain):
    """8.2: повторный int-premake не создаёт дубликатов."""
    _call_create_parent(
        events_int_plain,
        "public.events_int",
        premake_future=0,
        premake_past=0,
        int_start=0,
    )
    events_int_plain.execute(
        """
        UPDATE partman_lite.part_config
        SET premake_future=2, premake_past=1
        WHERE parent_table='public.events_int'
        """
    )
    _premake(events_int_plain, "public.events_int")
    first = _window_count(events_int_plain, "public.events_int")
    _premake(events_int_plain, "public.events_int")
    second = _window_count(events_int_plain, "public.events_int")
    assert first == second == 4


def test_premake_int_fills_partial_window(events_int_plain):
    """8.3: частичное int-окно дозаполняется до полного."""
    _call_create_parent(
        events_int_plain,
        "public.events_int",
        premake_future=0,
        premake_past=0,
        int_start=0,
    )
    events_int_plain.execute(
        """
        UPDATE partman_lite.part_config
        SET premake_future=2, premake_past=1
        WHERE parent_table='public.events_int'
        """
    )
    # Сейчас существует только текущая партиция (окно = 1).
    assert _window_count(events_int_plain, "public.events_int") == 1
    _premake(events_int_plain, "public.events_int")
    assert _window_count(events_int_plain, "public.events_int") == 4


def test_premake_int_routes_insert_into_window(events_int_plain):
    """8.4: INSERT в свежедостроенное int-окно → в партицию окна, не в DEFAULT."""
    _call_create_parent(
        events_int_plain,
        "public.events_int",
        premake_future=0,
        premake_past=0,
        int_start=0,
    )
    events_int_plain.execute(
        """
        UPDATE partman_lite.part_config
        SET premake_future=4, premake_past=1
        WHERE parent_table='public.events_int'
        """
    )
    _premake(events_int_plain, "public.events_int")
    events_int_plain.execute(
        "INSERT INTO public.events_int (user_id, data) VALUES (500, 'in-win')"
    )
    events_int_plain.execute(
        "SELECT tableoid::regclass::text FROM public.events_int WHERE data='in-win'"
    )
    loc = events_int_plain.fetchone()[0]
    assert loc != "events_int_default", f"строка попала в DEFAULT: {loc}"


def test_premake_int_anchor_follows_growing_max(events_int_plain):
    """8.5: данные выросли до max=12500 → якорь 12000; окно строится вокруг 12000.

    Чтобы строка со значением 12500 не блокировала premake (она не в DEFAULT),
    сначала явно создаём партицию [12000,13000), вставляем туда строку, затем
    вызываем premake — он вычислит якорь=floor(12500/1000)*1000=12000 и достроит
    остальное окно вокруг него.
    """
    _call_create_parent(
        events_int_plain,
        "public.events_int",
        premake_future=0,
        premake_past=0,
        int_start=0,
    )
    # Снимаем стартовую партицию окна вокруг 0.
    for relname in _child_names(events_int_plain, "public.events_int"):
        if relname != "events_int_default":
            events_int_plain.execute(
                f"ALTER TABLE public.events_int DETACH PARTITION public.{relname}"
            )
            events_int_plain.execute(f"DROP TABLE public.{relname}")
    # Создаём партицию под будущее значение и вставляем туда строку.
    _create_int_partition(events_int_plain, "public.events_int", 12000, 13000)
    events_int_plain.execute(
        "INSERT INTO public.events_int (user_id, data) VALUES (12500, 'grow')"
    )
    events_int_plain.execute(
        """
        UPDATE partman_lite.part_config
        SET premake_future=2, premake_past=1
        WHERE parent_table='public.events_int'
        """
    )
    _premake(events_int_plain, "public.events_int")
    # Якорь = floor(12500/1000)*1000 = 12000 → окно вокруг 12000:
    # [11000,12000),[12000,13000) (существующая),[13000,14000),[14000,15000).
    names = _child_names(events_int_plain, "public.events_int")
    window = sorted(n for n in names if n != "events_int_default")
    # Текущая партиция окна — якорь 12000 → events_int_12000
    assert any(n.endswith("_12000") for n in window), f"нет _12000 в окне: {window}"
    # Окно покрывает 12500 (строка не в DEFAULT)
    events_int_plain.execute(
        "SELECT tableoid::regclass::text FROM public.events_int WHERE data='grow'"
    )
    loc = events_int_plain.fetchone()[0]
    assert loc == "events_int_12000", f"строка 'grow' в {loc}, а не в events_int_12000"


def test_premake_int_conflict_default_row_moves(events_int_plain):
    """8.6 (пересмотрено): строка DEFAULT в диапазоне int-партиции окна переносится.

    Раньше (этап 5) int-premake падал на конфликтующей строке. Теперь premake
    переносит её в создаваемую партицию окна до ATTACH (change add-sweep-default).
    """
    _call_create_parent(
        events_int_plain,
        "public.events_int",
        premake_future=0,
        premake_past=0,
        int_start=0,
    )
    # Значение 12500 → попадёт в будущую партицию окна [12000,13000) при premake 2/1.
    events_int_plain.execute(
        "INSERT INTO public.events_int (user_id, data) VALUES (12500, 'conflict')"
    )
    events_int_plain.execute(
        """
        UPDATE partman_lite.part_config
        SET premake_future=2, premake_past=1
        WHERE parent_table='public.events_int'
        """
    )
    _premake(events_int_plain, "public.events_int")
    # Строка покинула DEFAULT и переехала в партицию окна
    events_int_plain.execute(
        "SELECT tableoid::regclass::text FROM public.events_int WHERE data='conflict'"
    )
    loc = events_int_plain.fetchone()[0]
    assert loc != "events_int_default", f"строка осталась в DEFAULT: {loc}"


def test_premake_int_unregistered_parent_raises(ext):
    """8.7: незарегистрированный int-родитель → ошибка."""
    ext.execute("DROP TABLE IF EXISTS public.unreg_int CASCADE")
    ext.execute(
        """
        CREATE TABLE public.unreg_int (id int, user_id bigint NOT NULL)
        PARTITION BY RANGE (user_id)
        """
    )
    try:
        with pytest.raises(Exception):
            ext.execute("SELECT partman_lite.premake_partitions('public.unreg_int')")
    finally:
        ext.execute("DROP TABLE IF EXISTS public.unreg_int CASCADE")


def test_premake_int_unqualified_name_raises(ext):
    """8.8: имя без схемы → ошибка."""
    with pytest.raises(Exception):
        ext.execute("SELECT partman_lite.premake_partitions('events_int')")
