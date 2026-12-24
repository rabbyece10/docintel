"""Text embeddings for semantic search.

WordLlama ships its 16 MB model inside the Python package. It needs no GPU, no download and no
API key, and it embeds a page in well under a millisecond on a normal CPU.
"""

from functools import lru_cache
from pathlib import Path

MAX_CHARS = 2000


@lru_cache
def _model():
    import wordllama

    folder = Path(wordllama.__file__).parent  # The weights and tokenizer are bundled here.
    return wordllama.WordLlama.load(cache_dir=folder, disable_download=True)


def embed(texts: list[str]) -> list[list[float]]:
    """Return one unit-length vector per text."""
    if not texts:
        return []
    shortened = [" ".join(text.split())[:MAX_CHARS] or "empty" for text in texts]
    return _model().embed(shortened, norm=True).tolist()
