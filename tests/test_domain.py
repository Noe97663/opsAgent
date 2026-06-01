"""Finance domain-pack unit tests: auto-approve envelope + tool semantics."""

from __future__ import annotations

from opsagent.models import ToolSpec


def test_allowlist_has_all_four_tools(pack) -> None:  # type: ignore[no-untyped-def]
    assert pack.allowlist() == {"approve", "reject", "request_info", "schedule_payment"}


def test_only_schedule_payment_is_state_changing(pack) -> None:  # type: ignore[no-untyped-def]
    by_name: dict[str, ToolSpec] = {t.name: t for t in pack.tools()}
    assert by_name["schedule_payment"].state_changing is True
    assert by_name["approve"].state_changing is False
    assert by_name["reject"].state_changing is False
    assert by_name["request_info"].state_changing is False


def test_auto_approve_accepts_small_compliant(pack) -> None:  # type: ignore[no-untyped-def]
    from tests.conftest import make_case

    case = make_case(pack, amount=250.0)
    decision = {"disposition": "approve", "confidence": 0.95, "cited_chunk_ids": ["x#0"]}
    ok, reason = pack.auto_approve(case, decision)
    assert ok is True, reason


def test_auto_approve_rejects_over_limit(pack) -> None:  # type: ignore[no-untyped-def]
    from tests.conftest import make_case

    case = make_case(pack, amount=5000.0)
    decision = {"disposition": "approve", "confidence": 0.95, "cited_chunk_ids": ["x#0"]}
    ok, _ = pack.auto_approve(case, decision)
    assert ok is False


def test_auto_approve_rejects_low_confidence(pack) -> None:  # type: ignore[no-untyped-def]
    from tests.conftest import make_case

    case = make_case(pack, amount=100.0)
    decision = {"disposition": "approve", "confidence": 0.5, "cited_chunk_ids": ["x#0"]}
    ok, _ = pack.auto_approve(case, decision)
    assert ok is False


def test_auto_approve_requires_citations(pack) -> None:  # type: ignore[no-untyped-def]
    from tests.conftest import make_case

    case = make_case(pack, amount=100.0)
    decision = {"disposition": "approve", "confidence": 0.95, "cited_chunk_ids": []}
    ok, _ = pack.auto_approve(case, decision)
    assert ok is False


def test_dedupe_key_stable(pack) -> None:  # type: ignore[no-untyped-def]
    from domains.finance_invoices.schema import InvoicePayload

    p = InvoicePayload.model_validate(
        {
            "vendor": "Acme",
            "invoice_id": "X1",
            "submitter": "a",
            "date": "2026-01-01",
            "currency": "USD",
            "amount": 12.5,
            "category": "travel",
        }
    )
    assert pack.dedupe_key(p) == "acme|x1|12.50"
