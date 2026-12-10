"""Data loading modules."""

from tatoeforge.loaders.postgres_loader import PostgresLoader
from tatoeforge.loaders.sqlite_loader import SQLiteLoader

__all__ = ["SQLiteLoader", "PostgresLoader"]
