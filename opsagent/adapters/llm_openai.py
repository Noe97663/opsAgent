"""Real LLM adapter using structured outputs / tool calling.

Supports OpenAI and Anthropic. Implemented but optional: it is only used when
``--adapter openai``/``anthropic`` is selected AND the corresponding key is in the
environment. The mock pipeline never imports the provider SDKs.

NOTE: this adapter is wired but has not been exercised against a live API in this build
(see VERIFICATION.md). The prompt/response-schema plumbing is in place; a key holder can
run ``opsagent run --all --adapter openai`` to use it.
"""

from __future__ import annotations

import json
from typing import Any

from opsagent.config import get_settings


class OpenAILLMAdapter:
    def __init__(self, provider: str = "openai", model: str | None = None) -> None:
        self.provider = provider
        settings = get_settings()
        if provider == "openai":
            if not settings.openai_api_key:
                raise RuntimeError("OPENAI_API_KEY is not set; cannot use the openai adapter.")
            self.name = "openai"
            self.model = model or "gpt-4o-2024-08-06"
        elif provider == "anthropic":
            if not settings.anthropic_api_key:
                raise RuntimeError(
                    "ANTHROPIC_API_KEY is not set; cannot use the anthropic adapter."
                )
            self.name = "anthropic"
            self.model = model or "claude-sonnet-4-6"
        else:
            raise ValueError(f"Unknown provider {provider!r}")

    def complete_structured(
        self,
        *,
        step: str,
        prompt: str,
        schema: dict[str, Any],
        context: dict[str, Any],
    ) -> dict[str, Any]:
        system = (
            "You are a back-office operations agent. Respond ONLY with a JSON object that "
            "conforms to the provided schema. Ground every policy claim in the supplied "
            "retrieved passages and cite their chunk ids. If no relevant policy is "
            "provided, set the escalate/policy_found fields accordingly — never invent policy."
        )
        user = (
            f"STEP: {step}\n\n{prompt}\n\n"
            f"CONTEXT (JSON):\n{json.dumps(context, default=str, indent=2)}\n\n"
            f"RESPONSE JSON SCHEMA:\n{json.dumps(schema, indent=2)}"
        )
        if self.provider == "openai":
            return self._openai(system, user, schema)
        return self._anthropic(system, user)

    def _openai(self, system: str, user: str, schema: dict[str, Any]) -> dict[str, Any]:
        from openai import OpenAI

        client = OpenAI(api_key=get_settings().openai_api_key)
        resp = client.chat.completions.create(
            model=self.model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            response_format={"type": "json_object"},
            temperature=0,
        )
        content = resp.choices[0].message.content or "{}"
        return json.loads(content)

    def _anthropic(self, system: str, user: str) -> dict[str, Any]:
        import anthropic

        client = anthropic.Anthropic(api_key=get_settings().anthropic_api_key)
        resp = client.messages.create(
            model=self.model,
            max_tokens=1024,
            system=system,
            messages=[{"role": "user", "content": user + "\n\nReturn only the JSON object."}],
        )
        text = "".join(block.text for block in resp.content if block.type == "text")
        start, end = text.find("{"), text.rfind("}")
        return json.loads(text[start : end + 1])
