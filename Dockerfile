# Образ БД для тестов partman-lite.
# Extension чисто SQL (без C): копируем .control и скрипт версии
# в стандартную директорию расширений PostgreSQL 16.
FROM postgres:16

COPY partman_lite.control   /usr/share/postgresql/16/extension/
COPY sql/partman_lite--1.0.sql /usr/share/postgresql/16/extension/
