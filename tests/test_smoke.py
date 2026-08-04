"""Smoke-тест этапа 1: расширение устанавливается.

Цель: убедиться, что инфраструктура (Docker-образ с postgres:16,
копирование .control и sql-скрипта, фикстура подключения) работает,
а CREATE EXTENSION partman_lite регистрирует расширение.

Этот тест не проверяет функциональность — её добавляют этапы 2+.
"""
import pytest


def test_extension_installs(cur):
    cur.execute("CREATE EXTENSION IF NOT EXISTS partman_lite;")
    cur.execute(
        "SELECT extname FROM pg_extension WHERE extname = 'partman_lite';"
    )
    row = cur.fetchone()
    assert row is not None
    assert row[0] == "partman_lite"


def test_schema_exists(cur):
    """Схема partman_lite создаётся автоматически при включении расширения
    (указана в .control: schema = partman_lite)."""
    cur.execute("CREATE EXTENSION IF NOT EXISTS partman_lite;")
    cur.execute(
        "SELECT 1 FROM pg_namespace WHERE nspname = 'partman_lite';"
    )
    assert cur.fetchone() is not None
