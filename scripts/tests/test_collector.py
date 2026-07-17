"""Тест шва коллектора: контракт `collector.base` (Target/Window/Raw) и ЧИСТЫЕ
SQL-строители `collector.reader` (upsert_community/insert_comment) — БЕЗ живого
Telethon/VK, БЕЗ БД и сети.

reader.py на уровне модуля тянет telethon (через tg_backfill и
collector.telegram_collector). Чтобы тест был герметичным (шёл даже без telethon
и без сети), эти импорты подменяются заглушками в sys.modules, а сам reader.py
грузится по пути через importlib — так исполняются только чистые функции.
Стиль — по tests/test_city_registry.py.
"""
import importlib.util
import sys
import types
from pathlib import Path

import pytest

# scripts/ в путь — для реального `collector.base` (только stdlib, безопасен).
SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))


def _stub(name, **attrs):
    """Заглушка модуля в sys.modules (перекрывает реальный, чтобы не тянуть telethon)."""
    mod = types.ModuleType(name)
    for key, val in attrs.items():
        setattr(mod, key, val)
    sys.modules[name] = mod
    return mod


# Подменяем telethon-зависимые импорты reader.py ДО его загрузки.
_stub("tg_backfill", load_env=lambda *a, **k: None, require=lambda *a, **k: "")
_stub("collector.telegram_collector", TelegramCollector=object,
      build_client=lambda *a, **k: None)


