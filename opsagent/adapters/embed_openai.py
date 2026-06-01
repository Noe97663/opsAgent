"""Real embedding adapter (OpenAI). Optional; only used on the real path."""

from __future__ import annotations

from opsagent.config import get_settings


class OpenAIEmbeddingAdapter:
    name = "openai"
    model = "text-embedding-3-small"
    dim = 1536

    def __init__(self) -> None:
        if not get_settings().openai_api_key:
            raise RuntimeError("OPENAI_API_KEY is not set; cannot use the openai embedding adapter.")

    def embed(self, texts: list[str]) -> list[list[float]]:
        from openai import OpenAI

        client = OpenAI(api_key=get_settings().openai_api_key)
        resp = client.embeddings.create(model=self.model, input=texts)
        return [d.embedding for d in resp.data]
