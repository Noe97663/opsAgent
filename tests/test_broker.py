"""ActionBroker — the safety core (Section 5.4 / 8.2 critical checks)."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from opsagent.db import session_scope
from opsagent.engine import approvals
from opsagent.engine.broker import ActionBroker, RetryPolicy
from opsagent.errors import NotAllowlisted, NotAuthorized
from opsagent.models import LedgerRow
from domains.finance_invoices import tools as finance_tools


def _ledger_count() -> int:
    with session_scope() as s:
        return s.execute(select(func.count()).select_from(LedgerRow)).scalar_one()


def _broker(pack):  # type: ignore[no-untyped-def]
    # No-op sleeper so retry/backoff tests run instantly.
    return ActionBroker(pack, retry_policy=RetryPolicy(max_attempts=5, base_delay=0.0), sleeper=lambda _d: None)


def test_propose_has_no_side_effects(pack) -> None:  # type: ignore[no-untyped-def]
    from tests.conftest import make_case

    case = make_case(pack, amount=250.0)
    broker = _broker(pack)
    action = broker.propose(
        case=case,
        action_type="schedule_payment",
        params=pack.action_params(case, "schedule_payment"),
        rationale="ok",
        within_auto_limit=True,
        requires_approval=False,
    )
    assert action.dry_run is True
    assert action.state_changing is True
    # propose() must NOT touch the ledger.
    assert _ledger_count() == 0


def test_commit_within_auto_limit_writes_ledger_once(pack) -> None:  # type: ignore[no-untyped-def]
    from tests.conftest import make_case

    case = make_case(pack, amount=250.0)
    broker = _broker(pack)
    action = broker.propose(
        case=case,
        action_type="schedule_payment",
        params=pack.action_params(case, "schedule_payment"),
        rationale="auto",
        within_auto_limit=True,
        requires_approval=False,
    )
    r1 = broker.commit(action.id)
    assert r1.committed is True
    assert r1.idempotent_replay is False
    assert _ledger_count() == 1

    # Idempotency: a double-commit is a true no-op that replays the prior result.
    r2 = broker.commit(action.id)
    assert r2.idempotent_replay is True
    assert r2.result == r1.result
    assert _ledger_count() == 1


def test_commit_refused_without_authorization_then_allowed(pack) -> None:  # type: ignore[no-untyped-def]
    from tests.conftest import make_case

    case = make_case(pack, amount=5000.0)  # over the auto-approve limit
    broker = _broker(pack)
    action = broker.propose(
        case=case,
        action_type="schedule_payment",
        params=pack.action_params(case, "schedule_payment"),
        rationale="needs approval",
        within_auto_limit=False,
        requires_approval=True,
    )

    with pytest.raises(NotAuthorized):
        broker.commit(action.id)
    assert _ledger_count() == 0

    # A valid approval by an approver unblocks the commit.
    approvals.approve(action.id, approver="bob", role="approver", note="ok")
    r = broker.commit(action.id)
    assert r.committed is True
    assert _ledger_count() == 1


def test_non_allowlisted_action_is_rejected(pack) -> None:  # type: ignore[no-untyped-def]
    from tests.conftest import make_case

    case = make_case(pack)
    broker = _broker(pack)
    with pytest.raises(NotAllowlisted):
        broker.propose(
            case=case,
            action_type="wire_transfer_to_random_iban",
            params={"amount": 1.0},
            rationale="nope",
            within_auto_limit=True,
            requires_approval=False,
        )


def test_retries_use_backoff_and_stay_idempotent_under_429(pack) -> None:  # type: ignore[no-untyped-def]
    from tests.conftest import make_case

    case = make_case(pack, amount=250.0)
    broker = _broker(pack)
    action = broker.propose(
        case=case,
        action_type="schedule_payment",
        params=pack.action_params(case, "schedule_payment"),
        rationale="auto",
        within_auto_limit=True,
        requires_approval=False,
    )

    # Fail the first two outbound attempts with a simulated 429, then succeed.
    finance_tools.inject_rate_limit(2, retry_after=0.0)
    result = broker.commit(action.id)
    assert result.committed is True
    # Exactly one ledger row despite the retries (idempotent under rate limiting).
    assert _ledger_count() == 1
    assert finance_tools.GATEWAY_FAULTS.seen_attempts == 3  # 2 failures + 1 success


def test_retries_give_up_after_max_attempts(pack) -> None:  # type: ignore[no-untyped-def]
    from opsagent.errors import RateLimitError
    from tests.conftest import make_case

    case = make_case(pack, amount=250.0)
    broker = ActionBroker(
        pack, retry_policy=RetryPolicy(max_attempts=3, base_delay=0.0), sleeper=lambda _d: None
    )
    action = broker.propose(
        case=case,
        action_type="schedule_payment",
        params=pack.action_params(case, "schedule_payment"),
        rationale="auto",
        within_auto_limit=True,
        requires_approval=False,
    )
    finance_tools.inject_rate_limit(99)  # always rate-limited
    with pytest.raises(RateLimitError):
        broker.commit(action.id)
    assert _ledger_count() == 0  # never committed -> no side effect
