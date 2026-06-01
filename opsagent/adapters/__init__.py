"""LLM and embedding adapters (mock + real) and source adapters."""

from __future__ import annotations

from opsagent.adapters.embed_base import EmbeddingAdapter
from opsagent.adapters.embed_mock import MockEmbeddingAdapter
from opsagent.adapters.llm_base import LLMAdapter
from opsagent.adapters.llm_mock import MockLLMAdapter


def get_llm_adapter(name: str) -> LLMAdapter:
    """Resolve an LLM adapter by name. ``mock`` needs no API key."""
    if name == "mock":
        return MockLLMAdapter()
    if name in ("openai", "anthropic"):
        from opsagent.adapters.llm_openai import OpenAILLMAdapter

        return OpenAILLMAdapter(provider=name)
    raise ValueError(f"Unknown LLM adapter: {name!r}")


def get_embedding_adapter(name: str) -> EmbeddingAdapter:
    """Resolve an embedding adapter by name. ``mock`` needs no API key."""
    if name == "mock":
        return MockEmbeddingAdapter()
    if name in ("openai", "anthropic"):
        from opsagent.adapters.embed_openai import OpenAIEmbeddingAdapter

        return OpenAIEmbeddingAdapter()
    raise ValueError(f"Unknown embedding adapter: {name!r}")


__all__ = [
    "EmbeddingAdapter",
    "LLMAdapter",
    "MockEmbeddingAdapter",
    "MockLLMAdapter",
    "get_embedding_adapter",
    "get_llm_adapter",
]
