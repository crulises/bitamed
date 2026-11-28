# Changelog

All notable changes, newest first. Entries are added under Unreleased as topic
branches merge into `dev`, and stamped with a version by `make bump-patch`
(on dev) or `make bump-minor` / `make bump-major` (on release).

## [Unreleased]

### Added
- Authentication and permission layer: sessions, registration with admin approval, role matrix, audit log.

### Changed
- Pending registrations keep their data in real columns instead of a text field.
- The audit log is append-only at the database level.

### Fixed
- Requests now commit their transaction; failure audit rows survive the error.
- Client IP is no longer taken from a client-controlled header.
- Unhandled errors are logged and still carry the security headers.
- Logout requires the CSRF token.
