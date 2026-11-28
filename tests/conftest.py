"""Test environment.

Settings are read at import time and refuse placeholder secrets, so the
variables are set before any `app` module is imported. Real values from a
developer's .env still win.
"""

import os

os.environ.setdefault("SECRET_KEY", "test-secret-key-" + "x" * 32)
os.environ.setdefault("IP_HASH_SALT", "test-ip-salt-" + "y" * 32)
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://bitamed:bitamed@localhost/bitamed")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
