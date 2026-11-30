"""Embedding interface and stable provider identity."""
from __future__ import annotations

import re
from abc import ABC, abstractmethod
from typing import Any, Iterable

# One fixed pair of probe sentences: the embedding must place a related query
# near its document and an unrelated query far away. Kept here so every remote
# provider is judged by the same yardstick at startup.
_RETRIEVAL_PROBE_SIMILAR = ("用户喜欢喝冰可乐。", "用户喜欢什么饮料？")
_RETRIEVAL_PROBE_DISSIMILAR = ("用户喜欢喝冰可乐。", "今天的股票行情怎么样？")

_COLLECTION_COMPONENT_RE = re.compile(r"[^a-z0-9_-]+")


class BaseEmbeddingProvider(ABC):
    provider_name = "base"
    version = "v1"

    def __init__(self, *, dimension: int):
        self._dimension = max(1, int(dimension))

    @property
    def name(self) -> str:
        return str(self.provider_name or "base").strip() or "base"

    @property
    def dimension(self) -> int:
        return self._dimension

    def collection_key(self) -> str:
        raw = f"{self.name}_{self.version}_{self.dimension}".lower()
        clean = _COLLECTION_COMPONENT_RE.sub("_", raw).strip("_")
        return clean or "embedding"

    @abstractmethod
    def embed_text(self, text: str) -> list[float]:
        raise NotImplementedError

    def embed_texts(self, texts: Iterable[str]) -> list[list[float]]:
        return [self.embed_text(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        if type(self).embed_queries is not BaseEmbeddingProvider.embed_queries:
            vectors = self.embed_queries([text])
            if len(vectors) != 1:
                raise RuntimeError(f"embedding provider returned {len(vectors)} query vectors for 1 input")
            return vectors[0]
        return self.embed_text(text)

    def embed_queries(self, texts: Iterable[str]) -> list[list[float]]:
        items = [str(text or "") for text in texts]
        if type(self).embed_query is BaseEmbeddingProvider.embed_query:
            return self.embed_texts(items)
        return [self.embed_query(text) for text in items]

    def embed_document(self, text: str) -> list[float]:
        if type(self).embed_documents is not BaseEmbeddingProvider.embed_documents:
            vectors = self.embed_documents([text])
            if len(vectors) != 1:
                raise RuntimeError(f"embedding provider returned {len(vectors)} document vectors for 1 input")
            return vectors[0]
        return self.embed_text(text)

    def embed_documents(self, texts: Iterable[str]) -> list[list[float]]:
        items = [str(text or "") for text in texts]
        if type(self).embed_document is BaseEmbeddingProvider.embed_document:
            return self.embed_texts(items)
        return [self.embed_document(text) for text in items]

    def verify_retrieval_space(self) -> dict[str, Any]:
        """Probe this provider's retrieval space and return a structured report.

        The probe goes through this provider's own role-aware entry points
        (``embed_documents``/``embed_queries``), so a provider that separates
        query and document tasks is still verified through that separation.
        """

        try:
            from memcore import verify_embedding

            report = verify_embedding(
                self,
                similar=_RETRIEVAL_PROBE_SIMILAR,
                dissimilar=_RETRIEVAL_PROBE_DISSIMILAR,
            )
        except Exception as exc:
            return {
                "ok": False,
                "status": "unavailable",
                "provider": self.name,
                "model": getattr(self, "model_name", ""),
                "dimension": self.dimension,
                "reason": str(exc) or exc.__class__.__name__,
            }
        ok = bool(report.get("ok"))
        return {
            "ok": ok,
            "status": "ready" if ok else "degraded",
            "provider": self.name,
            "model": getattr(self, "model_name", ""),
            "dimension": self.dimension,
            "similar_score": float(report.get("similar_score", 0.0) or 0.0),
            "dissimilar_score": float(report.get("dissimilar_score", 0.0) or 0.0),
            "gap": float(report.get("gap", 0.0) or 0.0),
            "reason": "" if ok else "semantic_separation_too_weak",
        }
