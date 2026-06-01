"""Finance tools (Section 6).

- ``schedule_payment`` is the only state-changing tool; it writes the mock ledger.
- ``approve`` / ``reject`` / ``request_info`` are non-state-changing records.

The ledger write is idempotent on ``idempotency_key`` (a unique constraint plus an
explicit pre-check), so retries after a simulated 429 can never double-act. A small
fault-injection hook lets tests simulate rate limits without real network calls.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select

from opsagent.db import session_scope
from opsagent.errors import RateLimitError
from opsagent.models import LedgerRow, ToolSpec

TOOLS: list[ToolSpec] = [
    ToolSpec(
        name="schedule_payment",
        params_schema={
            "vendor": "str",
            "invoice_id": "str",
            "amount": "float",
            "currency": "str",
        },
        state_changing=True,
        description="Schedule a vendor payment (writes the mock ledger).",
    ),
    ToolSpec(
        name="approve",
        params_schema={"invoice_id": "str"},
        state_changing=False,
        description="Record an approval disposition (no money movement).",
    ),
    ToolSpec(
        name="reject",
        params_schema={"invoice_id": "str", "reason": "str"},
        state_changing=False,
        description="Record a rejection disposition.",
    ),
    ToolSpec(
        name="request_info",
        params_schema={"invoice_id": "str", "reason": "str"},
        state_changing=False,
        description="Send a request-for-more-information message (no money movement).",
    ),
]

ALLOWLIST = {t.name for t in TOOLS}


@dataclass
class _GatewayFaults:
    """Test hook: fail the next ``remaining`` outbound calls with a 429."""

    remaining: int = 0
    retry_after: float | None = None
    seen_attempts: int = field(default=0)

    def trip(self) -> None:
        self.seen_attempts += 1
        if self.remaining > 0:
            self.remaining -= 1
            raise RateLimitError("simulated 429 from payment gateway", retry_after=self.retry_after)


# Module-level so tests can configure fault injection deterministically.
GATEWAY_FAULTS = _GatewayFaults()


def inject_rate_limit(times: int, retry_after: float | None = None) -> None:
    GATEWAY_FAULTS.remaining = times
    GATEWAY_FAULTS.retry_after = retry_after
    GATEWAY_FAULTS.seen_attempts = 0


def reset_faults() -> None:
    GATEWAY_FAULTS.remaining = 0
    GATEWAY_FAULTS.retry_after = None
    GATEWAY_FAULTS.seen_attempts = 0


def _schedule_payment(params: dict[str, Any]) -> dict[str, Any]:
    idem = params["idempotency_key"]

    # Idempotent: if this payment already landed, replay it with NO new side effect.
    with session_scope() as s:
        existing = s.execute(
            select(LedgerRow).where(LedgerRow.idempotency_key == idem)
        ).scalar_one_or_none()
        if existing is not None:
            return {
                "tool": "schedule_payment",
                "status": "already_scheduled",
                "ledger_id": existing.id,
                "idempotent": True,
            }

    # Simulated outbound rate limiting happens BEFORE any write, so a 429 never leaves a
    # partial side effect; retries re-enter here and the unique key keeps it single.
    GATEWAY_FAULTS.trip()

    with session_scope() as s:
        existing = s.execute(
            select(LedgerRow).where(LedgerRow.idempotency_key == idem)
        ).scalar_one_or_none()
        if existing is not None:
            return {
                "tool": "schedule_payment",
                "status": "already_scheduled",
                "ledger_id": existing.id,
                "idempotent": True,
            }
        row = LedgerRow(
            idempotency_key=idem,
            action_type="schedule_payment",
            params=params,
            amount=float(params.get("amount", 0.0)),
            currency=str(params.get("currency", "USD")),
        )
        s.add(row)
        s.flush()
        ledger_id = row.id

    return {
        "tool": "schedule_payment",
        "status": "scheduled",
        "ledger_id": ledger_id,
        "idempotent": False,
    }


def execute_tool(name: str, params: dict[str, Any]) -> dict[str, Any]:
    if name == "schedule_payment":
        return _schedule_payment(params)
    if name == "approve":
        return {"tool": "approve", "status": "approved", "invoice_id": params.get("invoice_id")}
    if name == "reject":
        return {"tool": "reject", "status": "rejected", "invoice_id": params.get("invoice_id")}
    if name == "request_info":
        return {
            "tool": "request_info",
            "status": "info_requested",
            "invoice_id": params.get("invoice_id"),
        }
    raise ValueError(f"Unknown tool {name!r}")
