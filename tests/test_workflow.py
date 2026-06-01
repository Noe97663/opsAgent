"""End-to-end workflow behaviour on the mock adapter."""

from __future__ import annotations

from opsagent.engine import audit, workflow
from opsagent.store import load_case


def _run(pack, **overrides):  # type: ignore[no-untyped-def]
    from tests.conftest import make_case

    case = make_case(pack, **overrides)
    return workflow.run_case(case.id, adapter_name="mock"), case.id


def test_small_compliant_auto_approves_and_commits(pack) -> None:  # type: ignore[no-untyped-def]
    result, case_id = _run(pack, amount=250.0, category="travel")
    assert result.disposition == "approve"
    assert result.requires_approval is False
    assert result.status == "committed"
    case = load_case(case_id)
    assert case is not None and case.committed_action_id is not None


def test_large_compliant_requires_approval(pack) -> None:  # type: ignore[no-untyped-def]
    result, _ = _run(pack, amount=4500.0, category="travel")
    assert result.disposition == "approve"
    assert result.requires_approval is True
    assert result.status == "awaiting_approval"


def test_over_limit_rejected(pack) -> None:  # type: ignore[no-untyped-def]
    result, _ = _run(pack, amount=800.0, category="meals")
    assert result.disposition == "reject"
    assert result.status == "rejected"


def test_missing_receipt_requests_info(pack) -> None:  # type: ignore[no-untyped-def]
    result, _ = _run(pack, amount=300.0, category="office_supplies", attachment_ref=None)
    assert result.disposition == "request_info"


def test_prohibited_escalates(pack) -> None:  # type: ignore[no-untyped-def]
    result, _ = _run(pack, amount=200.0, category="alcohol")
    assert result.disposition == "escalate"
    assert result.status == "escalated"


def test_no_policy_escalates_and_audits_policy_not_found(pack) -> None:  # type: ignore[no-untyped-def]
    result, case_id = _run(pack, amount=500.0, category="cryptocurrency", vendor="Zephyr Holdings")
    assert result.disposition == "escalate"
    assert result.status == "escalated"
    events = [e.event_type for e in audit.for_case(case_id)]
    assert "policy_not_found" in events


def test_policy_decision_carries_citations(pack) -> None:  # type: ignore[no-untyped-def]
    _, case_id = _run(pack, amount=250.0, category="travel")
    case = load_case(case_id)
    assert case is not None
    policy = next(d for d in case.decisions if d.step == "policy")
    assert policy.citations, "policy decision must cite retrieved chunks"


def test_run_is_idempotent(pack) -> None:  # type: ignore[no-untyped-def]
    result1, case_id = _run(pack, amount=250.0)
    result2 = workflow.run_case(case_id, adapter_name="mock")
    assert result2.status == result1.status  # already processed -> no change