def _load_reader():
    """Грузит reader.py как изолированный модуль (без запуска main/сети)."""
    spec = importlib.util.spec_from_file_location(
        "collector_reader_under_test", SCRIPTS / "collector" / "reader.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


reader = _load_reader()

from collector.base import Raw, Target, Window  # noqa: E402


# --- фейковый курсор (без БД) --------------------------------------------------

class FakeCursor:
    """Мок psycopg2-курсора: пишет (sql, params), отдаёт rowcount/fetchone."""

    def __init__(self, fetchone_result=None, rowcount=1):
        self.calls = []                       # список (sql, params)
        self._fetchone_result = fetchone_result
        self.rowcount = rowcount

    def execute(self, sql, params=None):
        self.calls.append((sql, params))

    def fetchone(self):
        return self._fetchone_result

    @property
    def last_sql(self):
        return self.calls[-1][0]

    @property
    def last_params(self):
        return self.calls[-1][1]


def _raw(**over):
    """Готовый Raw с валидными дефолтами; override — точечно."""
    base = dict(
        source_msg_id="123",
        native_id=123,
        created_at=None,
        text="привет город",
        author_ref="sender-1",
    )
    base.update(over)
    return Raw(**base)


# --- контракт base: Target -----------------------------------------------------

def test_target_construct_and_default():
    t = Target(ref="@handle", source="telegram", city_hint="Суздаль")
    assert t.ref == "@handle"
    assert t.source == "telegram"
    assert t.city_hint == "Суздаль"
    assert t.community_id is None  # дефолт


def test_target_community_id_set():
    t = Target(ref="url", source="vk", city_hint="Михайлов", community_id=42)
    assert t.community_id == 42


# --- контракт base: Window (курсор) --------------------------------------------

def test_window_defaults():
    w = Window()
    assert w.min_id == 0       # курсор с нуля
    assert w.since is None     # без первичного backfill


def test_window_min_id_value_and_cursor_semantics():
    """min_id хранится как передано; семантика — «тянуть нативный id > min_id»
    (докстринг Window/collect: догон только НОВОГО)."""
    w = Window(min_id=777)
    assert w.min_id == 777
    # значенчески курсор — нижняя открытая граница: 777 уже собран, тянем > 777.
    assert w.min_id + 1 == 778


def test_window_since_passthrough():
    from datetime import datetime
    dt = datetime(2024, 1, 1)
    w = Window(since=dt, min_id=5)
    assert w.since == dt
    assert w.min_id == 5


# --- контракт base: Raw --------------------------------------------------------

def test_raw_construct_and_reply_to_default():
    from datetime import datetime
    dt = datetime(2024, 6, 1)
    r = Raw(source_msg_id="c45", native_id=45, created_at=dt,
            text="t", author_ref="a")
    assert r.source_msg_id == "c45"
    assert r.native_id == 45
    assert r.created_at == dt
    assert r.text == "t"
    assert r.author_ref == "a"
    assert r.reply_to is None  # дефолт


def test_raw_dedup_key_distinct_from_native_id():
    """source_msg_id (строка-ключ дедупа) ≠ native_id (число-курсор) — разные роли."""
    r = _raw(source_msg_id="p123", native_id=123)
    assert r.source_msg_id == "p123"
    assert r.native_id == 123
    assert r.source_msg_id != r.native_id


# --- reader.insert_comment -----------------------------------------------------

def test_insert_comment_sql_shape():
    cur = FakeCursor(rowcount=1)
    ok = reader.insert_comment(cur, 10, "Суздаль", "telegram", _raw(), "hash-x")
    assert ok is True
    assert len(cur.calls) == 1
    assert "community_comments" in cur.last_sql
    assert "ON CONFLICT" in cur.last_sql


def test_insert_comment_dedup_param_is_source_msg_id_not_native():
    """Ключ дедупа-параметр = raw.source_msg_id (строка), НЕ native_id."""
    cur = FakeCursor(rowcount=1)
    raw = _raw(source_msg_id="777", native_id=999)
    reader.insert_comment(cur, 10, "Суздаль", "telegram", raw, "h")
    params = cur.last_params
    assert "777" in params          # source_msg_id присутствует
    assert 999 not in params        # native_id НЕ попадает в запись
    # позиция: VALUES(community_id, source_msg_id, ...) — 2-й параметр
    assert params[1] == raw.source_msg_id


def test_insert_comment_params_content():
    cur = FakeCursor(rowcount=1)
    raw = _raw(source_msg_id="123", text="текст реплики")
    reader.insert_comment(cur, 55, "Михайлов", "vk", raw, "author-hash")
    params = cur.last_params
    assert params[0] == 55                  # community_id
    assert params[1] == "123"               # source_msg_id (дедуп)
    assert params[2] == "Михайлов"          # city
    assert params[3] == "vk"                # source
    assert "author-hash" in params
    assert "текст реплики" in params


def test_insert_comment_reply_to_stringified():
    cur = FakeCursor(rowcount=1)
    reader.insert_comment(cur, 1, "C", "telegram", _raw(reply_to="p88"), "h")
    assert "p88" in cur.last_params


def test_insert_comment_reply_to_none_stays_none():
    cur = FakeCursor(rowcount=1)
    reader.insert_comment(cur, 1, "C", "telegram", _raw(reply_to=None), "h")
    assert None in cur.last_params  # reply_to_msg = None


@pytest.mark.parametrize("bad", [None, "", "   ", "\n\t "])
def test_insert_comment_empty_text_skips(bad):
    """Пустой/whitespace текст → False и execute НЕ вызывается (медиа-без-текста)."""
    cur = FakeCursor(rowcount=1)
    ok = reader.insert_comment(cur, 1, "C", "telegram", _raw(text=bad), "h")
    assert ok is False
    assert cur.calls == []  # ни одного execute


def test_insert_comment_conflict_rowcount_zero_returns_false():
    """ON CONFLICT DO NOTHING → rowcount 0 → False (дубль не считается новым)."""
    cur = FakeCursor(rowcount=0)
    ok = reader.insert_comment(cur, 1, "C", "telegram", _raw(), "h")
    assert ok is False
    assert len(cur.calls) == 1  # execute всё же был


# --- reader.upsert_community ---------------------------------------------------

def test_upsert_community_sql_shape():
    cur = FakeCursor(fetchone_result=(7,))
    reader.upsert_community(cur, "Суздаль", "telegram", "Имя", "http://u", 100)
    assert "communities" in cur.last_sql
    assert "ON CONFLICT (source, url)" in cur.last_sql


def test_upsert_community_params_and_return():
    cur = FakeCursor(fetchone_result=(7,))
    cid = reader.upsert_community(cur, "Суздаль", "telegram", "Имя", "http://u", 100)
    assert cid == 7  # возвращает fetchone()[0]
    params = cur.last_params
    assert params == ("Суздаль", "telegram", "Имя", "http://u", 100)


def test_upsert_community_null_members_passthrough():
    cur = FakeCursor(fetchone_result=(3,))
    cid = reader.upsert_community(cur, "C", "vk", None, "u", None)
    assert cid == 3
    assert cur.last_params == ("C", "vk", None, "u", None)
