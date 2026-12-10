"""SQLite database loader."""

import logging
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import pandas as pd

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

logger = logging.getLogger(__name__)


class SQLiteLoader(BaseLoader):
    """Load data into SQLite database."""

    placeholder = "?"
    _logger = logger
    _TRANSLATION_LANGUAGE_SQL = """
        UPDATE links
        SET translation_language = (
            SELECT s.language FROM sentences s
            WHERE s.sentence_id = links.translation_id
        )
    """

    def __init__(self, database_path: str = "tatoeba.db", num_processes: Optional[int] = None):
        """Initialize SQLite loader.

        Args:
            database_path: Path to SQLite database file
            num_processes: Number of processes for parallel tokenization
        """
        self.database_path = Path(database_path)
        self.num_processes = num_processes or 1
        self._ensure_database()

    def _ensure_database(self) -> None:
        """Ensure database file and directory exist."""
        self.database_path.parent.mkdir(parents=True, exist_ok=True)

    def _connect(self, row_factory: bool = False) -> sqlite3.Connection:
        conn = sqlite3.connect(self.database_path)
        conn.execute("PRAGMA foreign_keys = ON")
        if row_factory:
            conn.row_factory = sqlite3.Row
        return conn

    def create_tables(self) -> None:
        """Create database tables for Tatoeba data."""
        conn = self._connect()
        try:
            self._create_tables(conn)
            conn.commit()
        finally:
            conn.close()

        logger.info("Database tables created successfully")

    def reset_tables(self) -> None:
        """Drop and recreate all managed tables."""
        conn = sqlite3.connect(self.database_path)
        try:
            conn.execute("PRAGMA foreign_keys = OFF")
            for table_name in MANAGED_TABLES:
                conn.execute(f"DROP TABLE IF EXISTS {table_name}")
            conn.commit()
        finally:
            conn.close()

        self.create_tables()

    def _create_tables(self, conn: sqlite3.Connection) -> None:
        cursor = conn.cursor()

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS sentences (
                sentence_id INTEGER PRIMARY KEY,
                language TEXT NOT NULL,
                text TEXT NOT NULL,
                username TEXT,
                date_added TEXT,
                date_modified TEXT,
                char_length INTEGER NOT NULL DEFAULT 0,
                token_count INTEGER NOT NULL DEFAULT 0,
                translation_count INTEGER NOT NULL DEFAULT 0,
                audio_count INTEGER NOT NULL DEFAULT 0,
                quality_score REAL NOT NULL DEFAULT 0,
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
                language TEXT NOT NULL,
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
        # Leading (language, normalized_token) lets the token index drive the join,
        # and the trailing sentence_id makes it covering for the id lookup.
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
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sentence_id INTEGER NOT NULL,
                translation_id INTEGER NOT NULL,
                translation_language TEXT,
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
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sentence_id INTEGER NOT NULL,
                tag_name TEXT NOT NULL,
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
                language TEXT NOT NULL,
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
                confidence REAL,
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
                downloaded_at TEXT,
                status TEXT NOT NULL DEFAULT 'metadata',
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
                username TEXT,
                language TEXT,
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

    def load_dataframe(
        self,
        df: pd.DataFrame,
        table_name: str,
        if_exists: str = "append",
        chunksize: int = 1000,
    ) -> None:
        """Load DataFrame into SQLite table."""
        if df.empty:
            logger.info("No records to load into table '%s'", table_name)
            return

        logger.info(f"Loading {len(df)} records into table '{table_name}'")

        conn = self._connect()
        try:
            df.to_sql(
                table_name,
                conn,
                if_exists=if_exists,
                index=False,
                chunksize=chunksize,
                method="multi",
            )
            logger.info(f"Successfully loaded data into '{table_name}'")
        except Exception as e:
            logger.error(f"Error loading data into '{table_name}': {e}")
            raise
        finally:
            conn.close()

    def refresh_derived_columns(self) -> None:
        """Recompute denormalized ranking columns from the loaded data.

        Populates ``sentences.char_length``/``token_count``/``translation_count``/
        ``audio_count``/``quality_score`` and ``links.translation_language`` so the
        retrieval path can rank and filter example sentences without recomputing
        anything at query time. Idempotent: run it once after a full load (the ETL
        does this automatically) or again after any incremental load.
        """
        logger.info("Refreshing derived ranking columns")
        conn = self._connect()
        try:
            cursor = conn.cursor()
            for statement in self._refresh_statements():
                cursor.execute(statement)
            conn.commit()
        finally:
            conn.close()
        logger.info("Derived ranking columns refreshed")

    def _delete_sentence_tokens(self) -> None:
        conn = self._connect()
        try:
            conn.execute("DELETE FROM sentence_tokens")
            conn.commit()
        finally:
            conn.close()

    def query(self, sql: str, params: Optional[tuple] = None) -> pd.DataFrame:
        """Execute SQL query and return results as DataFrame."""
        conn = self._connect()
        try:
            return pd.read_sql_query(sql, conn, params=params or None)
        finally:
            conn.close()

    def _fetch_dicts(self, sql: str, params: Sequence[Any] = ()) -> List[Dict[str, Any]]:
        conn = self._connect(row_factory=True)
        try:
            cursor = conn.execute(sql, tuple(params))
            return [dict(row) for row in cursor.fetchall()]
        finally:
            conn.close()

    def vacuum(self) -> None:
        """Optimize database (VACUUM command)."""
        logger.info("Running VACUUM to optimize database")
        conn = sqlite3.connect(self.database_path)
        try:
            conn.execute("VACUUM")
        finally:
            conn.close()
        logger.info("Database optimization complete")
