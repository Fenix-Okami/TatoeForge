"""Tests for .env / POSTGRES_URL database configuration."""

import os
import tempfile
import unittest
from pathlib import Path

from tatoeforge.utils.env import (
    load_env_file,
    parse_database_url,
    resolve_database_url,
)
from tatoeforge.loaders.postgres_loader import PostgresLoader


class TestEnvConfig(unittest.TestCase):
    def _write_env(self, text):
        d = tempfile.mkdtemp()
        p = Path(d) / ".env"
        p.write_text(text, encoding="utf-8")
        return str(p)

    def test_load_env_file(self):
        path = self._write_env(
            '# a comment\n'
            'POSTGRES_URL="postgresql://u:p@host:5555/db"\n'
            '\n'
            'OTHER=value\n'
        )
        env = load_env_file(path)
        self.assertEqual(env["POSTGRES_URL"], "postgresql://u:p@host:5555/db")
        self.assertEqual(env["OTHER"], "value")

    def test_load_env_file_missing(self):
        self.assertEqual(load_env_file("/no/such/.env"), {})

    def test_resolve_priority_explicit_over_env_over_file(self):
        path = self._write_env("POSTGRES_URL=postgresql://file/db\n")
        self.assertEqual(resolve_database_url("postgresql://explicit/db", env_file=path),
                         "postgresql://explicit/db")
        os.environ["POSTGRES_URL"] = "postgresql://osenv/db"
        try:
            self.assertEqual(resolve_database_url(env_file=path), "postgresql://osenv/db")
        finally:
            del os.environ["POSTGRES_URL"]
        self.assertEqual(resolve_database_url(env_file=path), "postgresql://file/db")

    def test_parse_sqlalchemy_style_url(self):
        params = parse_database_url("postgresql+psycopg2://admin:s3cret@localhost:35432/aiko")
        self.assertEqual(params, {
            "host": "localhost", "port": 35432, "database": "aiko",
            "user": "admin", "password": "s3cret",
        })

    def test_parse_url_url_encoded_password(self):
        params = parse_database_url("postgresql://admin:p%40ss%2Fword@db:5432/aiko")
        self.assertEqual(params["password"], "p@ss/word")

    def test_parse_url_rejects_non_postgres(self):
        with self.assertRaises(ValueError):
            parse_database_url("mysql://u:p@h/db")

    def test_from_url_builds_connection_params_without_connecting(self):
        loader = PostgresLoader.from_url("postgresql+psycopg2://admin:pw@localhost:35432/aiko")
        self.assertEqual(loader.connection_params["host"], "localhost")
        self.assertEqual(loader.connection_params["port"], 35432)
        self.assertEqual(loader.connection_params["database"], "aiko")
        self.assertEqual(loader.connection_params["user"], "admin")


if __name__ == "__main__":
    unittest.main()
