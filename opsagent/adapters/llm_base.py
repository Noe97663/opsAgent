"""LLM adapter protocol: structured output / tool calling.

Every workflow step asks the adapter to produce a JSON object conforming to a step
schema. The mock adapter is deterministic and key-free; the real adapter uses the
provider's structured-output / tool-calling API.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class LLMAdapter(Protocol):
    name: str
    model: str

    def complete_structured(
        self,
        *,
        step: str,
        prompt: str,
        schema: dict[str, Any],
        context: dict[str, Any],
    ) -> dict[str, Any]:
        """Return a dict conforming to ``schema`` for the given workflow ``step``.

        ``context`` carries the structured inputs (payload, quality flags, retrieved
        policy chunks) the step depends on. Implementations MUST NOT assert any policy
        not present in ``context`` — grounding/escalation is enforced by the caller, but
        adapters should respect it.
        """
        ...
