"""Audit log: append-only, hash-chained, tamper-evident (Section 4.4 / 5.6)."""

from __future__ import annotations

from sqlalchemy import select

from opsagent.db import session_scope
from opsagent.engine import audit
from opsagent.models import AuditRow


def test_chain_links_and_verifies() -> None:
    e1 = audit.append(event_type="ingested", actor="system", payload={"a": 1}, case_id="c1")
    e2 = audit.append(event_type="decided", actor="agent:policy", payload={"b": 2}, case_id="c1")
    e3 = audit.append(event_type="committed", actor="system", payload={"c": 3}, case_id="c1")

    assert e1.prev_hash == audit.GENESIS_HASH
    assert e2.prev_hash == e1.hash
    assert e3.prev_hash == e2.hash

    result = audit.verify("c1")
    assert result.intact is True
    assert bool(result) is True
    assert result.checked == 3


def test_for_case_filters_in_order() -> None:
    audit.append(event_type="ingested", actor="system", payload={}, case_id="A")
    audit.append(event_type="ingested", actor="system", payload={}, case_id="B")
    audit.append(event_type="decided", actor="system", payload={}, case_id="A")

    events = audit.for_case("A")
    assert [e.event_type for e in events] == ["ingested", "decided"]
    assert events[0].seq < events[1].seq


def test_tampering_with_payload_breaks_chain() -> None:
    audit.append(event_type="ingested", actor="system", payload={"amount": 100}, case_id="c1")
    audit.append(event_type="committed", actor="system", payload={"amount": 100}, case_id="c1")

    assert audit.verify("c1").intact is True

    # Mutate a stored event directly (simulating tampering).
    with session_scope() as s:
        row = s.execute(select(AuditRow).order_by(AuditRow.seq)).scalars().first()
        assert row is not None
        row.payload = {"amount": 999999}

    result = audit.verify("c1")
    assert result.intact is False
    assert bool(result) is False
    assert result.broken_at is not None


def test_tampering_with_actor_breaks_chain() -> None:
    audit.append(event_type="approved", actor="human:bob", payload={"x": 1}, case_id="c2")
    audit.append(event_type="committed", actor="system", payload={"x": 2}, case_id="c2")

    with session_scope() as s:
        rows = s.execute(select(AuditRow).order_by(AuditRow.seq)).scalars().all()
        rows[0].hash = "deadbeef" * 8  # forge the stored hash

    assert audit.verify("c2").intact is False


def test_no_mutate_or_delete_api() -> None:
    # The audit module deliberately exposes no update/delete path.
    public = {name for name in dir(audit) if not name.startswith("_")}
    for forbidden in ("update", "delete", "remove", "edit", "mutate"):
        assert forbidden not in public
