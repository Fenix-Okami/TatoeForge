"""Tests for the quality-ranking schema and vocabulary retrieval.

Covers the denormalized ranking columns, the quality score (including the
contributor-reputation term derived from ``user_languages`` skill levels), the
new retrieval filters, and the token character spans used for cloze generation.
"""

from pathlib import Path
import tempfile
import unittest

import pandas as pd

from tatoeforge.loaders.sqlite_loader import SQLiteLoader


class TestQualityRanking(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.loader = SQLiteLoader(str(Path(self.temp_dir.name) / "test.db"))
        self._load_fixture()

    def tearDown(self):
        self.temp_dir.cleanup()

    def _load_fixture(self):
        self.loader.load_sentences(
            pd.DataFrame(
                [
                    # 9 tokens, native author (ck=5), has audio + fra translation.
                    {"sentence_id": 1, "language": "eng",
                     "text": "The quick brown fox jumps over the lazy dog.",
                     "username": "ck"},
                    # 2 tokens, anonymous author, no extras.
                    {"sentence_id": 2, "language": "eng", "text": "A dog.",
                     "username": None},
                    # 16 tokens, advanced author (bob=4), no terminal punctuation.
                    {"sentence_id": 3, "language": "eng",
                     "text": "The dog and the fox are friends and they run "
                             "together every single morning without fail",
                     "username": "bob"},
                    # translation target for sentence 1
                    {"sentence_id": 4, "language": "fra",
                     "text": "Le chien court.", "username": "marie"},
                ]
            )
        )
        self.loader.load_links(pd.DataFrame([{"sentence_id": 1, "translation_id": 4}]))
        self.loader.load_sentence_audio(
            pd.DataFrame(
                [{"source": "tatoeba", "audio_id": "a1", "sentence_id": 1,
                  "username": "ck", "license": "CC BY 4.0",
                  "attribution_url": "", "download_url": "",
                  "local_path": None, "downloaded_at": None, "status": "metadata"}]
            )
        )
        self.loader.load_user_languages(
            pd.DataFrame(
                [
                    {"username": "ck", "language": "eng", "skill_level": 5, "details": ""},
                    {"username": "bob", "language": "eng", "skill_level": 4, "details": ""},
                    {"username": "marie", "language": "fra", "skill_level": 5, "details": ""},
                ]
            )
        )
        self.loader.refresh_derived_columns()

    def _ids(self, **kwargs):
        kwargs.setdefault("include_translations", False)
        kwargs.setdefault("include_audio", False)
        kwargs.setdefault("include_grammar", False)
        return [
            r["sentence"]["sentence_id"]
            for r in self.loader.get_sentences_by_vocabulary("dog", language="eng", **kwargs)
        ]

    def test_derived_columns_populated(self):
        rows = self.loader.query(
            "SELECT sentence_id, char_length, token_count, translation_count, "
            "audio_count, author_skill_level FROM sentences ORDER BY sentence_id"
        ).set_index("sentence_id")
        self.assertEqual(int(rows.loc[1, "token_count"]), 9)
        self.assertEqual(int(rows.loc[1, "translation_count"]), 1)
        self.assertEqual(int(rows.loc[1, "audio_count"]), 1)
        self.assertEqual(int(rows.loc[1, "author_skill_level"]), 5)
        self.assertEqual(int(rows.loc[3, "author_skill_level"]), 4)
        self.assertTrue(pd.isna(rows.loc[2, "author_skill_level"]))
        self.assertEqual(int(rows.loc[1, "char_length"]), len("The quick brown fox jumps over the lazy dog."))

    def test_links_translation_language_denormalized(self):
        lang = self.loader.query(
            "SELECT translation_language FROM links WHERE sentence_id = 1"
        ).iloc[0]["translation_language"]
        self.assertEqual(lang, "fra")

    def test_default_ranking_is_quality_descending(self):
        # 1 (native + audio + translation) > 3 (advanced) > 2 (bare)
        self.assertEqual(self._ids(), [1, 3, 2])

    def test_contributor_reputation_raises_score(self):
        results = self.loader.get_sentences_by_vocabulary(
            "dog", language="eng", include_translations=False,
            include_audio=False, include_grammar=False)
        by_id = {r["sentence"]["sentence_id"]: r["sentence"] for r in results}
        # Native (5) contributes the top score; the same sentence without a
        # known author would score 1.5 lower.
        self.assertEqual(by_id[1]["author_skill_level"], 5)
        self.assertGreater(by_id[1]["quality_score"], by_id[3]["quality_score"])

    def test_require_audio(self):
        self.assertEqual(self._ids(require_audio=True), [1])

    def test_require_translation_target_language(self):
        self.assertEqual(
            self._ids(target_language="fra", require_translation=True), [1])
        self.assertEqual(
            self._ids(target_language="deu", require_translation=True), [])

    def test_length_band_filters(self):
        self.assertEqual(self._ids(min_tokens=3), [1, 3])   # drops 2-token "A dog."
        self.assertEqual(self._ids(max_tokens=12), [1, 2])  # drops 16-token sentence 3

    def test_min_quality_gate(self):
        self.assertEqual(self._ids(min_quality=5.0), [1])

    def test_order_by_id(self):
        self.assertEqual(self._ids(order_by="id"), [1, 2, 3])

    def test_token_char_spans_reconstruct_word(self):
        rows = self.loader.query(
            "SELECT t.char_start, t.char_end, s.text "
            "FROM sentence_tokens t JOIN sentences s ON s.sentence_id = t.sentence_id "
            "WHERE t.normalized_token = 'dog'"
        )
        self.assertTrue(len(rows) >= 1)
        for _, r in rows.iterrows():
            self.assertEqual(r["text"][int(r["char_start"]):int(r["char_end"])].lower(), "dog")

    def test_reset_on_reload(self):
        self.loader.load_sentences(
            pd.DataFrame([{"sentence_id": 99, "language": "eng",
                           "text": "Fresh start.", "username": None}]))
        self.assertEqual(
            int(self.loader.query("SELECT COUNT(*) c FROM user_languages").iloc[0]["c"]), 0)
        self.assertEqual(self._ids(), [])


if __name__ == "__main__":
    unittest.main()
