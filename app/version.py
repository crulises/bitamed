"""Application version, read from the VERSION file at the repository root.

One source of truth: the same file drives git tags (scripts/bump.sh), the
changelog and what /healthz reports, so the running app can always be matched
to a tag.
"""

from pathlib import Path

_VERSION_FILE = Path(__file__).resolve().parent.parent / "VERSION"


def get_version() -> str:
    try:
        return _VERSION_FILE.read_text().strip()
    except OSError:
        return "unknown"
