"""Workflow steps: validator / policy / decision / router (Section 5.2).

Each step calls the LLM adapter with a structured-output schema, records an
``AgentDecision`` (with an input digest for reproducibility), and writes an audit event.
The policy step grounds its findings in RAG citations and escalates when no policy is
retrieved.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from opsagent.adapters.llm_base import LLMAdapter
from opsagent.adapters.llm_mock import PROMPT_VERSION
from opsagent.engine import audit, rag
from opsagent.models import AgentDecision, Case, Citation, DomainPack

# Structured-output schemas (also used to instruct the real adapter).
VALIDATOR_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "complete": {"type": "boolean"},
        "issues": {"type": "array", "items": {"type": "string"}},
        "needs_info": {"type": "boolean"},
        "route": {"enum": ["continue", "request_info"]},
        "confidence": {"type": "number"},
    },
    "required": ["complete", "route"],
}

POLICY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "policy_found": {"type": "boolean"},
        "compliant": {"type": "boolean"},
        "prohibited": {"type": "boolean"},
        "limit_usd": {"type": ["number", "null"]},
        "escalate": {"type": "boolean"},
        "findings": {"type": "array", "items": {"type": "string"}},
        "cited_chunk_ids": {"type": "array", "items": {"type": "string"}},
        "confidence": {"type": "number"},
    },
    "required": ["policy_found", "escalate", "cited_chunk_ids"],
}

DECISION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "disposition": {"enum": ["approve", "reject", "request_info", "escalate"]},
        "rationale": {"type": "string"},
        "confidence": {"type": "number"},
        "cited_chunk_ids": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["disposition", "rationale", "confidence"],
}

ROUTER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "action_type": {"type": ["string", "null"]},
        "status_hint": {"type": "string"},
        "confidence": {"type": "number"},
    },
    "required": ["status_hint"],
}


def _digest(obj: Any) -> str:
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()[:16]


def run_validator(adapter: LLMAdapter, case: Case) -> AgentDecision:
    context = {"quality_flags": [f.model_dump() for f in case.quality_flags]}
    output = adapter.complete_structured(
        step="validator",
        prompt="Confirm the item is complete and free of blocking quality issues.",
        schema=VALIDATOR_SCHEMA,
        context=context,
    )
    decision = AgentDecision(
        step="validator",
        adapter=adapter.name,
        model=adapter.model,
        prompt_version=PROMPT_VERSION,
        input_digest=_digest(context),
        output=output,
        confidence=output.get("confidence"),
    )
    audit.append(
        event_type="decided",
        actor="agent:validator",
        case_id=case.id,
        payload={"step": "validator", "output": output},
    )
    return decision


def run_policy(
    adapter: LLMAdapter, case: Case, pack: DomainPack
) -> tuple[AgentDecision, dict[str, Any]]:
    query = rag.build_query(case.payload)
    retrieval = rag.retrieve(pack.name, query)
    context = {
        "payload": case.payload,
        "retrieved": [
            {"chunk_id": c.chunk_id, "doc": c.doc, "text": c.text, "score": c.score}
            for c in retrieval.chunks
        ],
        "policy_found": retrieval.policy_found,
    }
    output = adapter.complete_structured(
        step="policy",
        prompt=(
            "Judge policy compliance using ONLY the retrieved passages. Cite chunk ids. "
            "If no policy was retrieved, escalate — do not invent policy."
        ),
        schema=POLICY_SCHEMA,
        context=context,
    )

    cited_ids = set(output.get("cited_chunk_ids", []))
    citations: list[Citation] = [c for c in retrieval.citations() if c.chunk_id in cited_ids]
    decision = AgentDecision(
        step="policy",
        adapter=adapter.name,
        model=adapter.model,
        prompt_version=PROMPT_VERSION,
        input_digest=_digest(context),
        output=output,
        confidence=output.get("confidence"),
        citations=citations,
    )

    if not output.get("policy_found", False):
        audit.append(
            event_type="policy_not_found",
            actor="agent:policy",
            case_id=case.id,
            payload={"query": query, "best_score": retrieval.best_score},
        )
    audit.append(
        event_type="decided",
        actor="agent:policy",
        case_id=case.id,
        payload={
            "step": "policy",
            "output": output,
            "citations": [c.model_dump() for c in citations],
        },
    )
    return decision, output


def run_decision(
    adapter: LLMAdapter, case: Case, policy_output: dict[str, Any]
) -> AgentDecision:
    context = {
        "payload": case.payload,
        "policy_output": policy_output,
        "quality_flags": [f.model_dump() for f in case.quality_flags],
    }
    output = adapter.complete_structured(
        step="decision",
        prompt="Propose a disposition with rationale and confidence, grounded in policy.",
        schema=DECISION_SCHEMA,
        context=context,
    )
    cited_ids = set(output.get("cited_chunk_ids", []))
    # Reuse the citations resolved in the policy step.
    policy_decision = next((d for d in case.decisions if d.step == "policy"), None)
    citations = (
        [c for c in policy_decision.citations if c.chunk_id in cited_ids]
        if policy_decision
        else []
    )
    decision = AgentDecision(
        step="decision",
        adapter=adapter.name,
        model=adapter.model,
        prompt_version=PROMPT_VERSION,
        input_digest=_digest(context),
        output=output,
        confidence=output.get("confidence"),
        citations=citations,
    )
    audit.append(
        event_type="decided",
        actor="agent:decision",
        case_id=case.id,
        payload={"step": "decision", "output": output},
    )
    return decision


def run_router(adapter: LLMAdapter, case: Case, decision_output: dict[str, Any]) -> AgentDecision:
    context = {"disposition": decision_output.get("disposition")}
    output = adapter.complete_structured(
        step="router",
        prompt="Map the disposition to an action type and next status.",
        schema=ROUTER_SCHEMA,
        context=context,
    )
    decision = AgentDecision(
        step="router",
        adapter=adapter.name,
        model=adapter.model,
        prompt_version=PROMPT_VERSION,
        input_digest=_digest(context),
        output=output,
        confidence=output.get("confidence"),
    )
    audit.append(
        event_type="decided",
        actor="agent:router",
        case_id=case.id,
        payload={"step": "router", "output": output},
    )
    return decision
