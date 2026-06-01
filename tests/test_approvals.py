"""Approvals + RBAC (Section 5.5)."""

from __future__ import annotations

import pytest

from opsagent.engine import approvals
from opsagent.engine.broker import ActionBroker, RetryPolicy
from opsagent.errors import NotAuthorized


def _propose_payment(pack, amount: float):  # type: ignore[no-untyped-def]
    from tests.conftest import make_case

    case = make_case(pack, amount=amount)
    broker = ActionBroker(pack, retry_policy=RetryPolicy(base_delay=0.0), sleeper=lambda _d: None)
    action = broker.propose(
        case=case,
        action_type="schedule_payment",
        params=pack.action_params(case, "schedule_payment"),
        rationale="needs approval",
        within_auto_limit=False,
        requires_approval=True,
    )
    return broker, action


def test_submitter_cannot_approve(pack) -> None:  # type: ignore[no-untyped-def]
    _, action = _propose_payment(pack, 5000.0)
    with pytest.raises(approvals.PermissionDenied):
        approvals.approve(action.id, approver="alice", role="submitter")
    assert approvals.has_valid_approval(action.id) is False


def test_approver_can_approve_and_unblocks_commit(pack) -> None:  # type: ignore[no-untyped-def]
    broker, action = _propose_payment(pack, 5000.0)
    approvals.approve(action.id, approver="bob", role="approver")
    assert approvals.has_valid_approval(action.id) is True
    result = broker.commit(action.id)
    assert result.committed is True


def test_amount_over_admin_threshold_requires_admin(pack) -> None:  # type: ignore[no-untyped-def]
    # 30k exceeds the admin threshold (25k); an approver is insufficient.
    broker, action = _propose_payment(pack, 30000.0)
    with pytest.raises(approvals.PermissionDenied):
        approvals.approve(action.id, approver="bob", role="approver")

    # Commit is still blocked without a valid approval.
    with pytest.raises(NotAuthorized):
        broker.commit(action.id)

    # An admin can authorise it.
    approvals.approve(action.id, approver="carol", role="admin")
    assert broker.commit(action.id).committed is True


def test_queue_lists_pending_actions(pack) -> None:  # type: ignore[no-untyped-def]
    _propose_payment(pack, 5000.0)
    queue = approvals.list_queue()
    assert len(queue) == 1
    assert queue[0].type == "schedule_payment"
