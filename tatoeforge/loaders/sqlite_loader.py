"""SQLite database loader."""

import logging
import sqlite3
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Union

import pandas as pd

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

# Transparent, additive quality heuristic for ranking example sentences.
# Higher is better; range is roughly 0.0 - 6.0. It is deliberately simple and
# computed in SQL so a full refresh stays cheap on millions of rows. Signals:
#   * length band  - cloze/translation-friendly sentences are neither too short
#                    nor too long (peak at 4-12 word tokens).
#   * has audio    - a native-speaker recording is a strong quality signal.
#   * has translation - usable for translation challenges.
#   * attributed   - a contributor username is present.
#   * well-formed  - ends with terminal punctuation.
# Standard SQL only, so the same string is reused by the SQLite and Postgres
# loaders. ``substr(rtrim(text), length(rtrim(text)), 1)`` (positive indices)
# portably extracts the last non-space character.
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


class SQLiteLoader:
    """Load data into SQLite database."""

    def __init__(self, database_path: str = "tatoeba.db", num_processes: Optional[int] = None):
        """Initialize SQLite loader.

        Args:
            database_path: Path to SQLite database file
            num_processes: Number of processes for parallel loading (reserved)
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
        installed segmenters. Run this after installing the Chinese/Japanese/
        Vietnamese engines to re-tokenize without re-downloading Tatoeba data.
        """
        logger.info("Rebuilding sentence tokens from stored sentences")
        sentences = self.query("SELECT sentence_id, language, text FROM sentences")
        conn = self._connect()
        try:
            conn.execute("DELETE FROM sentence_tokens")
            conn.commit()
        finally:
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
            # Reset counts so re-runs cannot leave stale values on rows that
            # dropped out of the aggregates.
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
                SET translation_language = (
                    SELECT s.language FROM sentences s
                    WHERE s.sentence_id = links.translation_id
                )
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
        finally:
            conn.close()
        logger.info("Derived ranking columns refreshed")

    def query(self, sql: str, params: Optional[tuple] = None) -> pd.DataFrame:
        """Execute SQL query and return results as DataFrame."""
        conn = self._connect()
        try:
            if params:
                df = pd.read_sql_query(sql, conn, params=params)
            else:
                df = pd.read_sql_query(sql, conn)
            return df
        finally:
            conn.close()

    def _fetch_dicts(self, sql: str, params: Sequence[Any] = ()) -> List[Dict[str, Any]]:
        conn = self._connect(row_factory=True)
        try:
            cursor = conn.execute(sql, tuple(params))
            return [dict(row) for row in cursor.fetchall()]
        finally:
            conn.close()

    def get_sentences_by_language(self, language: str) -> pd.DataFrame:
        """Get all sentences for a specific language."""
        sql = "SELECT * FROM sentences WHERE language = ?"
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
        where = ["language = ?"]
        params: List[Any] = [language]
        if min_quality is not None:
            where.append("quality_score >= ?")
            params.append(float(min_quality))
        if require_audio:
            where.append("audio_count > 0")
        params.append(int(limit))
        sql = (
            "SELECT sentence_id, language, text, username, token_count, "
            "audio_count, translation_count, quality_score "
            "FROM sentences WHERE " + " AND ".join(where) +
            " ORDER BY RANDOM() LIMIT ?"
        )
        return self._fetch_dicts(sql, params)

    def get_tokens(self, sentence_id: int) -> List[Dict[str, Any]]:
        """Return ordered word tokens for a sentence (for display / cloze)."""
        return self._fetch_dicts(
            "SELECT token, normalized_token, position, char_start, char_end "
            "FROM sentence_tokens WHERE sentence_id = ? ORDER BY position",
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

        The candidate set is found via a subquery on ``sentence_tokens`` (driven
        by the ``(language, normalized_token, sentence_id)`` index), then joined
        to ``sentences`` for filtering and ranking. Results default to descending
        ``quality_score`` so the best example sentences come first.

        Args:
            words: A word or iterable of words to match (exact normalized tokens).
            language: Restrict to sentences in this language.
            target_language: Language to prefer for returned translations, and,
                with ``require_translation``, the language a translation must
                exist in.
            match_all: Require every query word (AND) vs. any word (OR).
            include_translations/include_audio/include_grammar: Attach extras.
            min_quality: Only sentences with ``quality_score >= min_quality``.
            min_tokens/max_tokens: Length band on ``token_count``.
            require_audio: Only sentences that have audio.
            require_translation: Only sentences that have a translation (in
                ``target_language`` if given).
            order_by: ``"quality"`` (default), ``"id"``, or ``"random"``.
            limit/offset: Pagination.
        """
        tokens = normalize_query_tokens(words, language=language)
        if not tokens:
            return []

        token_placeholders = ",".join(["?"] * len(tokens))

        # Inner query: resolve candidate sentence ids from the token index only.
        match_params: List[Any] = list(tokens)
        match_where = [f"st.normalized_token IN ({token_placeholders})"]
        if language:
            match_where.append("st.language = ?")
            match_params.append(language)
        match_having = ""
        if match_all and len(tokens) > 1:
            match_having = "HAVING COUNT(DISTINCT st.normalized_token) = ?"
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
            filters.append("s.quality_score >= ?")
            params.append(float(min_quality))
        if min_tokens is not None:
            filters.append("s.token_count >= ?")
            params.append(int(min_tokens))
        if max_tokens is not None:
            filters.append("s.token_count <= ?")
            params.append(int(max_tokens))
        if require_audio:
            filters.append("s.audio_count > 0")
        if require_translation:
            if target_language:
                filters.append(
                    "EXISTS (SELECT 1 FROM links l "
                    "WHERE l.sentence_id = s.sentence_id "
                    "AND l.translation_language = ?)"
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
            LIMIT ? OFFSET ?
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
        placeholders = ",".join(["?"] * len(unique_ids))
        params: List[Any] = list(unique_ids)
        language_clause = ""

        if target_language:
            language_clause = "AND s.language = ?"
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
        placeholders = ",".join(["?"] * len(unique_ids))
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
        placeholders = ",".join(["?"] * len(unique_ids))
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
            WHERE sentence_id = ?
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
        conn = sqlite3.connect(self.database_path)
        try:
            conn.execute("VACUUM")
        finally:
            conn.close()
        logger.info("Database optimization complete")
