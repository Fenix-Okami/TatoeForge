"""Backend-independent loading and retrieval logic shared by the database loaders.

:class:`BaseLoader` holds everything the SQLite and PostgreSQL loaders have in
common: DataFrame preparation, tokenization, the ``load_*`` methods and the
retrieval queries. A backend only supplies its connection handling, its schema
(DDL), how a DataFrame is bulk-loaded, and its SQL parameter placeholder.
"""

import logging
from typing import Any, Dict, Iterable, List, Optional, Sequence, Union

import pandas as pd

from tatoeforge.extractors.tatoeba_audio import AUDIO_COLUMNS
from tatoeforge.utils.tokenizer import normalize_query_tokens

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

# Every table a loader manages, ordered so that dependants are dropped before
# the tables they reference.
MANAGED_TABLES = [
    "sentence_grammar_patterns",
    "grammar_patterns",
    "sentence_audio",
    "sentence_tokens",
    "user_languages",
    "tags",
    "links",
    "sentences",
]

# Transparent, additive quality heuristic for ranking example sentences.
# Higher is better; range is 0.0 - 7.5. It is deliberately simple and
# computed in SQL so a full refresh stays cheap on millions of rows. Signals:
#   * length band  - cloze/translation-friendly sentences are neither too short
#                    nor too long (peak at 4-12 word tokens).
#   * has audio    - a native-speaker recording is a strong quality signal.
#   * has translation - usable for translation challenges.
#   * attributed   - a contributor username is present.
#   * well-formed  - ends with terminal punctuation.
#   * author skill - the contributor's self-reported level in the language.
# Standard SQL only, so the same string is used by the SQLite and Postgres
# loaders and both backends rank example sentences identically.
# ``substr(rtrim(text), length(rtrim(text)), 1)`` (positive indices) portably
# extracts the last non-space character.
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

# (sentences column, child table) pairs whose per-sentence row counts are
# denormalized onto ``sentences`` by ``refresh_derived_columns``.
_DERIVED_COUNTS = [
    ("token_count", "sentence_tokens"),
    ("translation_count", "links"),
    ("audio_count", "sentence_audio"),
]


