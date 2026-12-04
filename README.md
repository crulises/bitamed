# bitamed

A shared medical logbook. Keeps scans and reports for the people in your
family, extracts what can be extracted, charts what is worth trending, and
lets you hand a doctor exactly the slice they need through a link and a PIN.

Not a medical device. It records and organizes; it does not interpret.

## Quickstart

Requires Docker Desktop (macOS) or Docker Engine under WSL2 (Windows).

```bash
make setup                                   # .env, containers, migrations, analytes, legal texts
make admin-crear EMAIL=you@example.com       # your instance admin (asks for a password)
make demo                                    # optional: fake data, demo-*@example.test / demo-password-123
```

- API docs and test console: http://localhost:8000/docs
- `make help` lists every target: `up`, `down`, `logs`, `psql`, `test`, `test-db`, `lint`, `backup`, `restore-test`, `demo-reset`.
- `make demo-reset` drops the development database and rebuilds it with demo data.
- SeaweedFS (S3, phase 1) is not started by `make up`; use `make up-all`, which also creates the buckets.
- `make up` also starts Mailpit: every mail the app sends in development is caught at http://localhost:8025.
- `make db-ui` starts Adminer, a web client for the database, at http://localhost:8080.
- `make ci-local` runs what GitHub CI runs; `make hooks` runs it before every push.
- Mail catcher: `docker compose --profile tools up -d mailpit` then http://localhost:8025
- Tailwind watch: `docker compose --profile frontend up -d css`

`db/schema.sql` is a regenerated reference of the full schema, not something
that gets executed; Alembic owns the migrations.

New migration:

```bash
docker compose exec app alembic -c db/alembic.ini revision -m "..." --rev-id 0006
make migrate
```

## Layout

```
app/            FastAPI application
  main.py         app factory, middleware
  auth/           sessions, roles, permission checks
  logbooks/       membership, invitations (routes still a stub)
  models/         SQLAlchemy models for the auth layer
  worker.py       arq WorkerSettings          (planned, phase 1)
  ingestion/      preprocessing, OCR, extraction (planned, phase 1)
  sharing/        token generation, PIN, scope  (planned, phase 3)
templates/      Jinja2 + HTMX
static/         Tailwind source and build output
db/
  schema.sql          full schema, commented (reference only, not executed)
  seed_analytes.sql   analyte vocabulary seed
  migrations/         Alembic version history
  alembic.ini
docs/
  GLOSSARY.md         domain terms in en / es / pt
```

## Principles

1. **The original file is the source of truth.** OCR text and extracted
   values are an index over it, never a replacement. Originals are never
   modified and never deleted, even when a document is.
2. **Nothing automatic is trusted.** Extracted observations sit in the review
   queue until a human editor confirms them against the document.
3. **Consent is per logbook and revocable.** Revoking it kills every active
   share, enforced by a database trigger rather than by good intentions.
4. **Every share is scoped, expiring, revocable and logged.**
5. **The system never interprets.** It shows values and the reference ranges
   the lab printed. It does not tell anyone what they mean.

## Status

Schema, development environment and the authentication and permission layer
(sessions, registration with admin approval, role matrix, audit log). Logbook
and invitation endpoints, ingestion and shares are not built yet.

Tests: `docker compose exec app pytest tests/ -q`. The database tests need a
disposable Postgres and are skipped unless `TEST_DATABASE_URL` is set.
