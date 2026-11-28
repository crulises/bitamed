import re

from app.version import get_version


def test_version_is_semver():
    assert re.fullmatch(r"\d+\.\d+\.\d+", get_version())
