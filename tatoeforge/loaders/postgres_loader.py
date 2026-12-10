"""PostgreSQL database loader."""

import logging
from typing import Any, Dict, Iterable, List, Optional, Sequence, Union

import pandas as pd

try:
    import psycopg2
    from psycopg2.extensions import connection
except ImportError:  # pragma: no cover - exercised only when optional dep is missing
    psycopg2 = None
    connection = Any

from tatoeforge.extractors.tatoeba_audio import AUDIO_COLUMNS
from tatoeforge.utils.tokenizer import normalize_query_tokens, tokenize_text

logger = logging.getLogger(__name__)


SENTENCE_COLUMNS = [
    "sentence_id",
    "language",
    "text",
    "username",
    "date_added",
    "date_modified",
]
LINK_COLUMNS = ["sentence_id", "translation_id"]
TAG_COLUMNS = ["sentence_id", "tag_name"]
TOKEN_COLUMNS = [
    "sentence_id",
    "language",
    "token",
    "normalized_token",
    "position",
    "char_start",
    "char_end",
]
USER_LANGUAGE_COLUMNS = ["username", "language", "skill_level", "details"]
GRAMMAR_PATTERN_COLUMNS = [
    "pattern_id",
    "language",
    "name",
    "description",
    "pattern_text",
    "source",
    "metadata_json",
]
SENTENCE_GRAMMAR_COLUMNS = [
    "sentence_id",
    "pattern_id",
    "evidence_text",
    "confidence",
    "source",
]

# See sqlite_loader.QUALITY_SCORE_EXPR. Kept in sync so both backends rank
# example sentences identically. Standard SQL, portable across SQLite/Postgres.
QUALITY_SCORE_EXPR = """
    (CASE
        WHEN token_count BETWEEN 4 AND 12 THEN 2.0
        WHEN token_count BETWEEN 3 AND 18 THEN 1.0
        ELSE 0.0
     END)
  + (CASE WHEN audio_count > 0 THEN 2.0 ELSE 0.0 END)
  + (CASE WHEN translation_count > 0 THEN 1.0 ELSE 0.0 END)
  + (CASE WHEN username IS NOT NULL AND username <> '' THEN 0.5 ELSE 0.0 END)
  + (CASE
        WHEN substr(rtrim(text), length(rtrim(text)), 1)
             IN ('.', '!', '?', '。', '！', '？', '…') THEN 0.5
        ELSE 0.0
     END)
  + (CASE
        WHEN author_skill_level >= 5 THEN 1.5
        WHEN author_skill_level = 4 THEN 0.75
        ELSE 0.0
     END)
"""


