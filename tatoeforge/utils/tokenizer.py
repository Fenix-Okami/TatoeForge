"""Tokenization helpers for sentence vocabulary lookup.

For space-delimited languages this is a simple Unicode word split. For languages
without word spaces (Chinese, Japanese, Vietnamese) a language-specific segmenter
is used (see :mod:`tatoeforge.utils.segmenters`) so that vocabulary lookup works
at the word level. Character offsets index the original text so cloze generation
can blank the exact surface span.
"""

from dataclasses import dataclass
import re
import unicodedata
from typing import Iterable, List, Optional, Sequence, Union

from tatoeforge.utils.segmenters import segment


# One or more Unicode "word" characters (letters/digits/marks), used to drop
# punctuation-only segments returned by word segmenters.
_WORD_CHAR_RE = re.compile(r"[^\W_]", re.UNICODE)


@dataclass(frozen=True)
class Token:
    """A sentence token and its normalized lookup form.

    ``char_start``/``char_end`` are character offsets into the original text.
    They mark the exact surface span of the token so downstream cloze generation
    can blank the word in place (``text[char_start:char_end]``) without
    re-tokenizing.
    """

    token: str
    normalized_token: str
    position: int
    char_start: int
    char_end: int


def normalize_token(value: str) -> str:
    """Normalize a token for exact vocabulary lookup (NFKC + casefold)."""
    return unicodedata.normalize("NFKC", value).casefold()


def tokenize_text(text: str, language: Optional[str] = None) -> List[Token]:
    """Split text into normalized word tokens.

    Space-delimited languages use a Unicode word-character split. Chinese,
    Japanese, and Vietnamese are routed to a language-specific word segmenter
    when the optional engine is installed (falling back to whitespace otherwise).
    Punctuation-only segments are dropped; ``normalized_token`` is the NFKC +
    casefold lookup form of each surface token.
    """
    tokens: List[Token] = []

    for surface, char_start, char_end in segment(text or "", language):
        if not _WORD_CHAR_RE.search(surface):
            continue
        normalized = normalize_token(surface)
        if not normalized:
            continue
        tokens.append(
            Token(
                token=surface,
                normalized_token=normalized,
                position=len(tokens),
                char_start=char_start,
                char_end=char_end,
            )
        )

    return tokens


def normalize_query_tokens(
    words: Union[str, Sequence[str], Iterable[str]],
    language: Optional[str] = None,
) -> List[str]:
    """Normalize one or more query words into unique lookup tokens.

    ``language`` routes query words through the same segmenter used at load time,
    so multi-word Chinese/Japanese/Vietnamese queries match stored tokens.
    """
    if isinstance(words, str):
        values = [words]
    else:
        values = list(words)

    normalized: List[str] = []
    seen = set()

    for value in values:
        for token in tokenize_text(str(value), language):
            if token.normalized_token and token.normalized_token not in seen:
                normalized.append(token.normalized_token)
                seen.add(token.normalized_token)

    return normalized
