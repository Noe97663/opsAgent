"""Deterministic, key-free LLM adapter.

This is NOT a language model — it is a deterministic rule engine that emits the same
structured outputs a well-behaved LLM would, so the entire ingest -> run -> approve ->
commit -> audit pipeline is provable with no API key and no spend. Its policy/decision
logic is *grounded in the retrieved policy chunks*: limits and prohibitions are parsed
from the retrieved text, and if no policy is retrieved it escalates rather than guessing.
"""

from __future__ import annotations

import re
from typing import Any

PROMPT_VERSION = "mock-v1"

_LIMIT_RE = re.compile(r"LIMIT_USD:\s*\$?([0-9][0-9,]*)", re.IGNORECASE)
_PROHIBITED_RE = re.compile(r"PROHIBITED:\s*(.+)", re.IGNORECASE)

# Quality-flag codes that mean "ask the submitter to fix it" (route to request_info).
_NEEDS_INFO_CODES = frozenset(
    {
        "missing_required_field",
        "amount_non_positive",
        "amount_too_large",
        "unknown_currency",
        "future_date",
        "missing_receipt",
    }
)


def _parse_int(s: str) -> float:
    return float(s.replace(",", ""))


class MockLLMAdapter:
    name = "mock"
    model = "mock-llm-v1"

    def complete_structured(
        self,
        *,
        step: str,
        prompt: str,
        schema: dict[str, Any],
        context: dict[str, Any],
    ) -> dict[str, Any]:
        if step == "validator":
            return self._validator(context)
        if step == "policy":
            return self._policy(context)
        if step == "decision":
            return self._decision(context)
        if step == "router":
            return self._router(context)
        raise ValueError(f"MockLLMAdapter: unknown step {step!r}")

    # -- validator -------------------------------------------------------------------
    def _validator(self, context: dict[str, Any]) -> dict[str, Any]:
        flags = context.get("quality_flags", [])
        error_info_codes = {
            f["code"] for f in flags if f.get("severity") == "error" and f["code"] in _NEEDS_INFO_CODES
        }
        needs_info = bool(error_info_codes)
        return {
            "complete": not needs_info,
            "issues": [f["message"] for f in flags],
            "needs_info": needs_info,
            "route": "request_info" if needs_info else "continue",
            "confidence": 0.99,
        }

    # -- policy (RAG-grounded) -------------------------------------------------------
    def _policy(self, context: dict[str, Any]) -> dict[str, Any]:
        retrieved: list[dict[str, Any]] = context.get("retrieved", [])
        policy_found: bool = context.get("policy_found", False)
        payload = context.get("payload", {})
        category = str(payload.get("category", "")).lower()

        if not policy_found or not retrieved:
            # No grounding -> never invent policy. Escalate.
            return {
                "policy_found": False,
                "compliant": False,
                "prohibited": False,
                "limit_usd": None,
                "escalate": True,
                "findings": ["No applicable policy was retrieved for this item; escalating."],
                "cited_chunk_ids": [],
                "confidence": 0.99,
            }

        # Parse limits and prohibitions strictly from retrieved text.
        limit_usd: float | None = None
        prohibited_terms: set[str] = set()
        cited: list[str] = []
        for chunk in retrieved:
            text = chunk.get("text", "")
            if limit_usd is None:
                m = _LIMIT_RE.search(text)
                if m:
                    limit_usd = _parse_int(m.group(1))
                    cited.append(chunk["chunk_id"])
            pm = _PROHIBITED_RE.search(text)
            if pm:
                terms = {t.strip().lower().replace(" ", "_") for t in pm.group(1).split(",")}
                prohibited_terms |= terms
                if category in terms:
                    cited.append(chunk["chunk_id"])

        prohibited = category in prohibited_terms
        if not cited:
            # Still grounded in the top chunk even if no structured marker matched.
            cited = [retrieved[0]["chunk_id"]]

        findings: list[str] = []
        if prohibited:
            findings.append(f"Category '{category}' is on the prohibited list.")
        if limit_usd is not None:
            findings.append(f"Applicable per-transaction limit is ${limit_usd:,.0f}.")
        if not findings:
            findings.append("Retrieved policy applies; see cited passages.")

        return {
            "policy_found": True,
            "compliant": not prohibited,
            "prohibited": prohibited,
            "limit_usd": limit_usd,
            "escalate": prohibited,
            "findings": findings,
            "cited_chunk_ids": sorted(set(cited)),
            "confidence": 0.95,
        }

    # -- decision --------------------------------------------------------------------
    def _decision(self, context: dict[str, Any]) -> dict[str, Any]:
        payload = context.get("payload", {})
        policy = context.get("policy_output", {})
        flags = context.get("quality_flags", [])
        amount = float(payload.get("amount", 0.0))
        cited = list(policy.get("cited_chunk_ids", []))

        if not policy.get("policy_found", False) or policy.get("escalate", False):
            reason = (
                "Category is prohibited by policy."
                if policy.get("prohibited")
                else "No applicable policy found; cannot decide safely."
            )
            return {
                "disposition": "escalate",
                "rationale": reason,
                "confidence": 0.99,
                "cited_chunk_ids": cited,
            }

        if any(f["code"] == "duplicate" for f in flags):
            return {
                "disposition": "reject",
                "rationale": "Item appears to be a duplicate of an already-ingested case.",
                "confidence": 0.97,
                "cited_chunk_ids": cited,
            }

        limit = policy.get("limit_usd")
        if limit is not None and amount > float(limit):
            return {
                "disposition": "reject",
                "rationale": (
                    f"Amount ${amount:,.2f} exceeds the policy limit of ${float(limit):,.0f} "
                    f"for category '{payload.get('category')}'."
                ),
                "confidence": 0.96,
                "cited_chunk_ids": cited,
            }

        return {
            "disposition": "approve",
            "rationale": (
                f"Amount ${amount:,.2f} is within the ${float(limit):,.0f} limit and the item "
                "is policy-compliant with no blocking quality flags."
                if limit is not None
                else f"Amount ${amount:,.2f} is policy-compliant with no blocking quality flags."
            ),
            "confidence": 0.95,
            "cited_chunk_ids": cited,
        }

    # -- router ----------------------------------------------------------------------
    def _router(self, context: dict[str, Any]) -> dict[str, Any]:
        disposition = context.get("disposition", "escalate")
        mapping = {
            "approve": ("schedule_payment", "decision_proposed"),
            "reject": ("reject", "rejected"),
            "request_info": ("request_info", "decision_proposed"),
            "escalate": (None, "escalated"),
        }
        action_type, status_hint = mapping.get(disposition, (None, "escalated"))
        return {
            "action_type": action_type,
            "status_hint": status_hint,
            "confidence": 0.99,
        }
