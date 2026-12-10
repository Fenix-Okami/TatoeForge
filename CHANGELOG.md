# Changelog

All notable changes to TatoeForge will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Changed
- Internal cleanup with no behaviour change: the SQLite and PostgreSQL loaders
  now share their common loading and retrieval code through
  `tatoeforge.loaders.base.BaseLoader`; dead code and duplicated blocks removed.
- `tqdm` is no longer listed in `requirements.txt` (it was never imported;
  `tatoebatools` still installs it).

### Added
- Parallel (multiprocessing, spawn) sentence tokenization for large loads, with
  single-process fallback; `--num-processes` / `num_processes` control it.
- Step-skipping in `extract`/`run`: datasets already saved to Parquet are skipped
  unless `--force` is given (resume a crashed run without re-downloading).
- `tatoeforge retokenize` (re-segment stored sentences in place) and
  `tatoeforge refresh` (recompute quality scores / counts) commands.
- `/api/health` reports quality-score coverage; the web UI shows the English
  translation on each card and a minimum-quality dial.
- Denormalized ranking columns on `sentences` (`char_length`, `token_count`,
  `translation_count`, `audio_count`, `author_skill_level`, `quality_score`) with
  supporting indexes for performant quality-ranked retrieval.
- `user_languages` table and extractor/loader support for contributor language
  skill levels (Tatoeba `user_languages` export).
- Contributor-reputation term in the quality score: native (skill 5) and advanced
  (skill 4) authors rank higher.
- `refresh_derived_columns()` finalize step on both loaders (wired into ETL load).
- Token character offsets (`char_start`/`char_end`) on `sentence_tokens` for
  in-place cloze blanking.
- `links.translation_language` (denormalized) with a
  `(sentence_id, translation_language)` index for fast "has translation in X".
- New retrieval options on `get_sentences_by_vocabulary`: `min_quality`,
  `min_tokens`, `max_tokens`, `require_audio`, `require_translation`, `order_by`.
- Pluggable per-language word segmentation (`tatoeforge/utils/segmenters.py`):
  Chinese via HanLP/jieba, Japanese via SudachiPy/Janome, Vietnamese via
  underthesea, with graceful whitespace fallback. Optional deps exposed as
  `[zh]`/`[ja]`/`[vi]`/`[segmentation]` extras and `requirements-segmentation.txt`.
- `tokenize_text(text, language)` and `normalize_query_tokens(words, language)` are
  language-aware; token generation and query normalization now pass the sentence
  language so vocabulary lookup works for Chinese/Japanese/Vietnamese.
- `config.aiko.json` targeting eng, cmn, jpn, spa, vie on PostgreSQL.
- `POSTGRES_URL` / `.env` database configuration (`--database-url`, `--env-file`,
  `PostgresLoader.from_url`).
- `.gitattributes` to normalize line endings (LF) across platforms.

### Fixed
- `user_languages` load no longer crashes on rows with a null username/language
  (they are dropped; the columns are now nullable).
- Extractor uses the current `tatoebatools` per-language API (`sentences_detailed`,
  `links`, `tags`, `user_languages`) and now captures `username`/dates.

### Changed
- `get_sentences_by_vocabulary` now resolves candidates via a covering token-index
  subquery and returns results ranked by `quality_score` (was ordered by id).

## [0.1.0] - 2025-10-10

### Added
- Initial release of TatoeForge
- ETL pipeline for Tatoeba data extraction, transformation, and loading
- Support for tatoebatools library integration
- Parquet format output with language-based indexing
- SQLite database loader with automatic schema creation
- PostgreSQL database loader with connection pooling
- Quality filtering based on trusted sentence ID lists
- Language selection (specific languages or all)
- Multiprocessing support for parallel data transformation
- JSON-based configuration system with CLI overrides
- Command-line interface with three modes:
  - `run`: Full ETL pipeline
  - `extract`: Extract data only
  - `load`: Load existing data
- Configuration file support (JSON format)
- Comprehensive documentation:
  - README with installation and usage
  - GETTING_STARTED guide with examples
  - ARCHITECTURE document with design details
  - QUICK_REFERENCE for common operations
- Example configuration files for SQLite and PostgreSQL
- Unit tests for configuration and quality filtering
- Example Python scripts demonstrating API usage
- Logging support with file and console output

### Features
- Extract sentences, translation links, and tags from Tatoeba
- Transform data to optimized Parquet format
- Load data into SQLite or PostgreSQL databases
- Filter by language codes (ISO 639-3)
- Filter by quality sentence IDs
- Parallel processing with configurable worker count
- Batch loading with configurable chunk sizes
- Automatic database optimization (VACUUM)
- Progress tracking and logging
- Error handling and recovery

### Technical Details
- Python 3.8+ support
- PyArrow for efficient Parquet operations
- Pandas for data manipulation
- psycopg2-binary for PostgreSQL support
- SQLAlchemy for database abstraction
- Multiprocessing module for parallel processing
- Snappy compression for Parquet files
- Dictionary encoding for string columns
- Indexed Parquet files for fast queries
- Foreign key constraints in database
- Indexed columns for optimized queries

[0.1.0]: https://github.com/Fenix-Okami/TatoeForge/releases/tag/v0.1.0
