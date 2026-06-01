"""FinanceInvoicesPack — implements ``opsagent.models.DomainPack`` (Section 6).

Touches no engine internals: it supplies the payload model, quality checks, policy-corpus
path, tools/allowlist, the auto-approve envelope, the decision rubric, dedupe + action
parameter builders, and tool execution. The engine drives everything through this surface.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from opsagent.config import AUTO_APPROVE_LIMIT_USD, CONFIDENCE_THRESHOLD
from opsagent.models import Case, QualityFlag, ToolSpec
from domains.finance_invoices import quality_checks as qc
from domains.finance_invoices import tools as finance_tools
from domains.finance_invoices.schema import InvoicePayload

_HERE = Path(__file__).parent


class FinanceInvoicesPack:
    name = "finance_invoices"
    PayloadModel = InvoicePayload

    # -- ingestion surface ----------------------------------------------------------
    def quality_checks(
        self, payload: InvoicePayload, *, existing_keys: set[str]
    ) -> list[QualityFlag]:
        return qc.quality_checks(payload)

    def dedupe_key(self, payload: InvoicePayload) -> str:
        return f"{payload.vendor.lower()}|{payload.invoice_id.lower()}|{payload.amount:.2f}"

    def policy_corpus_path(self) -> str:
        return str(_HERE / "policy_corpus")

    # -- tools ----------------------------------------------------------------------
    def tools(self) -> list[ToolSpec]:
        return list(finance_tools.TOOLS)

    def allowlist(self) -> set[str]:
        return set(finance_tools.ALLOWLIST)

    def execute_tool(self, name: str, params: dict[str, Any]) -> dict[str, Any]:
        return finance_tools.execute_tool(name, params)

    def action_params(self, case: Case, action_type: str) -> dict[str, Any]:
        p = case.payload
        if action_type == "schedule_payment":
            return {
                "vendor": p.get("vendor"),
                "invoice_id": p.get("invoice_id"),
                "amount": float(p.get("amount", 0.0)),
                "currency": p.get("currency", "USD"),
            }
        if action_type == "reject":
            return {"invoice_id": p.get("invoice_id"), "reason": "policy_violation"}
        if action_type == "request_info":
            return {"invoice_id": p.get("invoice_id"), "reason": "missing_or_invalid_fields"}
        if action_type == "approve":
            return {"invoice_id": p.get("invoice_id")}
        return {"invoice_id": p.get("invoice_id")}

    # -- auto-approve envelope ------------------------------------------------------
    def auto_approve(self, case: Case, decision: dict[str, Any]) -> tuple[bool, str]:
        """Auto-approve only a compliant, small, high-confidence payment with no flags."""
        if decision.get("disposition") != "approve":
            return False, "disposition is not 'approve'"

        amount = float(case.payload.get("amount", 0.0))
        if amount >= AUTO_APPROVE_LIMIT_USD:
            return (
                False,
                f"amount ${amount:,.2f} >= auto-approve limit ${AUTO_APPROVE_LIMIT_USD:,.0f}",
            )

        blocking = [f for f in case.quality_flags if f.severity == "error"]
        if blocking:
            return False, f"{len(blocking)} blocking quality flag(s)"

        confidence = float(decision.get("confidence") or 0.0)
        if confidence < CONFIDENCE_THRESHOLD:
            return False, f"confidence {confidence:.2f} < {CONFIDENCE_THRESHOLD:.2f}"

        if not decision.get("cited_chunk_ids"):
            return False, "no policy citations"

        return True, (
            f"amount ${amount:,.2f} < ${AUTO_APPROVE_LIMIT_USD:,.0f}, compliant with "
            f"citations, confidence {confidence:.2f}"
        )

    # -- decision rubric ------------------------------------------------------------
    def decision_rubric(self) -> str:
        return (_HERE / "decision_rubric.md").read_text(encoding="utf-8")
