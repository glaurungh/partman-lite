# ─── partman-lite Makefile ───────────────────────────────────────────────────
# Двойное назначение:
#   1. PGXS — стандартная установка extension в окружении с pg_config
#      (make / make install).
#   2. Тесты в Docker — targets test / test-up / test-down / venv.
#
# Т.к. локально pg_config может отсутствовать, PGXS-блок «обмягчён»:
# команды установки работают только если доступен pg_config.

EXTENSION  = partman_lite
DATA       = sql/partman_lite--1.0.sql
PG_CONFIG ?= pg_config

# ─── Docker / тесты ──────────────────────────────────────────────────────────
# docker-compose v1 (1.29) вызывается через дефис; v2 — через пробел.
# Автоопределение, переопределяется через окружение: make DOCKER_COMPOSE=...
DOCKER_COMPOSE ?= $(shell command -v docker-compose >/dev/null 2>&1 && echo docker-compose || echo "docker compose")

.PHONY: test test-up test-down venv spec-validate clean install

# Полный прогон: поднять БД, создать venv, запустить pytest.
test: test-up venv
	.venv/bin/pytest -v

# Валидация OpenSpec-артефактов (specs + changes). Зелёный CI-гейт.
spec-validate:
	OPENSPEC_TELEMETRY=0 openspec validate --all --strict

test-up:
	$(DOCKER_COMPOSE) up -d --build

test-down:
	$(DOCKER_COMPOSE) down -v

venv:
	python3 -m venv .venv
	.venv/bin/pip install --upgrade pip
	.venv/bin/pip install -r requirements.txt

clean:
	rm -rf .venv __pycache__ tests/__pycache__ .pytest_cache

# ─── PGXS (работает только при наличии pg_config) ────────────────────────────
# Фолбэк: если pg_config недоступен, сборка/установка пропускаются.
install:
	@if command -v $(PG_CONFIG) >/dev/null 2>&1; then \
		PGXS=$$($(PG_CONFIG) --pgxs); \
		echo "Использую PGXS: $$PGXS"; \
		$(MAKE) -f "$$PGXS" install; \
	else \
		echo "pg_config не найден — установка через PGXS пропущена."; \
		echo "Для тестов используйте: make test (сборка внутри Docker-образа)."; \
	fi
