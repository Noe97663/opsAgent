"""Deterministic, key-free embedding adapter.

A hashed bag-of-distinctive-words model: each non-stopword token is hashed into a fixed
number of dimensions and accumulated, then the vector is L2-normalised. Cosine similarity
between two texts therefore reflects their shared *distinctive* vocabulary. This is enough
for real RAG behaviour — a query mentioning "travel" retrieves the travel policy — while a
query for a category that appears in NO policy doc yields a near-zero match, which the
policy step treats as "policy not found" and escalates (never guesses).
"""

from __future__ import annotations

import hashlib
import math
import re

from opsagent.config import MOCK_EMBED_DIM

# Common words carry no discriminative signal; dropping them prevents an unknown category
# from looking "similar" to every doc via shared boilerplate ("policy", "limit", ...).
_STOPWORDS = frozenset(
    """
    a an and are as at be by for from has have in is it its of on or that the their this to
    with within over under per any all no not require required requires must may shall should
    policy expense expenses limit limits amount receipt receipts rule rules company employee
    must-be value valued total each item items category categories submit submitted submission
    """.split()
)

_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _tokens(text: str) -> list[str]:
    return [t for t in _TOKEN_RE.findall(text.lower()) if t not in _STOPWORDS and len(t) > 1]


class MockEmbeddingAdapter:
    name = "mock"
    model = "mock-embed-v1"

    def __init__(self, dim: int = MOCK_EMBED_DIM) -> None:
        self.dim = dim

    def _embed_one(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        for tok in _tokens(text):
            h = hashlib.sha256(tok.encode("utf-8")).digest()
            idx = int.from_bytes(h[:4], "big") % self.dim
            sign = 1.0 if h[4] & 1 else -1.0
            vec[idx] += sign
        norm = math.sqrt(sum(v * v for v in vec))
        if norm == 0.0:
            return vec
        return [v / norm for v in vec]

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._embed_one(t) for t in texts]
