"""Data-quality checks for finance items (Section 5.1 / 6).

Required fields, amount sanity, known currency, future-date, and missing-receipt-over-
threshold. (Duplicate detection is applied by the ingestion layer using ``dedupe_key``.)
Unknown *category* is intentionally NOT a blocking flag: such items proceed to the policy
step, where the absence of a matching policy triggers a grounded escalation.
"""

from __future__ import annotations

from datetime import date

from opsagent.config import AMOUNT_SANITY_MAX_USD, RECEIPT_REQUIRED_OVER_USD
from opsagent.models import QualityFlag
from domains.finance_invoices.schema import InvoicePayload

KNOWN_CURRENCIES = frozenset({"USD", "EUR", "GBP", "CAD"})


def quality_checks(payload: InvoicePayload) -> list[QualityFlag]:
    flags: list[QualityFlag] = []

    for field_name in ("vendor", "invoice_id", "submitter", "category"):
        if not str(getattr(payload, field_name, "")).strip():
            flags.append(
                QualityFlag(
                    code="missing_required_field",
                    message=f"Required field '{field_name}' is missing or empty.",
                    severity="error",
                )
            )

    if payload.amount <= 0:
        flags.append(
            QualityFlag(
                code="amount_non_positive",
                message=f"Amount must be positive (got {payload.amount}).",
                severity="error",
            )
        )
    elif payload.amount > AMOUNT_SANITY_MAX_USD:
        flags.append(
            QualityFlag(
                code="amount_too_large",
                message=f"Amount {payload.amount} exceeds the sanity bound.",
                severity="error",
            )
        )

    if payload.currency.upper() not in KNOWN_CURRENCIES:
        flags.append(
            QualityFlag(
                code="unknown_currency",
                message=f"Currency '{payload.currency}' is not recognised.",
                severity="error",
            )
        )

    if payload.date > date.today():
        flags.append(
            QualityFlag(
                code="future_date",
                message=f"Item date {payload.date.isoformat()} is in the future.",
                severity="error",
            )
        )

    if payload.amount >= RECEIPT_REQUIRED_OVER_USD and not payload.has_receipt:
        flags.append(
            QualityFlag(
                code="missing_receipt",
                message=(
                    f"Receipt required for amounts >= ${RECEIPT_REQUIRED_OVER_USD:,.0f}; "
                    "none attached."
                ),
                severity="error",
            )
        )

    return flags
