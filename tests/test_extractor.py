"""Tests for TatoebaExtractor against the tatoebatools per-language API."""

import types
import unittest

import tatoeforge.extractors.tatoeba_extractor as ex


def _row(**kw):
    return types.SimpleNamespace(**kw)


class _FakeTatoeba:
    all_languages = ["eng", "cmn", "jpn", "spa", "vie"]

    def sentences_detailed(self, lang):
        rows = {
            "eng": [
                _row(sentence_id=1, lang="eng", text="The cat sat.", username="ck",
                     date_added="2010-01-01", date_last_modified="2010-02-01"),
                _row(sentence_id=2, lang="eng", text="Anon.", username="\\N",
                     date_added=None, date_last_modified=None),
            ],
            "cmn": [
                _row(sentence_id=3, lang="cmn", text="我喜欢猫。", username="zhu",
                     date_added="2011", date_last_modified="2011"),
            ],
        }
        return rows.get(lang, [])

    def links(self, src, tgt):
        return [_row(sentence_id=1, translation_id=3)] if (src, tgt) == ("eng", "cmn") else []

    def tags(self, lang):
        return [_row(sentence_id=1, tag_name="OK")] if lang == "eng" else []

    def user_languages(self, lang):
        return [_row(username="ck", lang="eng", skill_level=5, details="")] if lang == "eng" else []


class TestExtractor(unittest.TestCase):
    def setUp(self):
        self._orig = ex._get_tatoeba
        ex._get_tatoeba = lambda: _FakeTatoeba()
        self.x = ex.TatoebaExtractor(data_dir="/tmp/tf_extract_test")

    def tearDown(self):
        ex._get_tatoeba = self._orig

    def test_sentences_include_username_and_dates(self):
        df = self.x.extract_sentences(["eng", "cmn"])
        self.assertEqual(
            list(df.columns),
            ["sentence_id", "language", "text", "username", "date_added", "date_modified"],
        )
        self.assertEqual(df.loc[df.sentence_id == 1, "username"].iloc[0], "ck")
        # Tatoeba null-username marker becomes None (not the literal "\N").
        self.assertIsNone(df.loc[df.sentence_id == 2, "username"].iloc[0])

    def test_links_pairs_over_requested_languages(self):
        df = self.x.extract_links(["eng", "cmn", "jpn"])
        self.assertEqual(df.to_dict("records"), [{"sentence_id": 1, "translation_id": 3}])

    def test_tags_per_language(self):
        df = self.x.extract_tags(["eng", "cmn"])
        self.assertEqual(df.to_dict("records"), [{"sentence_id": 1, "tag_name": "OK"}])

    def test_user_languages_shape(self):
        df = self.x.extract_user_languages(["eng"])
        self.assertEqual(set(df.columns), {"username", "language", "skill_level", "details"})
        self.assertEqual(int(df.iloc[0]["skill_level"]), 5)

    def test_no_legacy_sentences_attribute_used(self):
        # Regression: the old code called tatoeba.sentences() which no longer exists.
        self.assertFalse(hasattr(_FakeTatoeba(), "sentences"))
        self.x.extract_sentences(["eng"])  # must not raise


if __name__ == "__main__":
    unittest.main()
