# Changelog

All notable changes, newest first. Entries are added under Unreleased as topic
branches merge into `dev`, and stamped with a version by `make bump-patch`
(on dev) or `make bump-minor` / `make bump-major` (on release).

## [Unreleased]

## [0.0.1] - 2026-11-28

### Added
- `make` entry point: setup, migrate, seed, bootstrap, admin creation, demo data, backup and restore test.
- Operator CLI (`python -m app.cli`): legal texts (draft v0.1.0 in es, pt, en), instance admin, demo data.
- Version in `/healthz`, branches dev / release / main, bump targets and CI.
- Authentication and permission layer: sessions, registration with admin approval, role matrix, audit log.

### Changed
- Pending registrations keep their data in real columns instead of a text field.
- The audit log is append-only at the database level.

### Fixed
- Backups can be restored: `normalize_label` no longer depends on search_path.
- Requests now commit their transaction; failure audit rows survive the error.
- Client IP is no longer taken from a client-controlled header.
- Unhandled errors are logged and still carry the security headers.
- Logout requires the CSRF token.