class PostgresLoader:
    """Load data into PostgreSQL database."""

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
        from tatoeforge.utils.env import parse_database_url

        return cls(num_processes=num_processes, **parse_database_url(url))

    def _get_connection(self) -> connection:
        """Get database connection."""
        if psycopg2 is None:
            raise ImportError(
                "psycopg2-binary is required for PostgreSQL loading. "
                "Install project requirements before using PostgresLoader."
            )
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
            for table_name in [
                "sentence_grammar_patterns",
                "grammar_patterns",
                "sentence_audio",
                "sentence_tokens",
                "user_languages",
                "tags",
                "links",
                "sentences",
            ]:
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

    def _prepare_dataframe(
        self,
        df: pd.DataFrame,
        columns: Sequence[str],
        defaults: Optional[Dict[str, Any]] = None,
    ) -> pd.DataFrame:
        defaults = defaults or {}
        prepared = df.copy()

        for column in columns:
            if column not in prepared.columns:
                prepared[column] = defaults.get(column)

        for column, default in defaults.items():
            if column in prepared.columns:
                prepared[column] = prepared[column].where(pd.notnull(prepared[column]), default)

        prepared = prepared[list(columns)]
        return prepared.where(pd.notnull(prepared), None)

    def _engine(self):
        if psycopg2 is None:
            raise ImportError(
                "psycopg2-binary is required for PostgreSQL loading. "
                "Install project requirements before using PostgresLoader."
            )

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
        import io

        columns = ", ".join('"{}"'.format(c) for c in df.columns)
        copy_sql = "COPY {} ({}) FROM STDIN WITH (FORMAT csv, NULL '\\N')".format(
            table_name, columns
        )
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

    def load_sentences(self, sentences_df: pd.DataFrame, rebuild: bool = True) -> None:
        """Load sentences and regenerate exact-token lookup rows."""
        logger.info(f"Loading {len(sentences_df)} sentences")
        if rebuild:
            self.reset_tables()
        else:
            self.create_tables()

        sentences = self._prepare_dataframe(sentences_df, SENTENCE_COLUMNS)
        self.load_dataframe(sentences, "sentences")
        self._load_sentence_tokens(sentences)

    def _load_sentence_tokens(self, sentences_df: pd.DataFrame, batch_size: int = 100000) -> None:
        """Generate and load word tokens, parallelising across processes when
        ``num_processes > 1`` (tokenization is the CPU-bound step, especially for
        Chinese/Japanese/Vietnamese segmenters)."""
        rows = list(
            sentences_df[["sentence_id", "language", "text"]].itertuples(index=False, name=None)
        )
        nproc = int(self.num_processes or 1)
        if nproc > 1 and len(rows) > 20000:
            try:
                self._load_tokens_parallel(rows, nproc, batch_size)
                return
            except Exception as exc:
                logger.warning(
                    "Parallel tokenization failed (%s); falling back to single process", exc
                )
        self._load_tokens_serial(rows, batch_size)

    def _load_tokens_serial(self, rows, batch_size: int = 100000) -> None:
        from tatoeforge.utils.tokenize_worker import tokenize_rows

        records: List[Dict[str, Any]] = []
        total = len(rows)
        for i in range(0, total, 20000):
            records.extend(tokenize_rows(rows[i:i + 20000]))
            logger.info("  tokenized %d/%d sentences", min(i + 20000, total), total)
            if len(records) >= batch_size:
                self.load_dataframe(pd.DataFrame(records, columns=TOKEN_COLUMNS), "sentence_tokens")
                records = []
        if records:
            self.load_dataframe(pd.DataFrame(records, columns=TOKEN_COLUMNS), "sentence_tokens")

    def _load_tokens_parallel(self, rows, nproc: int, batch_size: int = 100000) -> None:
        import multiprocessing as mp

        from tatoeforge.utils.tokenize_worker import tokenize_rows, worker_init

        n = len(rows)
        chunk = max(500, min(5000, (n // (nproc * 8)) or 1))
        tasks = [rows[i:i + chunk] for i in range(0, n, chunk)]
        logger.info("Tokenizing %d sentences across %d processes", n, nproc)
        ctx = mp.get_context("spawn")
        records: List[Dict[str, Any]] = []
        ntasks = len(tasks)
        done = 0
        with ctx.Pool(nproc, initializer=worker_init) as pool:
            for recs in pool.imap_unordered(tokenize_rows, tasks):
                done += 1
                records.extend(recs)
                if done % 20 == 0 or done == ntasks:
                    logger.info("  tokenized %d/%d chunks (%d processes)", done, ntasks, nproc)
                if len(records) >= batch_size:
                    self.load_dataframe(
                        pd.DataFrame(records, columns=TOKEN_COLUMNS), "sentence_tokens"
                    )
                    records = []
        if records:
            self.load_dataframe(pd.DataFrame(records, columns=TOKEN_COLUMNS), "sentence_tokens")

    def rebuild_tokens(self) -> None:
        """Regenerate sentence_tokens from stored sentences using the currently
        installed segmenters (mirror of SQLiteLoader.rebuild_tokens)."""
        logger.info("Rebuilding sentence tokens from stored sentences")
        sentences = self.query("SELECT sentence_id, language, text FROM sentences")
        conn = self._get_connection()
        cur = conn.cursor()
        try:
            cur.execute("DELETE FROM sentence_tokens")
            conn.commit()
        finally:
            cur.close()
            conn.close()
        self._load_sentence_tokens(sentences)
        self.refresh_derived_columns()
        logger.info("Token rebuild complete (%d sentences)", len(sentences))

    def load_links(self, links_df: pd.DataFrame) -> None:
        """Load translation links into database."""
        logger.info(f"Loading {len(links_df)} translation links")
        self.create_tables()
        links = self._prepare_dataframe(links_df, LINK_COLUMNS)
        self.load_dataframe(links, "links")

    def load_tags(self, tags_df: pd.DataFrame) -> None:
        """Load sentence tags into database."""
        logger.info(f"Loading {len(tags_df)} tags")
        self.create_tables()
        tags = self._prepare_dataframe(tags_df, TAG_COLUMNS)
        self.load_dataframe(tags, "tags")

    def load_sentence_audio(self, audio_df: pd.DataFrame) -> None:
        """Load sentence audio metadata into database."""
        logger.info(f"Loading {len(audio_df)} audio metadata rows")
        self.create_tables()
        audio = self._prepare_dataframe(audio_df, AUDIO_COLUMNS, {"source": "tatoeba", "status": "metadata"})
        self.load_dataframe(audio, "sentence_audio")

    def load_grammar_patterns(self, grammar_patterns_df: pd.DataFrame) -> None:
        """Load grammar pattern definitions."""
        logger.info(f"Loading {len(grammar_patterns_df)} grammar patterns")
        self.create_tables()
        patterns = self._prepare_dataframe(grammar_patterns_df, GRAMMAR_PATTERN_COLUMNS)
        self.load_dataframe(patterns, "grammar_patterns")

    def load_sentence_grammar_patterns(self, sentence_grammar_df: pd.DataFrame) -> None:
        """Load sentence-to-grammar annotations."""
        logger.info(f"Loading {len(sentence_grammar_df)} sentence grammar annotations")
        self.create_tables()
        annotations = self._prepare_dataframe(sentence_grammar_df, SENTENCE_GRAMMAR_COLUMNS)
        self.load_dataframe(annotations, "sentence_grammar_patterns")

    def load_user_languages(self, user_languages_df: pd.DataFrame) -> None:
        """Load contributor language competence (skill levels) into database."""
        logger.info(f"Loading {len(user_languages_df)} user language rows")
        self.create_tables()
        prepared = self._prepare_dataframe(user_languages_df, USER_LANGUAGE_COLUMNS)
        prepared["skill_level"] = (
            pd.to_numeric(prepared["skill_level"], errors="coerce").astype("Int64")
        )
        prepared = prepared.where(pd.notnull(prepared), None)
        # Drop rows lacking a username/language: they can't join to a sentence's
        # author and would violate the user_languages NOT NULL columns.
        prepared = prepared[prepared["username"].notna() & prepared["language"].notna()]
        self.load_dataframe(prepared, "user_languages")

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
            cursor.execute(
                """
                UPDATE sentences
                SET char_length = LENGTH(text),
                    token_count = 0,
                    translation_count = 0,
                    audio_count = 0,
                    author_skill_level = NULL
                """
            )
            cursor.execute(
                """
                UPDATE sentences
                SET token_count = COALESCE(t.c, 0)
                FROM (
                    SELECT sentence_id, COUNT(*) AS c
                    FROM sentence_tokens GROUP BY sentence_id
                ) AS t
                WHERE t.sentence_id = sentences.sentence_id
                """
            )
            cursor.execute(
                """
                UPDATE sentences
                SET translation_count = COALESCE(t.c, 0)
                FROM (
                    SELECT sentence_id, COUNT(*) AS c
                    FROM links GROUP BY sentence_id
                ) AS t
                WHERE t.sentence_id = sentences.sentence_id
                """
            )
            cursor.execute(
                """
                UPDATE sentences
                SET audio_count = COALESCE(t.c, 0)
                FROM (
                    SELECT sentence_id, COUNT(*) AS c
                    FROM sentence_audio GROUP BY sentence_id
                ) AS t
                WHERE t.sentence_id = sentences.sentence_id
                """
            )
            cursor.execute(
                """
                UPDATE links
                SET translation_language = s.language
                FROM sentences s
                WHERE s.sentence_id = links.translation_id
                """
            )
            cursor.execute(
                """
                UPDATE sentences
                SET author_skill_level = (
                    SELECT MAX(ul.skill_level) FROM user_languages ul
                    WHERE ul.username = sentences.username
                      AND ul.language = sentences.language
                )
                WHERE sentences.username IS NOT NULL
                """
            )
            cursor.execute(f"UPDATE sentences SET quality_score = {QUALITY_SCORE_EXPR}")
            conn.commit()
            logger.info("Derived ranking columns refreshed")
        except Exception as e:
            conn.rollback()
            logger.error(f"Error refreshing derived columns: {e}")
            raise
        finally:
            cursor.close()
            conn.close()

    def query(self, sql: str, params: Optional[tuple] = None) -> pd.DataFrame:
        """Execute SQL query and return results as DataFrame."""
        conn = self._get_connection()
        try:
            if params:
                df = pd.read_sql_query(sql, conn, params=params)
            else:
                df = pd.read_sql_query(sql, conn)
            return df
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

    def get_sentences_by_language(self, language: str) -> pd.DataFrame:
        """Get all sentences for a specific language."""
        sql = "SELECT * FROM sentences WHERE language = %s"
        return self.query(sql, (language,))

    def list_languages(self) -> List[Dict[str, Any]]:
        """Return languages present in the corpus with sentence counts."""
        return self._fetch_dicts(
            "SELECT language, COUNT(*) AS sentence_count "
            "FROM sentences GROUP BY language ORDER BY sentence_count DESC"
        )

    def get_random_sentences(
        self,
        language: str,
        limit: int = 20,
        min_quality: Optional[float] = None,
        require_audio: bool = False,
    ) -> List[Dict[str, Any]]:
        """Return a random sample of sentences for a language."""
        where = ["language = %s"]
        params: List[Any] = [language]
        if min_quality is not None:
            where.append("quality_score >= %s")
            params.append(float(min_quality))
        if require_audio:
            where.append("audio_count > 0")
        params.append(int(limit))
        sql = (
            "SELECT sentence_id, language, text, username, token_count, "
            "audio_count, translation_count, quality_score "
            "FROM sentences WHERE " + " AND ".join(where) +
            " ORDER BY RANDOM() LIMIT %s"
        )
        return self._fetch_dicts(sql, params)

    def get_tokens(self, sentence_id: int) -> List[Dict[str, Any]]:
        """Return ordered word tokens for a sentence (for display / cloze)."""
        return self._fetch_dicts(
            "SELECT token, normalized_token, position, char_start, char_end "
            "FROM sentence_tokens WHERE sentence_id = %s ORDER BY position",
            [int(sentence_id)],
        )

    def get_sentences_by_vocabulary(
        self,
        words: Union[str, Sequence[str], Iterable[str]],
        language: Optional[str] = None,
        target_language: Optional[str] = None,
        match_all: bool = True,
        include_translations: bool = True,
        include_audio: bool = True,
        include_grammar: bool = True,
        min_quality: Optional[float] = None,
        min_tokens: Optional[int] = None,
        max_tokens: Optional[int] = None,
        require_audio: bool = False,
        require_translation: bool = False,
        order_by: str = "quality",
        limit: int = 100,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        """Return quality-ranked sentences containing exact vocabulary tokens.

        Mirror of :meth:`SQLiteLoader.get_sentences_by_vocabulary`; see that
        method for full argument documentation.
        """
        tokens = normalize_query_tokens(words, language=language)
        if not tokens:
            return []

        token_placeholders = ",".join(["%s"] * len(tokens))

        # Inner query: resolve candidate sentence ids from the token index only.
        match_params: List[Any] = list(tokens)
        match_where = [f"st.normalized_token IN ({token_placeholders})"]
        if language:
            match_where.append("st.language = %s")
            match_params.append(language)
        match_having = ""
        if match_all and len(tokens) > 1:
            match_having = "HAVING COUNT(DISTINCT st.normalized_token) = %s"
            match_params.append(len(tokens))

        match_sql = f"""
            SELECT st.sentence_id
            FROM sentence_tokens st
            WHERE {' AND '.join(match_where)}
            GROUP BY st.sentence_id
            {match_having}
        """

        # Outer query: filter and rank the candidate sentences.
        params: List[Any] = list(match_params)
        filters: List[str] = []
        if min_quality is not None:
            filters.append("s.quality_score >= %s")
            params.append(float(min_quality))
        if min_tokens is not None:
            filters.append("s.token_count >= %s")
            params.append(int(min_tokens))
        if max_tokens is not None:
            filters.append("s.token_count <= %s")
            params.append(int(max_tokens))
        if require_audio:
            filters.append("s.audio_count > 0")
        if require_translation:
            if target_language:
                filters.append(
                    "EXISTS (SELECT 1 FROM links l "
                    "WHERE l.sentence_id = s.sentence_id "
                    "AND l.translation_language = %s)"
                )
                params.append(target_language)
            else:
                filters.append("s.translation_count > 0")

        filter_sql = (" AND " + " AND ".join(filters)) if filters else ""

        order_sql = {
            "id": "s.sentence_id",
            "random": "RANDOM()",
            "quality": "s.quality_score DESC, s.sentence_id",
        }.get(order_by, "s.quality_score DESC, s.sentence_id")

        params.extend([int(limit), int(offset)])
        sql = f"""
            SELECT s.sentence_id, s.language, s.text, s.username,
                   s.date_added, s.date_modified,
                   s.char_length, s.token_count, s.translation_count,
                   s.audio_count, s.quality_score, s.author_skill_level
            FROM sentences s
            JOIN ({match_sql}) m ON m.sentence_id = s.sentence_id
            WHERE 1 = 1{filter_sql}
            ORDER BY {order_sql}
            LIMIT %s OFFSET %s
        """

        sentences = self._fetch_dicts(sql, params)
        sentence_ids = [int(sentence["sentence_id"]) for sentence in sentences]

        translations = (
            self.get_translations_for_sentences(sentence_ids, target_language=target_language)
            if include_translations
            else {}
        )
        audio = self.get_audio_for_sentences(sentence_ids) if include_audio else {}
        grammar = self.get_grammar_patterns_for_sentences(sentence_ids) if include_grammar else {}

        return [
            {
                "sentence": sentence,
                "translations": translations.get(int(sentence["sentence_id"]), []),
                "audio": audio.get(int(sentence["sentence_id"]), []),
                "grammar_patterns": grammar.get(int(sentence["sentence_id"]), []),
            }
            for sentence in sentences
        ]

    def get_translations(
        self,
        sentence_id: int,
        target_language: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Get direct translations for a sentence."""
        return self.get_translations_for_sentences([sentence_id], target_language).get(sentence_id, [])

    def get_translations_for_sentences(
        self,
        sentence_ids: Sequence[int],
        target_language: Optional[str] = None,
    ) -> Dict[int, List[Dict[str, Any]]]:
        """Get direct translations grouped by source sentence id."""
        if not sentence_ids:
            return {}

        unique_ids = list(dict.fromkeys(int(sentence_id) for sentence_id in sentence_ids))
        placeholders = ",".join(["%s"] * len(unique_ids))
        params: List[Any] = list(unique_ids)
        language_clause = ""

        if target_language:
            language_clause = "AND s.language = %s"
            params.append(target_language)

        rows = self._fetch_dicts(
            f"""
            SELECT l.sentence_id AS source_sentence_id,
                   s.sentence_id, s.language, s.text, s.username, s.date_added, s.date_modified
            FROM links l
            JOIN sentences s ON s.sentence_id = l.translation_id
            WHERE l.sentence_id IN ({placeholders})
            {language_clause}
            ORDER BY l.sentence_id, s.language, s.sentence_id
            """,
            params,
        )

        grouped = {sentence_id: [] for sentence_id in unique_ids}
        for row in rows:
            source_sentence_id = int(row.pop("source_sentence_id"))
            grouped.setdefault(source_sentence_id, []).append(row)

        return grouped

    def get_audio_for_sentence(self, sentence_id: int) -> List[Dict[str, Any]]:
        """Get audio metadata for a sentence."""
        return self.get_audio_for_sentences([sentence_id]).get(sentence_id, [])

    def get_audio_for_sentences(self, sentence_ids: Sequence[int]) -> Dict[int, List[Dict[str, Any]]]:
        """Get audio metadata grouped by sentence id."""
        if not sentence_ids:
            return {}

        unique_ids = list(dict.fromkeys(int(sentence_id) for sentence_id in sentence_ids))
        placeholders = ",".join(["%s"] * len(unique_ids))
        rows = self._fetch_dicts(
            f"""
            SELECT source, audio_id, sentence_id, username, license, attribution_url,
                   download_url, local_path, downloaded_at, status
            FROM sentence_audio
            WHERE sentence_id IN ({placeholders})
            ORDER BY sentence_id, source, audio_id
            """,
            unique_ids,
        )

        grouped = {sentence_id: [] for sentence_id in unique_ids}
        for row in rows:
            grouped.setdefault(int(row["sentence_id"]), []).append(row)

        return grouped

    def get_grammar_patterns_for_sentence(self, sentence_id: int) -> List[Dict[str, Any]]:
        """Get grammar annotations for a sentence."""
        return self.get_grammar_patterns_for_sentences([sentence_id]).get(sentence_id, [])

    def get_grammar_patterns_for_sentences(
        self,
        sentence_ids: Sequence[int],
    ) -> Dict[int, List[Dict[str, Any]]]:
        """Get grammar annotations grouped by sentence id."""
        if not sentence_ids:
            return {}

        unique_ids = list(dict.fromkeys(int(sentence_id) for sentence_id in sentence_ids))
        placeholders = ",".join(["%s"] * len(unique_ids))
        rows = self._fetch_dicts(
            f"""
            SELECT sgp.sentence_id, gp.pattern_id, gp.language, gp.name, gp.description,
                   gp.pattern_text, gp.source AS pattern_source, gp.metadata_json,
                   sgp.evidence_text, sgp.confidence, sgp.source AS annotation_source
            FROM sentence_grammar_patterns sgp
            JOIN grammar_patterns gp ON gp.pattern_id = sgp.pattern_id
            WHERE sgp.sentence_id IN ({placeholders})
            ORDER BY sgp.sentence_id, gp.pattern_id
            """,
            unique_ids,
        )

        grouped = {sentence_id: [] for sentence_id in unique_ids}
        for row in rows:
            grouped.setdefault(int(row["sentence_id"]), []).append(row)

        return grouped

    def get_sentence_with_translations(self, sentence_id: int) -> Dict[str, Any]:
        """Get a sentence with its direct translations."""
        rows = self._fetch_dicts(
            """
            SELECT sentence_id, language, text, username, date_added, date_modified
            FROM sentences
            WHERE sentence_id = %s
            """,
            [sentence_id],
        )

        if not rows:
            return {}

        return {
            "sentence": rows[0],
            "translations": self.get_translations(sentence_id),
        }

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
