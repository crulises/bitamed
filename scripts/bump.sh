#!/usr/bin/env bash
# Bump the project version, stamp the changelog, commit and tag.
#
#   scripts/bump.sh patch    only on dev      0.3.1 -> 0.3.2
#   scripts/bump.sh minor    only on release  0.3.2 -> 0.4.0
#   scripts/bump.sh major    only on release  0.4.0 -> 1.0.0
#
# Nothing is pushed. The branch check exists so a version number always says
# where the change was cut: patch numbers are dev testing, minor and major are
# releases.
set -euo pipefail
cd "$(dirname "$0")/.."

kind="${1:-}"
case "$kind" in
  patch) required=dev ;;
  minor|major) required=release ;;
  *) echo "usage: $0 patch|minor|major" >&2; exit 1 ;;
esac

branch=$(git rev-parse --abbrev-ref HEAD)
[ "$branch" = "$required" ] || { echo "a $kind bump runs on '$required', you are on '$branch'" >&2; exit 1; }
[ -z "$(git status --porcelain)" ] || { echo "working tree is not clean" >&2; exit 1; }

current=$(tr -d '[:space:]' < VERSION)
IFS=. read -r major minor patch <<< "$current"
case "$kind" in
  patch) patch=$((patch + 1)) ;;
  minor) minor=$((minor + 1)); patch=0 ;;
  major) major=$((major + 1)); minor=0; patch=0 ;;
esac
new="$major.$minor.$patch"

git rev-parse -q --verify "refs/tags/v$new" >/dev/null && { echo "tag v$new already exists" >&2; exit 1; }

echo "$new" > VERSION
python3 - "$new" <<'PY'
import datetime, pathlib, sys
version = sys.argv[1]
path = pathlib.Path("CHANGELOG.md")
text = path.read_text()
marker = "## [Unreleased]\n"
if marker not in text:
    sys.exit("CHANGELOG.md has no '## [Unreleased]' heading")
stamp = f"{marker}\n## [{version}] - {datetime.date.today().isoformat()}\n"
path.write_text(text.replace(marker, stamp, 1))
PY

git add VERSION CHANGELOG.md
git commit -q -m "chore: release v$new"
git tag -a "v$new" -m "v$new"
echo "v$new created on $branch (not pushed). To publish: git push origin $branch v$new"
