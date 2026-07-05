"""Pluggable, per-language word segmenters for vocabulary tokenization.

Chinese, Japanese, and Vietnamese do not mark word boundaries with spaces the way
English does, so a naive whitespace/regex split cannot support word-level
vocabulary lookup (e.g. finding the word 猫 inside 私は猫が好きです). This module
provides per-language segmenters:

    * Chinese (zh)     -> HanLP (neural) -> jieba -> whitespace
    * Japanese (ja)    -> SudachiPy (SplitMode.A) -> Janome -> whitespace
    * Vietnamese (vi)  -> underthesea -> whitespace
    * everything else  -> whitespace/regex

Every engine is imported lazily and is optional: if a preferred library is not
installed we log once and fall back. Each segmenter returns ``(surface, start,
end)`` tuples whose character offsets index the ORIGINAL text, so downstream
cloze generation can blank the exact span.
"""

import logging
import re
import threading
from typing import Callable, List, Optional, Tuple

logger = logging.getLogger(__name__)

Segment = Tuple[str, int, int]
Segmenter = Callable[[str], List[Segment]]

_WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)

# Map Tatoeba / common language codes onto an engine family.
_ZH_CODES = {"cmn", "zh", "zho", "zh-cn", "zh_cn", "chi", "yue", "lzh", "wuu", "hak", "nan"}
_JA_CODES = {"jpn", "ja", "jp"}
_VI_CODES = {"vie", "vi"}


def normalize_language(language: Optional[str]) -> Optional[str]:
    """Return the engine family ('zh'/'ja'/'vi') for a language code, else None."""
    if not language:
        return None
    code = language.strip().lower()
    if code in _ZH_CODES:
        return "zh"
    if code in _JA_CODES:
        return "ja"
    if code in _VI_CODES:
        return "vi"
    return None


def _recover_offsets(text: str, surfaces) -> List[Segment]:
    """Locate each surface form in ``text`` in order, returning char spans.

    Used for engines that return only surface strings (no offsets). Surfaces are
    verbatim substrings of the original text for the supported engines, so a
    forward scan recovers exact offsets.
    """
    out: List[Segment] = []
    cursor = 0
    for surface in surfaces:
        if not surface:
            continue
        idx = text.find(surface, cursor)
        if idx < 0:
            idx = text.find(surface)
        if idx < 0:
            continue
        out.append((surface, idx, idx + len(surface)))
        cursor = idx + len(surface)
    return out


def regex_segments(text: str) -> List[Segment]:
    """Whitespace/punctuation split (the default for space-delimited languages)."""
    return [(m.group(0), m.start(), m.end()) for m in _WORD_RE.finditer(text)]


# --- lazy engine resolution -------------------------------------------------

_lock = threading.Lock()
_resolved: dict = {}          # family -> Segmenter or None (None => use regex)
_warned: set = set()


def _warn_once(key: str, message: str) -> None:
    if key not in _warned:
        logger.warning(message)
        _warned.add(key)


def _try_hanlp() -> Optional[Segmenter]:
    try:
        import hanlp  # type: ignore

        model = hanlp.load(hanlp.pretrained.tok.COARSE_ELECTRA_SMALL_ZH)
    except Exception as exc:  # pragma: no cover - optional dependency path
        _warn_once("hanlp", f"HanLP unavailable ({exc}); trying jieba for Chinese")
        return None

    def seg(text: str) -> List[Segment]:
        return _recover_offsets(text, list(model(text)))

    logger.info("Chinese segmentation: using HanLP (COARSE_ELECTRA_SMALL_ZH)")
    return seg


def _try_jieba() -> Optional[Segmenter]:
    try:
        import jieba  # type: ignore
    except Exception as exc:  # pragma: no cover
        _warn_once("jieba", f"jieba unavailable ({exc}); using whitespace for Chinese")
        return None

    def seg(text: str) -> List[Segment]:
        return [(w, s, e) for (w, s, e) in jieba.tokenize(text)]

    logger.info("Chinese segmentation: using jieba")
    return seg


def _try_sudachi() -> Optional[Segmenter]:
    try:
        from sudachipy import dictionary, tokenizer  # type: ignore

        tok = dictionary.Dictionary().create()
        mode = tokenizer.Tokenizer.SplitMode.A  # short-unit words, best for vocab
    except Exception as exc:  # pragma: no cover
        _warn_once("sudachi", f"SudachiPy unavailable ({exc}); trying Janome for Japanese")
        return None

    def seg(text: str) -> List[Segment]:
        return [(m.surface(), m.begin(), m.end()) for m in tok.tokenize(text, mode)]

    logger.info("Japanese segmentation: using SudachiPy (SplitMode.A)")
    return seg


def _try_janome() -> Optional[Segmenter]:
    try:
        from janome.tokenizer import Tokenizer  # type: ignore

        tok = Tokenizer()
    except Exception as exc:  # pragma: no cover
        _warn_once("janome", f"Janome unavailable ({exc}); using whitespace for Japanese")
        return None

    def seg(text: str) -> List[Segment]:
        return _recover_offsets(text, [t.surface for t in tok.tokenize(text)])

    logger.info("Japanese segmentation: using Janome")
    return seg


def _try_underthesea() -> Optional[Segmenter]:
    try:
        from underthesea import word_tokenize  # type: ignore
    except Exception as exc:  # pragma: no cover
        _warn_once("underthesea", f"underthesea unavailable ({exc}); using whitespace for Vietnamese")
        return None

    def seg(text: str) -> List[Segment]:
        # word_tokenize returns multi-syllable words as space-joined strings that
        # still appear verbatim in the source text.
        return _recover_offsets(text, word_tokenize(text))

    logger.info("Vietnamese segmentation: using underthesea")
    return seg


_CHAINS = {
    "zh": (_try_hanlp, _try_jieba),
    "ja": (_try_sudachi, _try_janome),
    "vi": (_try_underthesea,),
}


def _resolve(family: str) -> Optional[Segmenter]:
    if family in _resolved:
        return _resolved[family]
    with _lock:
        if family in _resolved:
            return _resolved[family]
        engine: Optional[Segmenter] = None
        for factory in _CHAINS.get(family, ()):
            engine = factory()
            if engine is not None:
                break
        _resolved[family] = engine
        return engine


def segment(text: str, language: Optional[str] = None) -> List[Segment]:
    """Segment ``text`` into ``(surface, start, end)`` word spans for a language."""
    if not text:
        return []
    family = normalize_language(language)
    if family:
        engine = _resolve(family)
        if engine is not None:
            try:
                return engine(text)
            except Exception as exc:  # pragma: no cover - runtime engine failure
                _warn_once(f"{family}-runtime", f"{family} segmenter failed ({exc}); using whitespace")
    return regex_segments(text)
