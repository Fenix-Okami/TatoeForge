"""Tests for extract step-skipping and --force."""

import os
import tempfile
import unittest

import pandas as pd

from tatoeforge.etl import ETLPipeline
from tatoeforge.transformers.parquet_transformer import ParquetTransformer
from tatoeforge.utils.config import Config


class TestDatasetExists(unittest.TestCase):
    def test_dataset_exists_reflects_saved_parquet(self):
        t = ParquetTransformer(output_dir=os.path.join(tempfile.mkdtemp(), "out"), num_processes=1)
        self.assertFalse(t.dataset_exists("sentences"))
        t.save_by_language(
            pd.DataFrame([{"sentence_id": 1, "language": "eng", "text": "Hi."}]), "sentences"
        )
        self.assertTrue(t.dataset_exists("sentences"))


class TestExtractSkip(unittest.TestCase):
    def _pipeline(self, tmp):
        cfg = Config({
            "output_dir": os.path.join(tmp, "out"),
            "data_dir": os.path.join(tmp, "data"),
            "database": {"type": "sqlite", "path": os.path.join(tmp, "t.db")},
            "extract_user_languages": False,
            "num_processes": 1,
        })
        return ETLPipeline(cfg), cfg

    def test_skips_existing_then_forces(self):
        tmp = tempfile.mkdtemp()
        pipe, cfg = self._pipeline(tmp)
        pipe.transformer.save_by_language(
            pd.DataFrame([{"sentence_id": 1, "language": "eng", "text": "Hi."}]), "sentences"
        )
        calls = []

        def fake_extract(langs=None):
            calls.append(langs)
            return pd.DataFrame([{"sentence_id": 2, "language": "eng", "text": "Yo."}])

        pipe.extractor.extract_sentences = fake_extract

        pipe.extract(["eng"])          # dataset present -> skip
        self.assertEqual(calls, [])

        cfg.set("force", True)
        pipe.extract(["eng"])          # force -> re-extract
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
