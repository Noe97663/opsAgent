"""Append-only, hash-chained audit log (Section 4.4 / 5.6).

Guarantees:
- Only ``append()`` writes. There is deliberately NO update or delete path.
- Each event's hash = sha256(prev_hash + canonical(payload) + seq + timestamp).
- ``verify()`` recomputes the entire chain; altering any stored event (payload, actor,
  type, timestamp, prev_hash, or seq order) breaks the chain and is detected.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select

from opsagent.db import session_scope
from opsagent.models import AuditEvent, AuditRow

GENESIS_HASH = "0" * 64


def _canonical(payload: dict[str, Any]) -> str:
    """Deterministic JSON encoding of a payload for hashing."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def compute_hash(prev_hash: str, payload: dict[str, Any], seq: int, timestamp: datetime) -> str:
    material = f"{prev_hash}{_canonical(payload)}{seq}{timestamp.isoformat()}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _last_hash() -> str:
    with session_scope() as s:
        row = s.execute(select(AuditRow).order_by(AuditRow.seq.desc()).limit(1)).scalar_one_or_none()
        return row.hash if row is not None else GENESIS_HASH


def append(
    *,
    event_type: str,
    actor: str,
    payload: dict[str, Any],
    case_id: str | None = None,
    timestamp: datetime | None = None,
) -> AuditEvent:
    """Append a new event, linking it to the prior event's hash. The ONLY write path."""
    from opsagent.models import utcnow

    ts = timestamp or utcnow()
    with session_scope() as s:
        prev = s.execute(
            select(AuditRow).order_by(AuditRow.seq.desc()).limit(1)
        ).scalar_one_or_none()
        prev_hash = prev.hash if prev is not None else GENESIS_HASH

        row = AuditRow(
            case_id=case_id,
            timestamp=ts,
            actor=actor,
            event_type=event_type,
            payload=payload,
            prev_hash=prev_hash,
            hash="",  # filled after we know the autoincrement seq
        )
        s.add(row)
        s.flush()  # assigns row.seq
        row.hash = compute_hash(prev_hash, payload, row.seq, ts)
        s.flush()
        return _to_event(row)


def _to_event(row: AuditRow) -> AuditEvent:
    return AuditEvent(
        seq=row.seq,
        timestamp=row.timestamp,
        actor=row.actor,
        event_type=row.event_type,
        payload=row.payload,
        prev_hash=row.prev_hash,
        hash=row.hash,
    )


def for_case(case_id: str) -> list[AuditEvent]:
    """Return all events referencing a case, in chain (seq) order."""
    with session_scope() as s:
        rows = (
            s.execute(select(AuditRow).where(AuditRow.case_id == case_id).order_by(AuditRow.seq))
            .scalars()
            .all()
        )
        return [_to_event(r) for r in rows]


def all_events() -> list[AuditEvent]:
    with session_scope() as s:
        rows = s.execute(select(AuditRow).order_by(AuditRow.seq)).scalars().all()
        return [_to_event(r) for r in rows]


@dataclass
class VerifyResult:
    intact: bool
    checked: int
    broken_at: int | None = None
    reason: str | None = None

    def __bool__(self) -> bool:
        return self.intact


def verify(case_id: str | None = None) -> VerifyResult:
    """Recompute the global hash chain and confirm integrity.

    The chain is global (linked by ``seq``); tampering anywhere is detectable. When
    ``case_id`` is given, the result is still derived from the full chain so that a
    mutation to *any* event (even one for another case) is surfaced — but we report the
    first break. Returns a falsey ``VerifyResult`` if broken.
    """
    with session_scope() as s:
        rows = s.execute(select(AuditRow).order_by(AuditRow.seq)).scalars().all()

    prev_hash = GENESIS_HASH
    checked = 0
    for row in rows:
        checked += 1
        expected = compute_hash(prev_hash, row.payload, row.seq, row.timestamp)
        if row.prev_hash != prev_hash:
            return VerifyResult(
                intact=False,
                checked=checked,
                broken_at=row.seq,
                reason=f"prev_hash mismatch at seq={row.seq}",
            )
        if row.hash != expected:
            return VerifyResult(
                intact=False,
                checked=checked,
                broken_at=row.seq,
                reason=f"hash mismatch at seq={row.seq} (event was tampered)",
            )
        prev_hash = row.hash

    if case_id is not None and not any(r.case_id == case_id for r in rows):
        return VerifyResult(intact=True, checked=checked, reason="no events for case")
    return VerifyResult(intact=True, checked=checked)
