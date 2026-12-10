"""PostgreSQL database loader."""

import io
import logging
from typing import Any, Dict, List, Optional, Sequence

import pandas as pd

try:
    import psycopg2
    from psycopg2.extensions import connection
except ImportError:  # pragma: no cover - exercised only when optional dep is missing
    psycopg2 = None
    connection = Any

# The column lists and QUALITY_SCORE_EXPR are re-exported so they stay
# importable from this module.
from tatoeforge.loaders.base import (  # noqa: F401
    AUDIO_COLUMNS,
    GRAMMAR_PATTERN_COLUMNS,
    LINK_COLUMNS,
    MANAGED_TABLES,
    QUALITY_SCORE_EXPR,
    SENTENCE_COLUMNS,
    SENTENCE_GRAMMAR_COLUMNS,
    TAG_COLUMNS,
    TOKEN_COLUMNS,
    USER_LANGUAGE_COLUMNS,
    BaseLoader,
)
from tatoeforge.utils.env import parse_database_url

logger = logging.getLogger(__name__)


def _require_psycopg2() -> None:
    if psycopg2 is None:
        raise ImportError(
            "psycopg2-binary is required for PostgreSQL loading. "
            "Install project requirements before using PostgresLoader."
        )


class PostgresLoader(BaseLoader):
    """Load data into PostgreSQL database."""

    placeholder = "%s"
    _logger = logger
    _TRANSLATION_LANGUAGE_SQL = """
        UPDATE links
        SET translation_language = s.language
        FROM sentences s
        WHERE s.sentence_id = links.translation_id
    """

    def __init__(
        self,
        host: str = "localhost",
        port: int = 5432,
        database: str = "tatoeba",
        user: str = "postgres",
        password: str = "",
        num_processes: Optional[int] = None,
    ):
        """Initialize PostgreSQL loader."""
        self.connection_params = {
            "host": host,
            "port": port,
            "database": database,
            "user": user,
            "password": password,
        }
        self.num_processes = num_processes or 1

    @classmethod
    def from_url(cls, url: str, num_processes: Optional[int] = None) -> "PostgresLoader":
        """Build a loader from a PostgreSQL URL (e.g. ``POSTGRES_URL`` in .env)."""
        return cls(num_processes=num_processes, **parse_database_url(url))

    def _get_connection(self) -> connection:
        """Get database connection."""
        _require_psycopg2()
        return psycopg2.connect(**self.connection_params)

    def create_tables(self) -> None:
        """Create database tables for Tatoeba data."""
        conn = self._get_connection()
        cursor = conn.cursor()

        try:
            self._create_tables(cursor)
            conn.commit()
            logger.info("Database tables created successfully")
        except Exception as e:
            conn.rollback()
            logger.error(f"Error creating tables: {e}")
            raise
        finally:
            cursor.close()
            conn.close()

    def reset_tables(self) -> None:
        """Drop and recreate all managed tables."""
        conn = self._get_connection()
        cursor = conn.cursor()

        try:
            for table_name in MANAGED_TABLES:
                cursor.execute(f"DROP TABLE IF EXISTS {table_name} CASCADE")

            self._create_tables(cursor)
            conn.commit()
            logger.info("Database tables rebuilt successfully")
        except Exception as e:
            conn.rollback()
            logger.error(f"Error rebuilding tables: {e}")
            raise
        finally:
            cursor.close()
            conn.close()

    def _create_tables(self, cursor: Any) -> None:
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS sentences (
                sentence_id INTEGER PRIMARY KEY,
                language VARCHAR(10) NOT NULL,
                text TEXT NOT NULL,
                username VARCHAR(100),
                date_added TIMESTAMP,
                date_modified TIMESTAMP,
                char_length INTEGER NOT NULL DEFAULT 0,
                token_count INTEGER NOT NULL DEFAULT 0,
                translation_count INTEGER NOT NULL DEFAULT 0,
                audio_count INTEGER NOT NULL DEFAULT 0,
                quality_score DOUBLE PRECISION NOT NULL DEFAULT 0,
                author_skill_level INTEGER
            )
            """
        )
        cursor.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_sentences_language
            ON sentences(language)
            """
        )
        # Rank candidate example sentences within a language without a sort.
        cursor.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_sentences_lang_quality
            ON sentences(language, quality_score DESC, sentence_id)
            """
        )
        # Length-band filtering (e.g. cloze-friendly 4-12 token sentences).
        cursor.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_sentences_lang_tokens
            ON sentences(language, token_count)
            """
        )

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS sentence_tokens (
                sentence_id INTEGER NOT NULL,
                language VARCHAR(10) NOT NULL,
                token TEXT NOT NULL,
                normalized_token TEXT NOT NULL,
                position INTEGER NOT NULL,
                char_start INTEGER NOT NULL DEFAULT 0,
                char_end INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY (sentence_id) REFERENCES sentences(sentence_id)
            )
            """
        )
        # Primary vocabulary path: WHERE language = ? AND normalized_token IN (...).
        cursor.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_sentence_tokens_lookup
            ON sentence_tokens(language, normalized_token, sentence_id)
            """
        )
        # Language-agnostic lookups (word across all languages).
        cursor.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_sentence_tokens_norm
            ON sentence_tokens(normalized_token, sentence_id)
            """
        )
        cursor.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_sentence_tokens_sentence_id
            ON sentence_tokens(sentence_id)
            """
        )

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS links (
                id SERIAL PRIMARY KEY,
                sentence_id INTEGER NOT NULL,
                translation_id INTEGER NOT NULL,
                translation_language VARCHAR(10),
                FOREIGN KEY (sentence_id) REFERENCES sentences(sentence_id),
                FOREIGN KEY (translation_id) REFERENCES sentences(sentence_id)
            )
            """
        )
        cursor.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_links_sentence_id
            ON links(sentence_id)
            """
        )
        cursor.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_links_translation_id
            ON links(translation_id)
            """
        )
        # "Does sentence X have a translation in language Y?" for translation
        # challenges, answered from the index alone.
        cursor.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_links_source_translation_language
            ON links(sentence_id, translation_language)
            """
        )

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS tags (
                id SERIAL PRIMARY KEY,
                sentence_id INTEGER NOT NULL,
                tag_name VARCHAR(100) NOT NULL,
                FOREIGN KEY (sentence_id) REFERENCES sentences(sentence_id)
            )
            """
        )
        cursor.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_tags_sentence_id
            ON tags(sentence_id)
            """
        )

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS grammar_patterns (
                pattern_id TEXT PRIMARY KEY,
                language VARCHAR(10) NOT NULL,
                name TEXT NOT NULL,
                description TEXT,
                pattern_text TEXT,
                source TEXT,
                metadata_json TEXT
            )
            """
        )
        cursor.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_grammar_patterns_language
            ON grammar_patterns(language)
            """
        )

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS sentence_grammar_patterns (
                sentence_id INTEGER NOT NULL,
                pattern_id TEXT NOT NULL,
                evidence_text TEXT,
                confidence DOUBLE PRECISION,
                source TEXT,
                FOREIGN KEY (sentence_id) REFERENCES sentences(sentence_id),
                FOREIGN KEY (pattern_id) REFERENCES grammar_patterns(pattern_id)
            )
            """
        )
        cursor.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_sentence_grammar_sentence_id
            ON sentence_grammar_patterns(sentence_id)
            """
        )
        cursor.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_sentence_grammar_pattern_id
            ON sentence_grammar_patterns(pattern_id)
            """
        )

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS sentence_audio (
                source TEXT NOT NULL,
                audio_id TEXT NOT NULL,
                sentence_id INTEGER NOT NULL,
                username TEXT,
                license TEXT,
                attribution_url TEXT,
                download_url TEXT,
                local_path TEXT,
                downloaded_at TIMESTAMP,
                status VARCHAR(50) NOT NULL DEFAULT 'metadata',
                PRIMARY KEY (source, audio_id),
                FOREIGN KEY (sentence_id) REFERENCES sentences(sentence_id)
            )
            """
        )
        cursor.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_sentence_audio_sentence_id
            ON sentence_audio(sentence_id)
            """
        )

        # Contributor language competence (self-reported skill 0-5, 5 = native).
        # Powers the author-reputation term of the quality score.
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS user_languages (
                username VARCHAR(100),
                language VARCHAR(10),
                skill_level INTEGER,
                details TEXT
            )
            """
        )
        cursor.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_user_languages_user
            ON user_languages(username, language)
            """
        )
        cursor.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_user_languages_lang_skill
            ON user_languages(language, skill_level)
            """
        )

    def _engine(self):
        _require_psycopg2()

        from sqlalchemy import create_engine
        from sqlalchemy.engine import URL

        url = URL.create(
            "postgresql+psycopg2",
            username=self.connection_params["user"],
            password=self.connection_params["password"],
            host=self.connection_params["host"],
            port=self.connection_params["port"],
            database=self.connection_params["database"],
        )
        return create_engine(url)

    def load_dataframe(
        self,
        df: pd.DataFrame,
        table_name: str,
        if_exists: str = "append",
        chunksize: int = 10000,
    ) -> None:
        """Load a DataFrame into PostgreSQL using fast COPY (INSERT fallback)."""
        if df.empty:
            logger.info("No records to load into table '%s'", table_name)
            return

        logger.info("Loading %d records into table '%s' (COPY)", len(df), table_name)
        try:
            self._copy_dataframe(df, table_name)
            logger.info("Successfully loaded data into '%s'", table_name)
            return
        except Exception as e:
            logger.warning(
                "COPY into '%s' failed (%s); falling back to chunked INSERT", table_name, e
            )

        engine = self._engine()
        try:
            df.to_sql(
                table_name,
                engine,
                if_exists=if_exists,
                index=False,
                chunksize=chunksize,
                method="multi",
            )
            logger.info("Successfully loaded data into '%s'", table_name)
        finally:
            engine.dispose()

    def _copy_dataframe(self, df: pd.DataFrame, table_name: str, chunk_rows: int = 500000) -> None:
        """Bulk-load a DataFrame with PostgreSQL COPY (much faster than INSERT).

        Values are streamed as CSV; NaN/None are written as ``\\N`` and treated as
        SQL NULL. Progress is logged per chunk for large tables.
        """
        columns = ", ".join(f'"{c}"' for c in df.columns)
        copy_sql = f"COPY {table_name} ({columns}) FROM STDIN WITH (FORMAT csv, NULL '\\N')"
        total = len(df)
        conn = self._get_connection()
        try:
            cur = conn.cursor()
            for start in range(0, total, chunk_rows):
                part = df.iloc[start:start + chunk_rows]
                buf = io.StringIO()
                part.to_csv(buf, index=False, header=False, na_rep="\\N", lineterminator="\n")
                buf.seek(0)
                cur.copy_expert(copy_sql, buf)
                conn.commit()
                if total > chunk_rows:
                    logger.info(
                        "  COPY %s: %d/%d rows", table_name, min(start + chunk_rows, total), total
                    )
            cur.close()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def refresh_derived_columns(self) -> None:
        """Recompute denormalized ranking columns from the loaded data.

        Mirror of :meth:`SQLiteLoader.refresh_derived_columns`. Populates the
        denormalized ranking columns on ``sentences`` and ``links`` so retrieval
        can rank/filter without query-time recomputation. Idempotent.
        """
        logger.info("Refreshing derived ranking columns")
        conn = self._get_connection()
        cursor = conn.cursor()
        try:
            for statement in self._refresh_statements():
                cursor.execute(statement)
            conn.commit()
            logger.info("Derived ranking columns refreshed")
        except Exception as e:
            conn.rollback()
            logger.error(f"Error refreshing derived columns: {e}")
            raise
        finally:
            cursor.close()
            conn.close()

    def _delete_sentence_tokens(self) -> None:
        conn = self._get_connection()
        cur = conn.cursor()
        try:
            cur.execute("DELETE FROM sentence_tokens")
            conn.commit()
        finally:
            cur.close()
            conn.close()

    def query(self, sql: str, params: Optional[tuple] = None) -> pd.DataFrame:
        """Execute SQL query and return results as DataFrame."""
        conn = self._get_connection()
        try:
            return pd.read_sql_query(sql, conn, params=params or None)
        finally:
            conn.close()

    def _fetch_dicts(self, sql: str, params: Sequence[Any] = ()) -> List[Dict[str, Any]]:
        conn = self._get_connection()
        cursor = conn.cursor()
        try:
            cursor.execute(sql, tuple(params))
            columns = [description[0] for description in cursor.description]
            return [dict(zip(columns, row)) for row in cursor.fetchall()]
        finally:
            cursor.close()
            conn.close()

    def vacuum(self) -> None:
        """Optimize database (VACUUM command)."""
        logger.info("Running VACUUM to optimize database")
        conn = self._get_connection()
        conn.set_isolation_level(0)
        cursor = conn.cursor()
        try:
            cursor.execute("VACUUM ANALYZE")
            logger.info("Database optimization complete")
        finally:
            cursor.close()
            conn.close()
