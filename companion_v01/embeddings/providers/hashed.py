"""Deterministic degraded embedding provider."""
from __future__ import annotations

import hashlib
import math

from ..base import BaseEmbeddingProvider
from ...text_utils import tokenize


class HashedEmbeddingProvider(BaseEmbeddingProvider):
    provider_name = "hashed"
    version = "v1"

    def __init__(self, *, dimension: int = 128):
        super().__init__(dimension=dimension)

    def embed_text(self, text: str) -> list[float]:
        vector = [0.0] * self.dimension
        tokens = tokenize(text)
        if not tokens:
            return vector

        for token in tokens:
            digest = hashlib.sha256(token.encode("utf-8")).digest()
            index = int.from_bytes(digest[:4], "big") % self.dimension
            sign = 1.0 if digest[4] % 2 == 0 else -1.0
            weight = 1.0 + (len(token) / 10.0)
            vector[index] += sign * weight

        norm = math.sqrt(sum(value * value for value in vector))
        if norm > 0:
            vector = [value / norm for value in vector]
        return vector
