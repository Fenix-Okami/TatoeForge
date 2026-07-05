"""Worker helpers for parallel sentence tokenization.

Kept at module level (not closures) so they are importable/picklable under the
``spawn`` start method, which is required on Windows and is safer than ``fork``
when a torch-backed segmenter (HanLP) is in play.
"""

from typing import Dict, List, Sequence, Tuple

Row = Tuple[int, str, str]


def worker_init() -> None:
    """Pin math libraries to a single thread per worker to avoid CPU
    oversubscription when many processes each use a torch/BLAS-backed engine."""
    import os

    for var in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
        os.environ.setdefault(var, "1")
    try:
        import torch

        torch.set_num_threads(1)
    except Exception:
        pass


def tokenize_rows(rows: Sequence[Row]) -> List[Dict]:
    """Tokenize a chunk of (sentence_id, language, text) rows into token records."""
    from tatoeforge.utils.tokenizer import tokenize_text

    out: List[Dict] = []
    for sentence_id, language, text in rows:
        for token in tokenize_text("" if text is None else str(text), language):
            out.append(
                {
                    "sentence_id": int(sentence_id),
                    "language": language,
                    "token": token.token,
                    "normalized_token": token.normalized_token,
                    "position": token.position,
                    "char_start": token.char_start,
                    "char_end": token.char_end,
                }
            )
    return out
