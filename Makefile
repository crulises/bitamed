# bitamed. The single entry point for operating the project; CI only calls
# targets from here. `make help` lists them.

SHELL := /bin/bash
COMPOSE := docker compose
APP := $(COMPOSE) exec -T app
DB := $(COMPOSE) exec -T db
DB_USER := bitamed
BACKUP_DIR ?= backups
# Tables whose row counts are recorded at backup time and checked on restore.
CONTEOS := user_account logbook membership observation audit_log

.PHONY: help env up up-all buckets db-ui down setup logs psql shell migrate seed bootstrap admin-crear \
        demo demo-reset test test-db lint ci ci-local hooks backup restore-test \
        version bump-patch bump-minor bump-major changelog-draft

help: ## List targets
	@grep -E '^[a-zA-Z_-]+:.*## ' $(MAKEFILE_LIST) | sed 's/:.*## /\t/' | column -t -s $$'\t'

# --- local stack ---------------------------------------------------------------

env: ## Create .env with generated secrets (never overwrites an existing one)
	@if [ -f .env ]; then echo ".env already exists"; else \
		cp .env.example .env; \
		sed -i.bak "s|^SECRET_KEY=.*|SECRET_KEY=$$(openssl rand -hex 32)|; s|^IP_HASH_SALT=.*|IP_HASH_SALT=$$(openssl rand -hex 32)|" .env && rm -f .env.bak; \
		echo ".env created with fresh secrets"; fi

up: env ## Start Postgres, Redis and the app (http://localhost:8000/docs). SeaweedFS is phase 1, see up-all
	$(COMPOSE) up -d db redis mailpit
	$(COMPOSE) up -d --build --no-deps app
	@echo "API docs: http://localhost:8000/docs   Mail inbox: http://localhost:8025"

up-all: env ## Also start SeaweedFS (S3) and create the buckets (needed from phase 1)
	$(COMPOSE) up -d --build
	$(MAKE) buckets

buckets: ## Create the S3 buckets in SeaweedFS (idempotent)
	$(APP) python -m app.cli buckets

db-ui: ## Start the Adminer web client for the database: http://localhost:8080
	$(COMPOSE) --profile tools up -d adminer
	@echo "Adminer: http://localhost:8080  (system PostgreSQL, server db, user bitamed, password bitamed, database bitamed)"

down: ## Stop everything (data volumes are kept)
	$(COMPOSE) down

setup: up migrate seed bootstrap ## First run: start, migrate, load analytes and legal texts
	@echo "Next: make admin-crear EMAIL=you@example.com   and optionally: make demo"

logs: ## Follow the app log
	$(COMPOSE) logs -f app

psql: ## Open psql on the development database
	$(COMPOSE) exec db psql -U $(DB_USER) -d bitamed

shell: ## Shell inside the app container
	$(COMPOSE) exec app bash

# --- database and bootstrap -----------------------------------------------------

migrate: ## Apply pending migrations
	$(APP) alembic -c db/alembic.ini upgrade head

seed: ## Load the analyte vocabulary (idempotent)
	$(DB) psql -U $(DB_USER) -d bitamed -v ON_ERROR_STOP=1 < db/seed_analytes.sql

bootstrap: ## Load the legal texts (idempotent). Registration needs them
	$(APP) python -m app.cli legal

admin-crear: ## Create or promote an instance admin: make admin-crear EMAIL=you@example.com [PASSWORD=...]
	@test -n "$(EMAIL)" || { echo "usage: make admin-crear EMAIL=<email> [PASSWORD=<password>]"; exit 1; }
	$(COMPOSE) exec app python -m app.cli admin "$(EMAIL)" $(if $(PASSWORD),--password "$(PASSWORD)")

demo: ## Load fake data (invented people only). Accounts demo-*@example.test
	$(APP) python -m app.cli demo

demo-reset: ## DROP the development database and rebuild it with demo data (YES=1 skips the prompt)
	@[ "$(YES)" = "1" ] || { read -r -p "This DROPS the development database. Continue? [y/N] " a; [ "$$a" = "y" ] || { echo aborted; exit 1; }; }
	$(DB) psql -U $(DB_USER) -d postgres -c "DROP DATABASE IF EXISTS bitamed WITH (FORCE)" -c "CREATE DATABASE bitamed"
	$(COMPOSE) exec -T redis redis-cli FLUSHDB
	$(MAKE) migrate seed bootstrap demo

# --- quality ---------------------------------------------------------------------

lint: ## Static checks (formatting is not enforced on existing files)
	$(APP) ruff check app tests

