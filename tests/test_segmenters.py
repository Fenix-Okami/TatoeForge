"""Tests for pluggable per-language word segmentation."""

import importlib.util
import tempfile
import unittest
from pathlib import Path

import pandas as pd

from tatoeforge.utils import segmenters
from tatoeforge.utils.tokenizer import tokenize_text
from tatoeforge.loaders.sqlite_loader import SQLiteLoader


def _have(*modules):
    return any(importlib.util.find_spec(m) is not None for m in modules)


HAVE_ZH = _have("hanlp", "jieba")
HAVE_JA = _have("sudachipy", "janome")
HAVE_VI = _have("underthesea")


class TestSegmenterCore(unittest.TestCase):
    """Backend-independent behaviour."""

    def test_language_family_mapping(self):
        self.assertEqual(segmenters.normalize_language("cmn"), "zh")
        self.assertEqual(segmenters.normalize_language("jpn"), "ja")
        self.assertEqual(segmenters.normalize_language("vie"), "vi")
        self.assertIsNone(segmenters.normalize_language("eng"))
        self.assertIsNone(segmenters.normalize_language(None))

    def test_regex_segments_have_offsets(self):
        segs = segmenters.regex_segments("The cat sat.")
        self.assertEqual(segs, [("The", 0, 3), ("cat", 4, 7), ("sat", 8, 11)])

    def test_recover_offsets_handles_repeats_and_multiword(self):
        text = "con mèo con chó"
        segs = segmenters._recover_offsets(text, ["con mèo", "con", "chó"])
        # each recovered span slices back to its surface
        for surface, start, end in segs:
            self.assertEqual(text[start:end], surface)
        self.assertEqual(segs[0], ("con mèo", 0, 7))

    def test_unknown_language_uses_whitespace(self):
        toks = tokenize_text("El gato come pescado.", "spa")
        self.assertEqual([t.token for t in toks], ["El", "gato", "come", "pescado"])


@unittest.skipUnless(HAVE_ZH, "no Chinese segmenter (hanlp/jieba) installed")
class TestChinese(unittest.TestCase):
    def test_word_lookup_finds_single_word(self):
        toks = tokenize_text("我喜欢猫。", "cmn")
        surfaces = [t.token for t in toks]
        self.assertIn("猫", surfaces)
        for t in toks:  # offsets index the raw text
            self.assertEqual("我喜欢猫。"[t.char_start:t.char_end], t.token)

    def test_rebuild_tokens_resegments_in_place(self):
        import sqlite3
        loader = SQLiteLoader(str(Path(tempfile.mkdtemp()) / "rt.db"))
        loader.load_sentences(pd.DataFrame([
            {"sentence_id": 1, "language": "cmn", "text": "我喜欢学习中文。", "username": "z"},
        ]))
        # Simulate a load done without a segmenter (one whole-clause token).
        con = sqlite3.connect(loader.database_path)
        con.execute("DELETE FROM sentence_tokens")
        con.execute("INSERT INTO sentence_tokens(sentence_id,language,token,normalized_token,position,char_start,char_end)"
                    " VALUES (1,'cmn','我喜欢学习中文','x',0,0,7)")
        con.commit(); con.close()
        self.assertEqual(len(loader.get_tokens(1)), 1)
        loader.rebuild_tokens()
        self.assertGreater(len(loader.get_tokens(1)), 1)

    def test_end_to_end_vocabulary_retrieval(self):
        loader = SQLiteLoader(str(Path(tempfile.mkdtemp()) / "zh.db"))
        loader.load_sentences(pd.DataFrame([
            {"sentence_id": 1, "language": "cmn", "text": "我喜欢猫。", "username": "z"},
            {"sentence_id": 2, "language": "cmn", "text": "狗在公园里跑。", "username": "z"},
        ]))
        loader.refresh_derived_columns()
        got = loader.get_sentences_by_vocabulary(
            "猫", language="cmn", include_translations=False,
            include_audio=False, include_grammar=False)
        self.assertEqual([r["sentence"]["sentence_id"] for r in got], [1])


@unittest.skipUnless(HAVE_JA, "no Japanese segmenter (sudachipy/janome) installed")
class TestJapanese(unittest.TestCase):
    def test_word_lookup_splits_particles_and_words(self):
        toks = tokenize_text("私は猫が好きです。", "jpn")
        surfaces = [t.token for t in toks]
        self.assertIn("猫", surfaces)
        for t in toks:
            self.assertEqual("私は猫が好きです。"[t.char_start:t.char_end], t.token)


@unittest.skipUnless(HAVE_VI, "underthesea not installed")
class TestVietnamese(unittest.TestCase):
    def test_multisyllable_word_offsets(self):
        text = "Tôi là học sinh."
        toks = tokenize_text(text, "vie")
        for t in toks:
            self.assertEqual(text[t.char_start:t.char_end], t.token)


if __name__ == "__main__":
    unittest.main()
