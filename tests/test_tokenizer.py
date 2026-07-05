"""Tests for vocabulary tokenization."""

import unittest

from tatoeforge.utils.tokenizer import normalize_query_tokens, normalize_token, tokenize_text


class TestTokenizer(unittest.TestCase):
    """Test exact-token lookup normalization."""

    def test_tokenize_punctuation_and_case(self):
        tokens = tokenize_text("Hello, brave WORLD!")
        self.assertEqual([token.token for token in tokens], ["Hello", "brave", "WORLD"])
        self.assertEqual(
            [token.normalized_token for token in tokens],
            ["hello", "brave", "world"],
        )

    def test_nfkc_normalization(self):
        self.assertEqual(normalize_token("ＡＢＣ"), "abc")
        tokens = tokenize_text("ＡＢＣ test")
        self.assertEqual([token.normalized_token for token in tokens], ["abc", "test"])

    def test_normalize_query_tokens_flattens_multiword_input(self):
        tokens = normalize_query_tokens(["Hello, WORLD", "hello"])
        self.assertEqual(tokens, ["hello", "world"])

    def test_char_spans_reconstruct_surface_form(self):
        text = "The cat sat."
        norm = "The cat sat."  # already NFKC
        tokens = tokenize_text(text)
        self.assertEqual([(t.char_start, t.char_end) for t in tokens],
                         [(0, 3), (4, 7), (8, 11)])
        # Each span slices back to the original surface token (basis for cloze).
        for t in tokens:
            self.assertEqual(norm[t.char_start:t.char_end], t.token)

    def test_char_spans_track_positions(self):
        tokens = tokenize_text("a bb ccc")
        self.assertEqual([t.position for t in tokens], [0, 1, 2])
        self.assertEqual([t.char_start for t in tokens], [0, 2, 5])


if __name__ == "__main__":
    unittest.main()