test: ## Unit tests (database tests are skipped)
	$(COMPOSE) exec -T -e PYTHONPATH= app pytest tests -q

test-db: ## Everything, including database tests, in a throwaway database
	@$(DB) psql -U $(DB_USER) -d postgres -c "DROP DATABASE IF EXISTS bitamed_test WITH (FORCE)" -c "CREATE DATABASE bitamed_test" >/dev/null
	@url="postgresql+asyncpg://bitamed:bitamed@db:5432/bitamed_test"; \
	$(COMPOSE) exec -T -e DATABASE_URL=$$url app alembic -c db/alembic.ini upgrade head >/dev/null && \
	$(COMPOSE) exec -T -e PYTHONPATH= -e TEST_DATABASE_URL=$$url app pytest tests -q; rc=$$?; \
	$(DB) psql -U $(DB_USER) -d postgres -c "DROP DATABASE IF EXISTS bitamed_test WITH (FORCE)" >/dev/null; exit $$rc

# What CI runs on a runner with Postgres and Redis services. DATABASE_URL and
# REDIS_URL come from the CI environment.
ci:
	ruff check app tests
	alembic -c db/alembic.ini upgrade head
	TEST_DATABASE_URL="$$DATABASE_URL" pytest tests -q

# The same checks GitHub runs, against the local containers.
ci-local: lint test-db ## Run locally what GitHub CI runs (lint and the full test suite)
	@echo "ci-local OK"

hooks: ## Install the pre-push hook that runs ci-local before every push
	git config core.hooksPath .githooks
	@echo "pre-push hook installed (skip once with: git push --no-verify)"

# --- backup ----------------------------------------------------------------------

backup: ## pg_dump to backups/bitamed-<date>.dump with row counts (folder is gitignored)
	@set -e; mkdir -p $(BACKUP_DIR); \
	f=$(BACKUP_DIR)/bitamed-$$(date +%Y%m%d-%H%M%S).dump; \
	$(DB) pg_dump -U $(DB_USER) -Fc --no-owner --no-privileges bitamed > "$$f"; \
	for t in $(CONTEOS); do echo "$$t $$($(DB) psql -U $(DB_USER) -d bitamed -tA -c "select count(*) from $$t")"; done > "$$f.conteos"; \
	echo "Backup: $$f ($$(du -h "$$f" | cut -f1))"; cat "$$f.conteos"

restore-test: ## Restore the latest backup into a TEMPORARY database and compare row counts
	@set -e; \
	f=$$(ls -1t $(BACKUP_DIR)/*.dump 2>/dev/null | head -1); \
	test -n "$$f" || { echo "no backups in $(BACKUP_DIR)/: run make backup"; exit 1; }; \
	tmp=bitamed_restore_test; \
	trap '$(DB) psql -U $(DB_USER) -d postgres -q -c "DROP DATABASE IF EXISTS $$tmp WITH (FORCE)" >/dev/null' EXIT; \
	$(DB) psql -U $(DB_USER) -d postgres -q -c "DROP DATABASE IF EXISTS $$tmp WITH (FORCE)" -c "CREATE DATABASE $$tmp"; \
	echo "Restoring $$f into $$tmp..."; \
	$(DB) pg_restore -U $(DB_USER) -d $$tmp --no-owner --exit-on-error < "$$f"; \
	ok=1; \
	while read -r t expected; do \
		real=$$($(DB) psql -U $(DB_USER) -d $$tmp -tA -c "select count(*) from $$t" </dev/null); \
		if [ "$$real" = "$$expected" ]; then echo "OK   $$t: $$real"; else echo "FAIL $$t: restored $$real, backup had $$expected"; ok=0; fi; \
	done < "$$f.conteos"; \
	[ $$ok = 1 ] && echo "Restore test OK" || { echo "Restore test FAILED"; exit 1; }

# --- versions --------------------------------------------------------------------

version: ## Print the current version
	@cat VERSION

bump-patch: ## dev only: 0.0.Z, a change worth testing. Stamps CHANGELOG, commits, tags
	@scripts/bump.sh patch

bump-minor: ## release only: 0.Y.0, a smaller release
	@scripts/bump.sh minor

bump-major: ## release only: X.0.0, a wider release
	@scripts/bump.sh major

changelog-draft: ## Commits since the last tag, to write the Unreleased entries from
	@git log "$$(git describe --tags --abbrev=0 2>/dev/null || git rev-list --max-parents=0 HEAD)"..HEAD --no-merges --pretty='- %s'
