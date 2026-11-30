"""Shared bounded cache, separated by text/query/document role."""
from __future__ import annotations

import threading
from collections import OrderedDict
from typing import Iterable

from .base import BaseEmbeddingProvider


class CachedEmbeddingProvider(BaseEmbeddingProvider):
    def __init__(self, inner: BaseEmbeddingProvider, *, max_entries: int = 2048):
        super().__init__(dimension=inner.dimension)
        self.inner = inner
        self.max_entries = max(0, int(max_entries))
        self._lock = threading.RLock()
        self._cache: OrderedDict[tuple[str, str], tuple[float, ...]] = OrderedDict()

    @property
    def name(self) -> str:
        return self.inner.name

    @property
    def version(self) -> str:
        return self.inner.version

    def collection_key(self) -> str:
        return self.inner.collection_key()

    def snapshot_runtime(self) -> dict[str, object]:
        snapshot = getattr(self.inner, "snapshot_runtime", None)
        state = dict(snapshot()) if callable(snapshot) else {"status": "unavailable"}
        with self._lock:
            state["cached_entries"] = len(self._cache)
            state["cache_max_entries"] = self.max_entries
        return state

    def close(self, *, timeout: float = 5.0) -> bool:
        close = getattr(self.inner, "close", None)
        if callable(close) and close(timeout=timeout) is False:
            return False
        with self._lock:
            self._cache.clear()
        return True

    def embed_text(self, text: str) -> list[float]:
        return self._embed_one("text", text, self.inner.embed_text)

    def embed_texts(self, texts: Iterable[str]) -> list[list[float]]:
        return self._embed_many("text", texts, self.inner.embed_texts)

    def embed_query(self, text: str) -> list[float]:
        return self._embed_one("query", text, self.inner.embed_query)

    def embed_queries(self, texts: Iterable[str]) -> list[list[float]]:
        return self._embed_many("query", texts, self.inner.embed_queries)

    def embed_document(self, text: str) -> list[float]:
        return self._embed_one("document", text, self.inner.embed_document)

    def embed_documents(self, texts: Iterable[str]) -> list[list[float]]:
        return self._embed_many("document", texts, self.inner.embed_documents)

    def _embed_one(self, role: str, text: str, embed) -> list[float]:
        raw_text = str(text or "")
        if self.max_entries <= 0:
            return embed(raw_text)

        cached = self._cache_get(role, raw_text)
        if cached is not None:
            return list(cached)

        vector = tuple(float(value) for value in embed(raw_text))
        self._cache_put(role, raw_text, vector)
        return list(vector)

    def _embed_many(self, role: str, texts: Iterable[str], embed_batch) -> list[list[float]]:
        normalized_texts = [str(text or "") for text in texts]
        if self.max_entries <= 0:
            return embed_batch(normalized_texts)

        results: list[list[float] | None] = [None] * len(normalized_texts)
        missing_positions: dict[str, list[int]] = {}
        for idx, raw_text in enumerate(normalized_texts):
            cached = self._cache_get(role, raw_text)
            if cached is not None:
                results[idx] = list(cached)
                continue
            missing_positions.setdefault(raw_text, []).append(idx)

        if missing_positions:
            missing_texts = list(missing_positions.keys())
            missing_vectors = embed_batch(missing_texts)
            for raw_text, vector in zip(missing_texts, missing_vectors):
                frozen = tuple(float(value) for value in vector)
                self._cache_put(role, raw_text, frozen)
                for idx in missing_positions.get(raw_text, []):
                    results[idx] = list(frozen)

        return [vector or [] for vector in results]

    def _cache_get(self, role: str, text: str) -> tuple[float, ...] | None:
        key = (role, text)
        with self._lock:
            vector = self._cache.get(key)
            if vector is None:
                return None
            self._cache.move_to_end(key)
            return vector

    def _cache_put(self, role: str, text: str, vector: tuple[float, ...]) -> None:
        key = (role, text)
        with self._lock:
            self._cache[key] = vector
            self._cache.move_to_end(key)
            while len(self._cache) > self.max_entries:
                self._cache.popitem(last=False)
