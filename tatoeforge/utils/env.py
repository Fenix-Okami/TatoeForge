"""Environment / .env helpers for database configuration.

TatoeForge reads a PostgreSQL connection string from ``POSTGRES_URL`` (either in
the process environment or a ``.env`` file) so the pipeline can write to a
project database without hardcoding credentials. Supports plain
``postgresql://`` / ``postgres://`` and SQLAlchemy-style
``postgresql+psycopg2://`` URLs.
"""

import os
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import unquote, urlparse


def load_env_file(path: str = ".env") -> Dict[str, str]:
    """Parse a simple ``KEY=VALUE`` .env file into a dict.

    Blank lines and ``#`` comments are ignored; surrounding quotes on values are
    stripped. Missing files return an empty mapping. Does not mutate os.environ.
    """
    values: Dict[str, str] = {}
    p = Path(path)
    if not p.exists():
        return values
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key:
            values[key] = val
    return values


def resolve_database_url(
    explicit: Optional[str] = None,
    env_var: str = "POSTGRES_URL",
    env_file: str = ".env",
) -> Optional[str]:
    """Resolve a database URL from, in priority order: an explicit argument, the
    process environment, then a ``.env`` file. Returns ``None`` if unset."""
    if explicit:
        return explicit
    if os.environ.get(env_var):
        return os.environ[env_var]
    return load_env_file(env_file).get(env_var)


def parse_database_url(url: str) -> Dict[str, Any]:
    """Parse a PostgreSQL URL into loader/psycopg2 connection parameters.

    Returns a dict with ``host``, ``port``, ``database``, ``user``, ``password``.
    """
    parsed = urlparse(url)
    if not parsed.scheme.startswith(("postgresql", "postgres")):
        raise ValueError(f"Unsupported database URL scheme: {parsed.scheme!r}")
    return {
        "host": parsed.hostname or "localhost",
        "port": parsed.port or 5432,
        "database": (parsed.path or "").lstrip("/") or "tatoeba",
        "user": unquote(parsed.username) if parsed.username else "postgres",
        "password": unquote(parsed.password) if parsed.password else "",
    }