class BaseLoader:
    """Loading and retrieval logic shared by all database backends.

    Subclasses set :attr:`placeholder`, :attr:`_logger` and
    :attr:`_TRANSLATION_LANGUAGE_SQL`, and implement ``create_tables``,
    ``reset_tables``, ``load_dataframe``, ``refresh_derived_columns``,
    ``query``, ``_fetch_dicts`` and ``_delete_sentence_tokens``.
    """

    #: SQL parameter placeholder of the backend's DB-API driver.
    placeholder: str
    #: Logger of the concrete backend's module, so that records emitted by
    #: shared code keep that module's logger name.
    _logger: logging.Logger
    #: Statement that fills ``links.translation_language`` from ``sentences``.
    _TRANSLATION_LANGUAGE_SQL: str

    num_processes: int

    # --- backend hooks ------------------------------------------------------

    def create_tables(self) -> None:
        """Create database tables for Tatoeba data."""
        raise NotImplementedError

    def reset_tables(self) -> None:
        """Drop and recreate all managed tables."""
        raise NotImplementedError

    def load_dataframe(
        self,
        df: pd.DataFrame,
        table_name: str,
        if_exists: str = "append",
        chunksize: int = 1000,
    ) -> None:
        """Load a DataFrame into a database table."""
        raise NotImplementedError

    def refresh_derived_columns(self) -> None:
        """Recompute denormalized ranking columns from the loaded data."""
        raise NotImplementedError

    def query(self, sql: str, params: Optional[tuple] = None) -> pd.DataFrame:
        """Execute SQL query and return results as DataFrame."""
        raise NotImplementedError

    def _fetch_dicts(self, sql: str, params: Sequence[Any] = ()) -> List[Dict[str, Any]]:
        raise NotImplementedError

    def _delete_sentence_tokens(self) -> None:
        """Delete every row of ``sentence_tokens`` and commit."""
        raise NotImplementedError

    # --- loading ------------------------------------------------------------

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

    def load_sentences(self, sentences_df: pd.DataFrame, rebuild: bool = True) -> None:
        """Load sentences and regenerate exact-token lookup rows."""
        self._logger.info(f"Loading {len(sentences_df)} sentences")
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
                self._logger.warning(
                    "Parallel tokenization failed (%s); falling back to single process", exc
                )
        self._load_tokens_serial(rows, batch_size)

    def _load_token_records(self, records: List[Dict[str, Any]]) -> None:
        self.load_dataframe(pd.DataFrame(records, columns=TOKEN_COLUMNS), "sentence_tokens")

    def _load_tokens_serial(self, rows, batch_size: int = 100000) -> None:
        from tatoeforge.utils.tokenize_worker import tokenize_rows

        records: List[Dict[str, Any]] = []
        total = len(rows)
        for i in range(0, total, 20000):
            records.extend(tokenize_rows(rows[i:i + 20000]))
            self._logger.info("  tokenized %d/%d sentences", min(i + 20000, total), total)
            if len(records) >= batch_size:
                self._load_token_records(records)
                records = []
        if records:
            self._load_token_records(records)

    def _load_tokens_parallel(self, rows, nproc: int, batch_size: int = 100000) -> None:
        import multiprocessing as mp

        from tatoeforge.utils.tokenize_worker import tokenize_rows, worker_init

        n = len(rows)
        chunk = max(500, min(5000, (n // (nproc * 8)) or 1))
        tasks = [rows[i:i + chunk] for i in range(0, n, chunk)]
        self._logger.info("Tokenizing %d sentences across %d processes", n, nproc)
        ctx = mp.get_context("spawn")
        records: List[Dict[str, Any]] = []
        ntasks = len(tasks)
        done = 0
        with ctx.Pool(nproc, initializer=worker_init) as pool:
            for recs in pool.imap_unordered(tokenize_rows, tasks):
                done += 1
                records.extend(recs)
                if done % 20 == 0 or done == ntasks:
                    self._logger.info(
                        "  tokenized %d/%d chunks (%d processes)", done, ntasks, nproc
                    )
                if len(records) >= batch_size:
                    self._load_token_records(records)
                    records = []
        if records:
            self._load_token_records(records)

    def rebuild_tokens(self) -> None:
        """Regenerate sentence_tokens from stored sentences using the currently
        installed segmenters. Run this after installing the Chinese/Japanese/
        Vietnamese engines to re-tokenize without re-downloading Tatoeba data.
        """
        self._logger.info("Rebuilding sentence tokens from stored sentences")
        sentences = self.query("SELECT sentence_id, language, text FROM sentences")
        self._delete_sentence_tokens()
        self._load_sentence_tokens(sentences)
        self.refresh_derived_columns()
        self._logger.info("Token rebuild complete (%d sentences)", len(sentences))

    def load_links(self, links_df: pd.DataFrame) -> None:
        """Load translation links into database."""
        self._logger.info(f"Loading {len(links_df)} translation links")
        self.create_tables()
        links = self._prepare_dataframe(links_df, LINK_COLUMNS)
        self.load_dataframe(links, "links")

    def load_tags(self, tags_df: pd.DataFrame) -> None:
        """Load sentence tags into database."""
        self._logger.info(f"Loading {len(tags_df)} tags")
        self.create_tables()
        tags = self._prepare_dataframe(tags_df, TAG_COLUMNS)
        self.load_dataframe(tags, "tags")

    def load_sentence_audio(self, audio_df: pd.DataFrame) -> None:
        """Load sentence audio metadata into database."""
        self._logger.info(f"Loading {len(audio_df)} audio metadata rows")
        self.create_tables()
        audio = self._prepare_dataframe(
            audio_df, AUDIO_COLUMNS, {"source": "tatoeba", "status": "metadata"}
        )
        self.load_dataframe(audio, "sentence_audio")

    def load_grammar_patterns(self, grammar_patterns_df: pd.DataFrame) -> None:
        """Load grammar pattern definitions."""
        self._logger.info(f"Loading {len(grammar_patterns_df)} grammar patterns")
        self.create_tables()
        patterns = self._prepare_dataframe(grammar_patterns_df, GRAMMAR_PATTERN_COLUMNS)
        self.load_dataframe(patterns, "grammar_patterns")

    def load_sentence_grammar_patterns(self, sentence_grammar_df: pd.DataFrame) -> None:
        """Load sentence-to-grammar annotations."""
        self._logger.info(f"Loading {len(sentence_grammar_df)} sentence grammar annotations")
        self.create_tables()
        annotations = self._prepare_dataframe(sentence_grammar_df, SENTENCE_GRAMMAR_COLUMNS)
        self.load_dataframe(annotations, "sentence_grammar_patterns")

    def load_user_languages(self, user_languages_df: pd.DataFrame) -> None:
        """Load contributor language competence (skill levels) into database."""
        self._logger.info(f"Loading {len(user_languages_df)} user language rows")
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

    # --- derived columns ----------------------------------------------------

    def _refresh_statements(self) -> List[str]:
        """SQL statements that recompute the denormalized ranking columns.

        They populate ``sentences.char_length``/``token_count``/
        ``translation_count``/``audio_count``/``author_skill_level``/
        ``quality_score`` and ``links.translation_language``, and must run in
        this order inside one transaction.
        """
        statements = [
            # Reset counts so re-runs cannot leave stale values on rows that
            # dropped out of the aggregates.
            """
            UPDATE sentences
            SET char_length = LENGTH(text),
                token_count = 0,
                translation_count = 0,
                audio_count = 0,
                author_skill_level = NULL
            """
        ]
        statements.extend(
            f"""
            UPDATE sentences
            SET {column} = COALESCE(t.c, 0)
            FROM (
                SELECT sentence_id, COUNT(*) AS c
                FROM {table} GROUP BY sentence_id
            ) AS t
            WHERE t.sentence_id = sentences.sentence_id
            """
            for column, table in _DERIVED_COUNTS
        )
        statements.extend(
            [
                self._TRANSLATION_LANGUAGE_SQL,
                """
                UPDATE sentences
                SET author_skill_level = (
                    SELECT MAX(ul.skill_level) FROM user_languages ul
                    WHERE ul.username = sentences.username
                      AND ul.language = sentences.language
                )
                WHERE sentences.username IS NOT NULL
                """,
                f"UPDATE sentences SET quality_score = {QUALITY_SCORE_EXPR}",
            ]
        )
        return statements

    # --- retrieval ----------------------------------------------------------

    def _placeholders(self, count: int) -> str:
        """Comma-separated parameter placeholders for an ``IN (...)`` list."""
        return ",".join([self.placeholder] * count)

    def get_sentences_by_language(self, language: str) -> pd.DataFrame:
        """Get all sentences for a specific language."""
        sql = f"SELECT * FROM sentences WHERE language = {self.placeholder}"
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
        ph = self.placeholder
        where = [f"language = {ph}"]
        params: List[Any] = [language]
        if min_quality is not None:
            where.append(f"quality_score >= {ph}")
            params.append(float(min_quality))
        if require_audio:
            where.append("audio_count > 0")
        params.append(int(limit))
        sql = (
            "SELECT sentence_id, language, text, username, token_count, "
            "audio_count, translation_count, quality_score "
            "FROM sentences WHERE " + " AND ".join(where) +
            f" ORDER BY RANDOM() LIMIT {ph}"
        )
        return self._fetch_dicts(sql, params)

    def get_tokens(self, sentence_id: int) -> List[Dict[str, Any]]:
        """Return ordered word tokens for a sentence (for display / cloze)."""
        return self._fetch_dicts(
            "SELECT token, normalized_token, position, char_start, char_end "
            f"FROM sentence_tokens WHERE sentence_id = {self.placeholder} ORDER BY position",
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

        ph = self.placeholder

        # Inner query: resolve candidate sentence ids from the token index only.
        match_params: List[Any] = list(tokens)
        match_where = [f"st.normalized_token IN ({self._placeholders(len(tokens))})"]
        if language:
            match_where.append(f"st.language = {ph}")
            match_params.append(language)
        match_having = ""
        if match_all and len(tokens) > 1:
            match_having = f"HAVING COUNT(DISTINCT st.normalized_token) = {ph}"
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
            filters.append(f"s.quality_score >= {ph}")
            params.append(float(min_quality))
        if min_tokens is not None:
            filters.append(f"s.token_count >= {ph}")
            params.append(int(min_tokens))
        if max_tokens is not None:
            filters.append(f"s.token_count <= {ph}")
            params.append(int(max_tokens))
        if require_audio:
            filters.append("s.audio_count > 0")
        if require_translation:
            if target_language:
                filters.append(
                    "EXISTS (SELECT 1 FROM links l "
                    "WHERE l.sentence_id = s.sentence_id "
                    f"AND l.translation_language = {ph})"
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
            LIMIT {ph} OFFSET {ph}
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
        params: List[Any] = list(unique_ids)
        language_clause = ""

        if target_language:
            language_clause = f"AND s.language = {self.placeholder}"
            params.append(target_language)

        rows = self._fetch_dicts(
            f"""
            SELECT l.sentence_id AS source_sentence_id,
                   s.sentence_id, s.language, s.text, s.username, s.date_added, s.date_modified
            FROM links l
            JOIN sentences s ON s.sentence_id = l.translation_id
            WHERE l.sentence_id IN ({self._placeholders(len(unique_ids))})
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
        return self._fetch_grouped_by_sentence(
            sentence_ids,
            """
            SELECT source, audio_id, sentence_id, username, license, attribution_url,
                   download_url, local_path, downloaded_at, status
            FROM sentence_audio
            WHERE sentence_id IN ({placeholders})
            ORDER BY sentence_id, source, audio_id
            """,
        )

    def get_grammar_patterns_for_sentence(self, sentence_id: int) -> List[Dict[str, Any]]:
        """Get grammar annotations for a sentence."""
        return self.get_grammar_patterns_for_sentences([sentence_id]).get(sentence_id, [])

    def get_grammar_patterns_for_sentences(
        self,
        sentence_ids: Sequence[int],
    ) -> Dict[int, List[Dict[str, Any]]]:
        """Get grammar annotations grouped by sentence id."""
        return self._fetch_grouped_by_sentence(
            sentence_ids,
            """
            SELECT sgp.sentence_id, gp.pattern_id, gp.language, gp.name, gp.description,
                   gp.pattern_text, gp.source AS pattern_source, gp.metadata_json,
                   sgp.evidence_text, sgp.confidence, sgp.source AS annotation_source
            FROM sentence_grammar_patterns sgp
            JOIN grammar_patterns gp ON gp.pattern_id = sgp.pattern_id
            WHERE sgp.sentence_id IN ({placeholders})
            ORDER BY sgp.sentence_id, gp.pattern_id
            """,
        )

    def _fetch_grouped_by_sentence(
        self,
        sentence_ids: Sequence[int],
        sql_template: str,
    ) -> Dict[int, List[Dict[str, Any]]]:
        """Run a query selecting ``sentence_id`` for the given ids and group its
        rows by sentence id. ``{placeholders}`` in ``sql_template`` is replaced
        by one parameter placeholder per unique id.
        """
        if not sentence_ids:
            return {}

        unique_ids = list(dict.fromkeys(int(sentence_id) for sentence_id in sentence_ids))
        rows = self._fetch_dicts(
            sql_template.format(placeholders=self._placeholders(len(unique_ids))),
            unique_ids,
        )

        grouped = {sentence_id: [] for sentence_id in unique_ids}
        for row in rows:
            grouped.setdefault(int(row["sentence_id"]), []).append(row)

        return grouped

    def get_sentence_with_translations(self, sentence_id: int) -> Dict[str, Any]:
        """Get a sentence with its direct translations."""
        rows = self._fetch_dicts(
            f"""
            SELECT sentence_id, language, text, username, date_added, date_modified
            FROM sentences
            WHERE sentence_id = {self.placeholder}
            """,
            [sentence_id],
        )

        if not rows:
            return {}

        return {
            "sentence": rows[0],
            "translations": self.get_translations(sentence_id),
        }
