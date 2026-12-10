"""Extractor for Tatoeba data using tatoebatools."""

import logging
import urllib.request
from pathlib import Path
from typing import Iterable, List, Optional

import pandas as pd

from tatoeforge.extractors.tatoeba_audio import (
    AUDIO_EXPORT_FILENAME,
    AUDIO_EXPORT_URL,
    download_audio_files,
    parse_audio_export,
)

logger = logging.getLogger(__name__)


def _get_tatoeba():
    """Import tatoebatools only when extraction actually needs it."""
    try:
        from tatoebatools import tatoeba
    except ImportError as exc:
        raise ImportError(
            "tatoebatools is required for Tatoeba extraction. "
            "Install project requirements before running extract/run commands."
        ) from exc
    return tatoeba


def _clean_username(value):
    """Normalize Tatoeba's null username markers to None."""
    if value in (None, "", "\\N"):
        return None
    return value


class TatoebaExtractor:
    """Extract data from Tatoeba using tatoebatools library.

    tatoebatools exposes one iterator per weekly-export table, and each iterator
    is scoped to a language (links to a language pair). We therefore iterate over
    the requested languages explicitly rather than over a single global table.
    """

    def __init__(self, data_dir: str = "data"):
        """Initialize Tatoeba extractor.

        Args:
            data_dir: Directory to store downloaded data
        """
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)

    def _resolve_languages(self, languages: Optional[List[str]]) -> List[str]:
        if languages:
            return list(languages)
        return list(_get_tatoeba().all_languages)

    def extract_sentences(self, languages: Optional[List[str]] = None) -> pd.DataFrame:
        """Extract sentences (with contributor + dates) from Tatoeba.

        Uses the ``sentences_detailed`` export so that ``username`` and dates are
        available for quality scoring and author-reputation ranking.

        Args:
            languages: Language codes to extract (e.g. ['eng', 'cmn']). If None,
                all languages supported by Tatoeba are used.

        Returns:
            DataFrame: sentence_id, language, text, username, date_added, date_modified
        """
        tatoeba = _get_tatoeba()
        target_languages = self._resolve_languages(languages)
        logger.info(f"Extracting sentences for languages: {target_languages}")

        sentences: List[dict] = []
        for lang in target_languages:
            try:
                for s in tatoeba.sentences_detailed(lang):
                    sentences.append(
                        {
                            "sentence_id": s.sentence_id,
                            "language": s.lang,
                            "text": s.text,
                            "username": _clean_username(getattr(s, "username", None)),
                            "date_added": getattr(s, "date_added", None),
                            "date_modified": getattr(s, "date_last_modified", None),
                        }
                    )
                    if len(sentences) % 100000 == 0:
                        logger.info(f"Extracted {len(sentences)} sentences...")
            except Exception as e:
                logger.warning(f"Could not extract sentences for '{lang}': {e}")

        logger.info(f"Extraction complete. Total sentences: {len(sentences)}")
        return pd.DataFrame(
            sentences,
            columns=["sentence_id", "language", "text", "username", "date_added", "date_modified"],
        )

    def extract_detailed_sentences(self, languages: Optional[List[str]] = None) -> pd.DataFrame:
        """Alias for :meth:`extract_sentences` (sentences are always detailed now)."""
        return self.extract_sentences(languages)

    def extract_links(self, languages: Optional[List[str]] = None) -> pd.DataFrame:
        """Extract translation links among the requested languages.

        ``tatoeba.links`` is scoped to a (source, target) language pair, so we
        iterate over ordered pairs of the requested languages. Loading later
        filters links to sentences actually present in the database.

        Returns:
            DataFrame with columns: sentence_id, translation_id
        """
        tatoeba = _get_tatoeba()
        if languages:
            langs = list(languages)
            pairs = [(src, tgt) for src in langs for tgt in langs if src != tgt]
        else:
            pairs = [(src, "*") for src in tatoeba.all_languages]
        logger.info(f"Extracting links for {len(pairs)} language pair(s)")

        links: List[dict] = []
        for src, tgt in pairs:
            try:
                for link in tatoeba.links(src, tgt):
                    links.append(
                        {"sentence_id": link.sentence_id, "translation_id": link.translation_id}
                    )
            except Exception as e:
                logger.warning(f"Could not extract links {src}->{tgt}: {e}")

        logger.info(f"Link extraction complete. Total links: {len(links)}")
        return pd.DataFrame(links, columns=["sentence_id", "translation_id"])

    def extract_tags(self, languages: Optional[List[str]] = None) -> pd.DataFrame:
        """Extract sentence tags for the requested languages.

        Returns:
            DataFrame with columns: sentence_id, tag_name
        """
        tatoeba = _get_tatoeba()
        target_languages = self._resolve_languages(languages)
        logger.info(f"Extracting tags for languages: {target_languages}")

        tags: List[dict] = []
        for lang in target_languages:
            try:
                for tag in tatoeba.tags(lang):
                    tags.append({"sentence_id": tag.sentence_id, "tag_name": tag.tag_name})
            except Exception as e:
                logger.warning(f"Could not extract tags for '{lang}': {e}")

        logger.info(f"Tag extraction complete. Total tags: {len(tags)}")
        return pd.DataFrame(tags, columns=["sentence_id", "tag_name"])

    def extract_user_languages(self, languages: Optional[List[str]] = None) -> pd.DataFrame:
        """Extract contributor language competence (skill levels) from Tatoeba.

        Uses the Tatoeba ``user_languages`` export, which records each member's
        self-reported skill level per language (0-5, where 5 denotes a native
        speaker). This is the basis for the author-reputation component of the
        sentence quality score.

        Returns:
            DataFrame with columns: username, language, skill_level, details
        """
        tatoeba = _get_tatoeba()
        target_languages = self._resolve_languages(languages)
        logger.info(f"Extracting user languages for: {target_languages}")

        records: List[dict] = []
        for lang in target_languages:
            try:
                for row in tatoeba.user_languages(lang):
                    records.append(
                        {
                            "username": _clean_username(getattr(row, "username", None)),
                            "language": getattr(row, "lang", lang),
                            "skill_level": getattr(row, "skill_level", None),
                            "details": getattr(row, "details", None),
                        }
                    )
            except Exception as e:
                logger.warning(f"Could not extract user languages for '{lang}': {e}")

        logger.info(f"User language extraction complete. Total rows: {len(records)}")
        return pd.DataFrame(
            records, columns=["username", "language", "skill_level", "details"]
        )

    def extract_audio_metadata(
        self,
        sentence_ids: Optional[Iterable[int]] = None,
        export_path: Optional[str] = None,
        download_audio: bool = False,
        audio_dir: str = "audio",
        reusable_only: bool = True,
    ) -> pd.DataFrame:
        """Extract Tatoeba audio metadata and optionally download reusable audio.

        Args:
            sentence_ids: Optional sentence IDs to keep.
            export_path: Optional local sentences_with_audio.tar.bz2 path.
            download_audio: Whether to download referenced audio files.
            audio_dir: Directory where downloaded audio files are stored.
            reusable_only: Skip empty-license audio when downloading.

        Returns:
            DataFrame matching the sentence_audio table.
        """
        export_file = Path(export_path) if export_path else self.data_dir / AUDIO_EXPORT_FILENAME

        if not export_file.exists():
            logger.info("Downloading Tatoeba audio metadata export to %s", export_file)
            urllib.request.urlretrieve(AUDIO_EXPORT_URL, str(export_file))

        logger.info("Parsing Tatoeba audio metadata from %s", export_file)
        audio_df = parse_audio_export(str(export_file), sentence_ids=sentence_ids)

        if download_audio:
            logger.info("Downloading Tatoeba audio files to %s", audio_dir)
            audio_df = download_audio_files(
                audio_df,
                audio_dir=audio_dir,
                reusable_only=reusable_only,
            )

        logger.info("Audio metadata extraction complete. Total rows: %s", len(audio_df))
        return audio_df
