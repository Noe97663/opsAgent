"""Metrics summary."""

from __future__ import annotations

from opsagent.engine import metrics, workflow


def test_metrics_after_run(pack) -> None:  # type: ignore[no-untyped-def]
    from tests.conftest import make_case

    make_case(pack, amount=250.0, invoice_id="A")  # auto-approve
    make_case(pack, amount=4500.0, invoice_id="B")  # needs approval
    make_case(pack, amount=200.0, category="alcohol", invoice_id="C")  # escalate
    workflow.run_all("finance_invoices", adapter_name="mock")

    m = metrics.compute_metrics(domain="finance_invoices")
    assert m.cases_processed == 3
    assert 0.0 <= m.auto_approve_rate <= 1.0
    assert m.escalation_rate > 0.0
    assert m.policy_citation_rate > 0.0  # policy-reaching cases carry citations
    assert "committed" in m.by_status or "awaiting_approval" in m.by_status
