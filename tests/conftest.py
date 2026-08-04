"""Pytest fixtures for partman-lite tests.

Подключение к PostgreSQL в Docker (postgres:16), поднимаемой через
`make test-up` (docker-compose). Параметры — из переменных окружения с дефолтами,
синхронными с docker-compose.yml.
"""
from __future__ import annotations

import os

import psycopg
import pytest

PG_HOST = os.environ.get("PG_HOST", "127.0.0.1")
PG_PORT = int(os.environ.get("PG_PORT", "55432"))
PG_DB = os.environ.get("PG_DB", "partman_test")
PG_USER = os.environ.get("PG_USER", "partman")
PG_PASSWORD = os.environ.get("PG_PASSWORD", "partman")

DSN = (
    f"host={PG_HOST} port={PG_PORT} dbname={PG_DB} "
    f"user={PG_USER} password={PG_PASSWORD}"
)


def db_connect(dbname: str = PG_DB, autocommit: bool = False) -> psycopg.Connection:
    """Открыть соединение с указанной БД."""
    conn = psycopg.connect(
        f"host={PG_HOST} port={PG_PORT} dbname={dbname} "
        f"user={PG_USER} password={PG_PASSWORD}"
    )
    conn.autocommit = autocommit
    return conn


@pytest.fixture
def conn() -> psycopg.Connection:
    """Соединение с тестовой БД, автокоммит для удобства DDL.

    Используется всеми тестами partman-lite.
    """
    connection = db_connect()
    connection.autocommit = True
    with connection:
        yield connection


@pytest.fixture
def cur(conn):
    """Курсор поверх соединения."""
    with conn.cursor() as cursor:
        yield cursor
