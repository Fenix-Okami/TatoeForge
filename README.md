# TatoeForge

An ETL (Extract, Transform, Load) pipeline for [Tatoeba](https://tatoeba.org) data with multiprocessing support. TatoeForge uses the `tatoebatools` library to extract sentence data, saves it to Parquet format indexed by language and sentence ID, applies optional quality filtering, and loads it into either SQLite or PostgreSQL databases.

## Features

- **Extract**: Download and extract Tatoeba sentences, links, and tags using `tatoebatools`
- **Transform**: Save data to Parquet format with language-based partitioning and indexing
- **Load**: Load data into SQLite or PostgreSQL databases
- **Vocabulary Retrieval**: Query sentences by normalized exact-token vocabulary matches
- **Quality Ranking**: Precomputed per-sentence `quality_score` ranks example sentences (length band, audio, translations, punctuation, author reputation)
- **Contributor Reputation**: Scores sentences higher when the author is a native/advanced speaker of the language, using Tatoeba `user_languages` skill levels
- **Cloze-ready Tokens**: Token character offsets stored for exact in-place blanking
- **Multilingual Segmentation**: Word segmentation for Chinese (HanLP/jieba), Japanese (SudachiPy), and Vietnamese (underthesea) so vocabulary lookup works in languages without word spaces
- **Translations**: Retrieve direct Tatoeba-linked translations by target language
- **Audio Metadata**: Extract Tatoeba audio metadata and optionally download reusable audio files
- **Grammar Placeholders**: Store curated grammar pattern annotations for later lookup
- **Multiprocessing**: Parallel processing for faster data transformation
- **Quality Filtering**: Optional filtering based on trusted quality sentence lists
- **Language Selection**: Extract and process specific languages
- **Configurable**: JSON-based configuration with CLI overrides

## Installation

### From source

```bash
git clone https://github.com/Fenix-Okami/TatoeForge.git
cd TatoeForge
pip install -e .
```

### Requirements

- Python 3.8+
- tatoebatools
- pandas
- pyarrow
- sqlalchemy and psycopg2-binary (for PostgreSQL support)

## Quick Start

### Basic Usage

Run the full ETL pipeline with default settings (SQLite database):

```bash
tatoeforge run
```

### Extract Specific Languages

Extract only English, French, and German sentences:

```bash
tatoeforge run --languages eng,fra,deu
```

### Using a Configuration File

Create a configuration file (see `config.example.json`) and run:

```bash
tatoeforge run --config my_config.json
```

## Configuration

### Configuration File

Create a JSON configuration file with the following structure:

```json
{
  "languages": ["eng", "fra", "deu"],
  "data_dir": "data",
  "output_dir": "output",
  "num_processes": 4,
  "extract_links": true,
  "extract_tags": true,
  "extract_audio": false,
  "download_audio": false,
  "audio_dir": "audio",
  "audio_reusable_only": true,
  "quality_filter": {
    "enabled": true,
    "file": "quality_sentences.txt"
  },
  "database": {
    "type": "sqlite",
    "path": "tatoeba.db"
  }
}
```

### Configuration Options

| Option | Description | Default |
|--------|-------------|---------|
| `languages` | List of language codes to extract | All languages |
| `data_dir` | Directory for downloaded data | `data` |
| `output_dir` | Directory for Parquet files | `output` |
| `num_processes` | Number of parallel processes | CPU count |
| `extract_links` | Extract translation links | `false` |
| `extract_tags` | Extract sentence tags | `false` |
| `extract_user_languages` | Extract contributor skill levels for author reputation | `true` |
| `extract_audio` | Extract Tatoeba audio metadata | `false` |
| `download_audio` | Download audio files during extraction | `false` |
| `audio_dir` | Directory for downloaded audio files | `audio` |
| `audio_reusable_only` | Download only audio rows with non-empty reusable license metadata | `true` |
| `quality_filter.enabled` | Enable quality filtering | `false` |
| `quality_filter.file` | Path to quality IDs file | - |
| `database.type` | Database type (`sqlite` or `postgres`) | `sqlite` |
| `database.path` | SQLite database path | `tatoeba.db` |
| `database.host` | PostgreSQL host | `localhost` |
| `database.port` | PostgreSQL port | `5432` |
| `database.database` | PostgreSQL database name | `tatoeba` |
| `database.user` | PostgreSQL username | `postgres` |
| `database.password` | PostgreSQL password | - |

### PostgreSQL Configuration

For PostgreSQL, use a configuration like `config.postgres.example.json`:

```json
{
  "database": {
    "type": "postgres",
    "host": "localhost",
    "port": 5432,
    "database": "tatoeba",
    "user": "postgres",
    "password": "your_password"
  }
}
```

### Using a `.env` file (POSTGRES_URL)

Instead of putting credentials in config JSON, you can point TatoeForge at a
PostgreSQL database with a `POSTGRES_URL` connection string in a `.env` file in
the project directory (see `.env.example`):

```
POSTGRES_URL=postgresql+psycopg2://user:password@localhost:5432/mydb
```

Then select PostgreSQL when running and the URL is picked up automatically:

```bash
# writes into the database named in POSTGRES_URL
tatoeforge run --languages eng --database-type postgres
```

Resolution order for the URL is: `--database-url` flag, then the `POSTGRES_URL`
environment variable, then the `.env` file (`--env-file` overrides the path).
Plain `postgresql://`, `postgres://`, and SQLAlchemy-style
`postgresql+psycopg2://` URLs are all accepted.

## CLI Commands

### Run Full Pipeline

```bash
tatoeforge run [options]
```

### Extract Only

Extract data and save to Parquet (no database loading):

```bash
tatoeforge extract --languages eng,spa,jpn
```

### Load Only

Load existing Parquet files into database:

```bash
tatoeforge load --languages eng,fra
```

### CLI Options

```
--config PATH              Path to JSON configuration file
--languages CODES          Comma-separated language codes
--output-dir DIR          Output directory for Parquet files
--data-dir DIR            Directory for downloaded data
--database-type TYPE      Database type (sqlite or postgres)
--database-path PATH      SQLite database path
--database-url URL        PostgreSQL URL (implies --database-type postgres)
--env-file PATH           Path to .env file providing POSTGRES_URL
--num-processes N         Number of processes
--quality-filter PATH     Path to quality IDs file
--extract-links           Extract translation links
--extract-tags            Extract sentence tags
--extract-audio           Extract Tatoeba audio metadata
--download-audio          Download audio files referenced by metadata
--audio-dir DIR           Directory for downloaded audio files
--audio-reusable-only     Download only rows with reusable license metadata
--include-unlicensed-audio Allow empty-license audio downloads
--force                   Re-run steps even if their Parquet outputs exist
--verbose                 Enable verbose logging
```

## Quality Filtering

To filter sentences by quality, create a text file with one sentence ID per line:

```
123456
234567
345678
...
```

Then enable it in your configuration:

```json
{
  "quality_filter": {
    "enabled": true,
    "file": "quality_sentences.txt"
  }
}
```

Or via CLI:

```bash
tatoeforge run --quality-filter quality_sentences.txt
```

## Data Structure

### Parquet Format

Data is saved in Parquet format with the following structure:

```
output/
├── sentences/
│   ├── eng.parquet
│   ├── fra.parquet
│   └── deu.parquet
├── links/
│   └── ...
└── tags/
    └── ...
```

Each Parquet file is:
- Indexed by sentence_id
- Compressed with Snappy
- Optimized for columnar queries

### Database Schema

#### Sentences Table

| Column | Type | Description |
|--------|------|-------------|
| sentence_id | INTEGER | Primary key |
| language | TEXT/VARCHAR | Language code |
| text | TEXT | Sentence text |
| username | TEXT/VARCHAR | Contributor username |
| date_added | TEXT/TIMESTAMP | Date added |
| date_modified | TEXT/TIMESTAMP | Date modified |
| char_length | INTEGER | Character length (precomputed) |
| token_count | INTEGER | Word-token count (precomputed) |
| translation_count | INTEGER | Number of linked translations (precomputed) |
| audio_count | INTEGER | Number of audio recordings (precomputed) |
| author_skill_level | INTEGER | Author's declared skill in this language (0-5, 5 = native) |
| quality_score | REAL | Ranking score, higher = better example sentence |

#### Links Table

| Column | Type | Description |
|--------|------|-------------|
| id | INTEGER | Primary key |
| sentence_id | INTEGER | Source sentence |
| translation_id | INTEGER | Translation sentence |
| translation_language | TEXT/VARCHAR | Language of the translation (denormalized for fast filtering) |

#### Tags Table

| Column | Type | Description |
|--------|------|-------------|
| id | INTEGER | Primary key |
| sentence_id | INTEGER | Tagged sentence |
| tag_name | TEXT/VARCHAR | Tag name |

#### Sentence Tokens Table

Generated from sentence text for fast exact-token lookup.

| Column | Type | Description |
|--------|------|-------------|
| sentence_id | INTEGER | Source sentence |
| language | TEXT/VARCHAR | Language code |
| token | TEXT | Original normalized-form token text |
| normalized_token | TEXT | NFKC + casefold lookup token |
| position | INTEGER | Token position in the sentence |
| char_start | INTEGER | Start character offset of the token (for cloze blanking) |
| char_end | INTEGER | End character offset of the token (for cloze blanking) |

#### Grammar Tables

`grammar_patterns` stores curated pattern definitions. `sentence_grammar_patterns` links sentences to patterns with optional evidence text, confidence, and source metadata.

#### Sentence Audio Table

Stores Tatoeba audio metadata by `source` and `audio_id`, including sentence ID, contributor username, license, attribution URL, computed download URL, optional local path, download timestamp, and status.

#### User Languages Table

Stores contributor language competence from the Tatoeba `user_languages` export, used to score sentences by author reputation.

| Column | Type | Description |
|--------|------|-------------|
| username | TEXT/VARCHAR | Contributor username |
| language | TEXT/VARCHAR | Language code |
| skill_level | INTEGER | Self-reported skill (0-5, 5 = native speaker) |
| details | TEXT | Optional free-text detail from the profile |

## Quality Scoring and Ranking

TatoeForge is built to return *good* example sentences, not just any match. After a
load, `refresh_derived_columns()` (run automatically by the ETL) computes a
transparent, additive `quality_score` per sentence, stored and indexed so ranking
is free at query time. Signals:

| Signal | Points | Rationale |
|--------|--------|-----------|
| Length band (4-12 word tokens) | +2.0 | Cloze/translation-friendly; not too short or long |
| Length band (3-18 word tokens) | +1.0 | Acceptable fallback band |
| Has audio | +2.0 | A native-speaker recording is a strong quality signal |
| Has a translation | +1.0 | Usable for translation challenges |
| Attributed author | +0.5 | A known contributor is present |
| Ends with terminal punctuation | +0.5 | Well-formed sentence |
| **Native author (skill 5)** | **+1.5** | Written by a native speaker of the language |
| **Advanced author (skill 4)** | **+0.75** | Written by an advanced speaker |

Author reputation is data-driven: a sentence's `username` is matched against the
`user_languages` skill levels for the sentence's language, so prolific native
contributors (for example Charles Kelly / "CK" in English) surface naturally
without hardcoding names.

### Retrieving quality example sentences

`get_sentences_by_vocabulary()` finds sentences via the token index, then ranks
and filters them:

```python
from tatoeforge.loaders import SQLiteLoader

loader = SQLiteLoader('tatoeba.db')
results = loader.get_sentences_by_vocabulary(
    'cat',                 # a word, or a list of words
    language='eng',
    target_language='fra', # preferred language for returned translations
    min_tokens=4, max_tokens=12,   # length band
    require_audio=False,
    require_translation=True,      # only sentences translatable into target_language
    min_quality=3.0,               # drop weak examples
    order_by='quality',            # 'quality' (default), 'id', or 'random'
    limit=20,
)
for r in results:
    s = r['sentence']
    print(s['quality_score'], s['text'])
    # r['translations'], r['audio'], r['grammar_patterns'] are attached
```

## Language Segmentation (Chinese, Japanese, Vietnamese)

Vocabulary lookup relies on splitting sentences into words. English, Spanish, and
other space-delimited languages tokenize on whitespace, but Chinese, Japanese, and
Vietnamese need real word segmentation (a Chinese sentence has no spaces, and
Vietnamese puts spaces between *syllables*, not words). TatoeForge routes those
languages to dedicated segmenters:

| Language | Code | Segmenter (primary → fallback) |
|----------|------|--------------------------------|
| Chinese | `cmn` | HanLP (neural) → jieba → whitespace |
| Japanese | `jpn` | SudachiPy (SplitMode A) → Janome → whitespace |
| Vietnamese | `vie` | underthesea → whitespace |
| English / Spanish / other | `eng`/`spa`/… | whitespace |

These engines are **optional dependencies**. Install them with the extras or the
segmentation requirements file:

```bash
pip install -e ".[segmentation]"
# or a subset:
pip install -e ".[zh]" ".[ja]" ".[vi]"
# or:
pip install -r requirements-segmentation.txt
```

If an engine is not installed, TatoeForge logs a warning once and falls back to
whitespace splitting (so a Chinese load without HanLP still works, just at
clause granularity). Token character offsets always index the original sentence
text, so cloze blanking is exact regardless of language.

> **Install the segmenter *before* loading.** Tokens are generated at load time,
> so if jieba/HanLP/SudachiPy/underthesea are missing when you run `tatoeforge
> run`, Chinese/Japanese/Vietnamese sentences are stored as a single
> whole-clause token. If that happens, install the engines and re-tokenize in
> place (no re-download) with:
>
> ```bash
> pip install -e ".[segmentation]"
> tatoeforge retokenize --config config.aiko.json
> ```

## Performance and resumability

- **Parallel tokenization.** Word-token generation (the CPU-heavy step, especially
  for the Chinese/Japanese/Vietnamese segmenters) runs across processes when
  `num_processes > 1`. It uses the `spawn` start method (safe with torch/HanLP)
  and falls back to a single process on any error. Set it in config or with
  `--num-processes`:

  ```bash
  tatoeforge run --config config.aiko.json --num-processes 16
  ```

  There is a fixed startup cost (each worker loads its own segmenter), so the
  parallel path only engages for large loads; small loads stay single-process.

- **Skip completed steps.** `run`/`extract` skip any dataset whose Parquet output
  already exists, so a re-run after a crash doesn't re-download. Force a full
  re-extract with `--force`:

  ```bash
  tatoeforge run --config config.aiko.json          # resumes; skips finished extracts
  tatoeforge run --config config.aiko.json --force   # redo everything
  ```

- **Fix-ups without re-downloading:**

  ```bash
  tatoeforge retokenize --config config.aiko.json   # re-segment stored sentences
  tatoeforge refresh    --config config.aiko.json   # recompute quality_score / counts
  ```

## Web UI (sentence browser)

A tiny built-in web app lets you browse example sentences by language, tap a
sentence to see its segmented word tokens, and play its audio on request. It uses
only the Python standard library plus the existing loaders (no web framework).

```bash
# SQLite
python -m webapp.serve --database-path tatoeba.db

# PostgreSQL (reads POSTGRES_URL from .env, same as the ETL)
python -m webapp.serve --config config.aiko.json
```

Then open http://127.0.0.1:8000. Pick a non-English language, hit Shuffle for a
fresh random set, and click any card to reveal its tokens (Chinese/Japanese/
Vietnamese are shown as real segmented words), an optional English gloss, and — if
a recording exists — an audio player that loads and plays only when you press play
(never autoplays).

## Programmatic Usage

### Python API

```python
from tatoeforge import ETLPipeline
from tatoeforge.utils.config import Config

# Create configuration
config = Config.from_file('config.json')

# Initialize pipeline
pipeline = ETLPipeline(config)

# Run full ETL
pipeline.run(languages=['eng', 'fra'])

# Or run steps individually
pipeline.extract(languages=['eng', 'fra'])
pipeline.load(languages=['eng', 'fra'])
```

### Extract Only

```python
from tatoeforge.extractors import TatoebaExtractor

extractor = TatoebaExtractor(data_dir='data')
sentences_df = extractor.extract_sentences(languages=['eng', 'jpn'])
```

### Transform Only

```python
from tatoeforge.transformers import ParquetTransformer

transformer = ParquetTransformer(output_dir='output', num_processes=4)
transformer.save_by_language(sentences_df, dataset_name='sentences')
```

### Load Only

```python
from tatoeforge.loaders import SQLiteLoader

loader = SQLiteLoader(database_path='tatoeba.db')
loader.load_sentences(sentences_df)
```

## Performance

### Multiprocessing

TatoeForge uses multiprocessing for parallel data transformation. By default, it uses all available CPU cores. You can control this with:

```bash
tatoeforge run --num-processes 8
```

Or in configuration:

```json
{
  "num_processes": 8
}
```

### Memory Considerations

- Large datasets can consume significant memory
- Consider processing languages in batches
- Parquet format provides good compression ratios

## Examples

### Example 1: Extract English and Japanese sentences

```bash
tatoeforge run --languages eng,jpn --output-dir output/en-jp
```

### Example 2: Load existing Parquet files to PostgreSQL

```bash
tatoeforge load --config config.postgres.json --languages eng,fra,deu
```

### Example 3: Extract with quality filter

```bash
tatoeforge extract --languages eng --quality-filter trusted_sentences.txt
```

## Troubleshooting

### Connection Issues

If you encounter database connection issues:

- **SQLite**: Ensure the directory exists and you have write permissions
- **PostgreSQL**: Verify credentials and ensure the database is running

### Memory Issues

If processing large datasets causes memory issues:

- Reduce `num_processes`
- Process languages individually
- Use quality filtering to reduce dataset size

### Tatoeba Data Issues

If extraction fails:

- Ensure you have internet connectivity
- The `tatoebatools` library downloads data from Tatoeba
- Check the `tatoebatools` documentation for updates

## Contributing

Contributions are welcome! Please feel free to submit a Pull Request.

## License

This project is licensed under the Apache License 2.0 - see the [LICENSE](LICENSE) file for details.

## Acknowledgments

- [Tatoeba](https://tatoeba.org) for providing the language data
- [tatoebatools](https://github.com/LBeaudoux/tatoebatools) for the data extraction library

## Support

For issues, questions, or contributions, please visit the [GitHub repository](https://github.com/Fenix-Okami/TatoeForge).
