# bitamed. The single entry point for operating the project; CI only calls
# targets from here.

.PHONY: version bump-patch bump-minor bump-major changelog-draft lint ci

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

lint: ## Static checks (formatting is not enforced on existing files)
	ruff check app tests

# What CI runs. DATABASE_URL and REDIS_URL come from the CI services.
ci: lint
	alembic -c db/alembic.ini upgrade head
	TEST_DATABASE_URL="$$DATABASE_URL" pytest tests -q
