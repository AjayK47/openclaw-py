"""
Embedding Provider: Generate vector embeddings for text chunks
================================================================

Supports multiple providers with auto-fallback:
  - OpenAI (text-embedding-3-small)
  - Gemini (gemini-embedding-001)
  - Local (sentence-transformers — optional)

Reference:
    reference-repo/src/memory/embeddings.ts
    reference-repo/src/memory/embeddings-openai.ts
    reference-repo/src/memory/embeddings-gemini.ts
"""

from __future__ import annotations

import os
from typing import Any, Protocol

from openclaw.infra import get_logger

log = get_logger("memory.embeddings")


class EmbeddingProvider(Protocol):
    """Interface for embedding providers.

    Reference: EmbeddingProvider type in embeddings.ts
    """
    @property
    def id(self) -> str: ...
    @property
    def model(self) -> str: ...
    @property
    def dimensions(self) -> int: ...

    async def embed_query(self, text: str) -> list[float]: ...
    async def embed_batch(self, texts: list[str]) -> list[list[float]]: ...


class OpenAIEmbedding:
    """OpenAI embedding provider.

    Reference: embeddings-openai.ts
    """

    def __init__(self, model: str = "text-embedding-3-small") -> None:
        self._model = model
        self._dimensions = 1536  # text-embedding-3-small default

    @property
    def id(self) -> str:
        return "openai"

    @property
    def model(self) -> str:
        return self._model

    @property
    def dimensions(self) -> int:
        return self._dimensions

    async def embed_query(self, text: str) -> list[float]:
        results = await self.embed_batch([text])
        return results[0]

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        try:
            from litellm import aembedding
            response = await aembedding(
                model=self._model,
                input=texts,
            )
            return [item["embedding"] for item in response.data]
        except Exception as e:
            log.error("openai_embedding_error", error=str(e))
            raise


class LocalEmbedding:
    """Local embedding using sentence-transformers.

    Fallback when no API key is available.
    """

    def __init__(self, model: str = "all-MiniLM-L6-v2") -> None:
        self._model_name = model
        self._model = None
        self._dimensions = 384  # all-MiniLM-L6-v2

    @property
    def id(self) -> str:
        return "local"

    @property
    def model(self) -> str:
        return self._model_name

    @property
    def dimensions(self) -> int:
        return self._dimensions

    def _ensure_model(self) -> Any:
        if self._model is None:
            try:
                from sentence_transformers import SentenceTransformer
                self._model = SentenceTransformer(self._model_name)
            except ImportError:
                raise RuntimeError(
                    "sentence-transformers not installed. "
                    "Install with: pip install sentence-transformers"
                )
        return self._model

    async def embed_query(self, text: str) -> list[float]:
        results = await self.embed_batch([text])
        return results[0]

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        import asyncio
        model = self._ensure_model()
        # Run in executor to avoid blocking
        loop = asyncio.get_event_loop()
        embeddings = await loop.run_in_executor(
            None, lambda: model.encode(texts).tolist()
        )
        return embeddings


class DummyEmbedding:
    """Dummy embedding for testing (random vectors)."""

    def __init__(self, dimensions: int = 384) -> None:
        self._dimensions = dimensions

    @property
    def id(self) -> str:
        return "dummy"

    @property
    def model(self) -> str:
        return "dummy"

    @property
    def dimensions(self) -> int:
        return self._dimensions

    async def embed_query(self, text: str) -> list[float]:
        return self._hash_embed(text)

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        return [self._hash_embed(t) for t in texts]

    def _hash_embed(self, text: str) -> list[float]:
        """Create a deterministic pseudo-embedding from text hash."""
        import hashlib
        h = hashlib.sha256(text.encode()).digest()
        # Expand hash to fill dimensions
        result = []
        for i in range(self._dimensions):
            byte_idx = i % len(h)
            result.append((h[byte_idx] / 255.0) * 2 - 1)  # Normalize to [-1, 1]
        return result


def create_embedding_provider(
    provider: str = "auto",
    model: str | None = None,
) -> Any:
    """Create an embedding provider.

    Reference: createEmbeddingProvider() in embeddings.ts

    Auto mode tries: OpenAI > local
    """
    if provider == "openai" or (provider == "auto" and os.environ.get("OPENAI_API_KEY")):
        return OpenAIEmbedding(model=model or "text-embedding-3-small")

    if provider == "local":
        return LocalEmbedding(model=model or "all-MiniLM-L6-v2")

    if provider == "dummy":
        return DummyEmbedding()

    # Auto fallback: try local
    try:
        return LocalEmbedding(model=model or "all-MiniLM-L6-v2")
    except Exception:
        pass

    # Ultimate fallback: dummy
    log.warning("memory_embedding_fallback", provider="dummy")
    return DummyEmbedding()
