"""Main ETL pipeline orchestrator."""

import logging
from typing import Optional, List

from tatoeforge.extractors.tatoeba_extractor import TatoebaExtractor
from tatoeforge.transformers.parquet_transformer import ParquetTransformer
from tatoeforge.loaders.sqlite_loader import SQLiteLoader
from tatoeforge.loaders.postgres_loader import PostgresLoader
from tatoeforge.utils.config import Config
from tatoeforge.utils.quality_filter import QualityFilter

logger = logging.getLogger(__name__)


class ETLPipeline:
    """Main ETL pipeline for Tatoeba data processing."""

    def __init__(self, config: Optional[Config] = None):
        """Initialize ETL pipeline.
        
        Args:
            config: Configuration object (if None, uses defaults)
        """
        self.config = config or Config()
        
        # Initialize components
        self.extractor = TatoebaExtractor(data_dir=self.config.data_dir)
        self.transformer = ParquetTransformer(
            output_dir=self.config.output_dir,
            num_processes=self.config.num_processes
        )
        
        # Quality filter (optional)
        self.quality_filter: Optional[QualityFilter] = None
        if self.config.use_quality_filter:
            quality_file = self.config.get('quality_filter.file')
            if quality_file:
                self.quality_filter = QualityFilter.from_file(quality_file)
            else:
                logger.warning("Quality filter enabled but no file specified")
        
        # Database loader
        self.loader = self._initialize_loader()
        
    def _initialize_loader(self):
        """Initialize database loader based on configuration.
        
        Returns:
            Database loader (SQLite or PostgreSQL)
        """
        db_type = self.config.database_type.lower()
        db_config = self.config.database_config
        
        if db_type == 'postgres' or db_type == 'postgresql':
            from tatoeforge.utils.env import resolve_database_url

            db_url = resolve_database_url(
                explicit=self.config.database_url,
                env_file=self.config.env_file,
            )
            if db_url:
                logger.info("Initializing PostgreSQL loader from database URL")
                return PostgresLoader.from_url(
                    db_url, num_processes=self.config.num_processes
                )
            logger.info("Initializing PostgreSQL loader")
            return PostgresLoader(
                host=db_config.get('host', 'localhost'),
                port=db_config.get('port', 5432),
                database=db_config.get('database', 'tatoeba'),
                user=db_config.get('user', 'postgres'),
                password=db_config.get('password', ''),
                num_processes=self.config.num_processes
            )
        else:
            logger.info("Initializing SQLite loader")
            db_path = db_config.get('path', 'tatoeba.db')
            return SQLiteLoader(
                database_path=db_path,
                num_processes=self.config.num_processes
            )
    
    def extract(self, languages: Optional[List[str]] = None) -> None:
        """Extract data from Tatoeba.
        
        Args:
            languages: List of language codes to extract (None = config languages or all)
        """
        if languages is None:
            languages = self.config.languages
            
        force = self.config.force
        logger.info(
            f"Starting extraction for languages: {languages or 'all'}"
            + (" (force re-extract)" if force else "")
        )

        # Extract sentences (skip if already saved and not forcing)
        sentences_df = None
        if force or not self.transformer.dataset_exists("sentences"):
            sentences_df = self.extractor.extract_sentences(languages)
            if self.quality_filter:
                logger.info("Applying quality filter to sentences")
                sentences_df = self.quality_filter.filter_dataframe(sentences_df)
            logger.info("Saving sentences to Parquet format")
            self.transformer.save_by_language(sentences_df, dataset_name="sentences")
        else:
            logger.info("Skipping sentences extraction (already present; use --force to redo)")
        
        # Extract and save links if requested
        if self.config.get('extract_links', False):
            if force or not self.transformer.dataset_exists("links"):
                logger.info("Extracting translation links")
                links_df = self.extractor.extract_links(languages)
                if self.quality_filter:
                    logger.info("Filtering links to quality sentences")
                    links_df = links_df[
                        links_df['sentence_id'].isin(self.quality_filter.quality_sentence_ids) &
                        links_df['translation_id'].isin(self.quality_filter.quality_sentence_ids)
                    ]
                self.transformer.save_by_language(links_df, dataset_name="links")
            else:
                logger.info("Skipping links extraction (already present)")
        
        # Extract and save tags if requested
        if self.config.get('extract_tags', False):
            if force or not self.transformer.dataset_exists("tags"):
                logger.info("Extracting sentence tags")
                tags_df = self.extractor.extract_tags(languages)
                if self.quality_filter:
                    logger.info("Filtering tags to quality sentences")
                    tags_df = tags_df[
                        tags_df['sentence_id'].isin(self.quality_filter.quality_sentence_ids)
                    ]
                self.transformer.save_by_language(tags_df, dataset_name="tags")
            else:
                logger.info("Skipping tags extraction (already present)")

        # Extract and save contributor language competence (author reputation)
        if self.config.get('extract_user_languages', True):
            if force or not self.transformer.dataset_exists("user_languages"):
                logger.info("Extracting contributor language skill levels")
                user_lang_df = self.extractor.extract_user_languages(languages)
                self.transformer.save_dataframe(user_lang_df, dataset_name="user_languages")
            else:
                logger.info("Skipping user-languages extraction (already present)")

        # Extract and save audio metadata if requested
        if self.config.extract_audio or self.config.download_audio:
            if force or not self.transformer.dataset_exists("sentence_audio"):
                logger.info("Extracting sentence audio metadata")
                if sentences_df is None:
                    try:
                        sentences_df = self.transformer.load_parquet("sentences")
                    except FileNotFoundError:
                        sentences_df = None
                sentence_ids = (
                    set(sentences_df['sentence_id'].astype(int).tolist())
                    if sentences_df is not None else None
                )
                audio_df = self.extractor.extract_audio_metadata(
                    sentence_ids=sentence_ids,
                    download_audio=self.config.download_audio,
                    audio_dir=self.config.audio_dir,
                    reusable_only=self.config.audio_reusable_only,
                )
                self.transformer.save_dataframe(audio_df, dataset_name="sentence_audio")
            else:
                logger.info("Skipping audio extraction (already present)")
        
        logger.info("Extraction complete")
    
    def transform(self) -> None:
        """Transform data (already done during extraction with Parquet save)."""
        logger.info("Transform step - data already transformed during extraction")
    
    def load(self, languages: Optional[List[str]] = None) -> None:
        """Load data into database.
        
        Args:
            languages: List of language codes to load (None = load all available)
        """
        logger.info("Starting data load into database")
        
        # Get available languages if not specified
        if languages is None:
            languages = self.config.languages
            if not languages:
                languages = self.transformer.get_languages("sentences")
        
        logger.info(f"Loading data for languages: {languages or 'all'}")
        
        # Load sentences
        sentences_df = None
        if languages:
            sentences_dfs = []
            for lang in languages:
                try:
                    df = self.transformer.load_parquet("sentences", language=lang)
                    sentences_dfs.append(df)
                except FileNotFoundError:
                    logger.warning(f"No data found for language '{lang}'")
            
            if sentences_dfs:
                import pandas as pd
                sentences_df = pd.concat(sentences_dfs, ignore_index=True)
                self.loader.load_sentences(sentences_df)
        else:
            sentences_df = self.transformer.load_parquet("sentences")
            self.loader.load_sentences(sentences_df)

        if sentences_df is None or sentences_df.empty:
            logger.warning("No sentences loaded; skipping dependent datasets")
            return

        loaded_sentence_ids = set(sentences_df['sentence_id'].astype(int).tolist())
        
        # Load links if available
        try:
            links_df = self.transformer.load_parquet("links")
            links_df = links_df[
                links_df['sentence_id'].astype(int).isin(loaded_sentence_ids) &
                links_df['translation_id'].astype(int).isin(loaded_sentence_ids)
            ]
            self.loader.load_links(links_df)
        except FileNotFoundError:
            logger.info("No links data to load")
        
        # Load tags if available
        try:
            tags_df = self.transformer.load_parquet("tags")
            tags_df = tags_df[tags_df['sentence_id'].astype(int).isin(loaded_sentence_ids)]
            self.loader.load_tags(tags_df)
        except FileNotFoundError:
            logger.info("No tags data to load")

        # Load audio metadata if available
        try:
            audio_df = self.transformer.load_parquet("sentence_audio")
            audio_df = audio_df[audio_df['sentence_id'].astype(int).isin(loaded_sentence_ids)]
            self.loader.load_sentence_audio(audio_df)
        except FileNotFoundError:
            logger.info("No audio metadata to load")

        # Load optional grammar annotations if available
        try:
            grammar_patterns_df = self.transformer.load_parquet("grammar_patterns")
            self.loader.load_grammar_patterns(grammar_patterns_df)
        except FileNotFoundError:
            logger.info("No grammar pattern data to load")

        try:
            sentence_grammar_df = self.transformer.load_parquet("sentence_grammar_patterns")
            sentence_grammar_df = sentence_grammar_df[
                sentence_grammar_df['sentence_id'].astype(int).isin(loaded_sentence_ids)
            ]
            self.loader.load_sentence_grammar_patterns(sentence_grammar_df)
        except FileNotFoundError:
            logger.info("No sentence grammar annotations to load")
        
        # Load contributor language competence if available
        try:
            user_lang_df = self.transformer.load_parquet("user_languages")
            self.loader.load_user_languages(user_lang_df)
        except FileNotFoundError:
            logger.info("No user language data to load")

        # Recompute denormalized ranking columns (quality_score, counts,
        # translation_language) now that all datasets are loaded.
        logger.info("Refreshing derived ranking columns")
        self.loader.refresh_derived_columns()

        # Optimize database
        logger.info("Optimizing database")
        self.loader.vacuum()

        logger.info("Data load complete")
    
    def run(self, languages: Optional[List[str]] = None) -> None:
        """Run full ETL pipeline.
        
        Args:
            languages: List of language codes to process (None = config languages or all)
        """
        logger.info("=" * 60)
        logger.info("Starting TatoeForge ETL Pipeline")
        logger.info("=" * 60)
        
        try:
            # Extract
            self.extract(languages)
            
            # Transform (implicit in extract step)
            self.transform()
            
            # Load
            self.load(languages)
            
            logger.info("=" * 60)
            logger.info("ETL Pipeline completed successfully")
            logger.info("=" * 60)
            
        except Exception as e:
            logger.error(f"ETL Pipeline failed: {e}", exc_info=True)
            raise
