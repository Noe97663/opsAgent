"""Approval queue + RBAC (Section 5.5).

Actions outside the auto-approve envelope wait here. Only ``approver``/``admin`` may
approve or reject; amounts at/above the admin threshold require an ``admin``. Approving an
action writes an ApprovalRecord + audit event and unblocks ``broker.commit()``.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select

from opsagent.config import ADMIN_APPROVAL_LIMIT_USD, PRIVILEGED_ROLES
from opsagent.db import session_scope
from opsagent.engine import audit
from opsagent.models import ActionRow, ApprovalRecord, ApprovalRow, utcnow


class PermissionDenied(Exception):
    """Caller lacks the role required to approve/reject."""


@dataclass
class QueueEntry:
    action_id: str
    case_id: str
    type: str
    params: dict
    rationale: str
    requires_approval: bool
    committed: bool


def required_role_for(action_row: ActionRow) -> str:
    amount = float(action_row.params.get("amount", 0.0))
    if amount >= ADMIN_APPROVAL_LIMIT_USD:
        return "admin"
    return "approver"


def _role_satisfies(role: str, required: str) -> bool:
    if role not in PRIVILEGED_ROLES:
        return False
    if required == "admin":
        return role == "admin"
    return True  # approver or admin satisfies an "approver" requirement


def list_queue() -> list[QueueEntry]:
    with session_scope() as s:
        rows = (
            s.execute(
                select(ActionRow)
                .where(ActionRow.requires_approval.is_(True))
                .where(ActionRow.committed.is_(False))
            )
            .scalars()
            .all()
        )
        return [
            QueueEntry(
                action_id=r.id,
                case_id=r.case_id,
                type=r.type,
                params=r.params,
                rationale=r.rationale,
                requires_approval=r.requires_approval,
                committed=r.committed,
            )
            for r in rows
        ]


def _decide(
    action_id: str, *, approver: str, role: str, decision: str, note: str | None
) -> ApprovalRecord:
    with session_scope() as s:
        action = s.get(ActionRow, action_id)
        if action is None:
            raise KeyError(f"No such action {action_id!r}.")
        required = required_role_for(action)

    if not _role_satisfies(role, required):
        raise PermissionDenied(
            f"Role {role!r} cannot {decision} action {action_id!r} (requires {required!r})."
        )

    record = ApprovalRecord(
        action_id=action_id,
        approver=approver,
        role=role,
        decision=decision,  # type: ignore[arg-type]
        note=note,
        timestamp=utcnow(),
    )
    with session_scope() as s:
        s.add(
            ApprovalRow(
                action_id=action_id,
                approver=approver,
                role=role,
                decision=decision,
                note=note,
                timestamp=record.timestamp,
            )
        )
    audit.append(
        event_type="approved" if decision == "approve" else "rejected",
        actor=f"human:{approver}",
        case_id=_case_for_action(action_id),
        payload={"action_id": action_id, "approver": approver, "role": role, "note": note},
    )
    return record


def approve(action_id: str, *, approver: str, role: str, note: str | None = None) -> ApprovalRecord:
    return _decide(action_id, approver=approver, role=role, decision="approve", note=note)


def reject(action_id: str, *, approver: str, role: str, note: str | None = None) -> ApprovalRecord:
    return _decide(action_id, approver=approver, role=role, decision="reject", note=note)


def has_valid_approval(action_id: str) -> bool:
    """True iff a privileged user has recorded an ``approve`` for this action."""
    with session_scope() as s:
        rows = (
            s.execute(select(ApprovalRow).where(ApprovalRow.action_id == action_id))
            .scalars()
            .all()
        )
    return any(r.decision == "approve" and r.role in PRIVILEGED_ROLES for r in rows)


def has_rejection(action_id: str) -> bool:
    with session_scope() as s:
        rows = (
            s.execute(select(ApprovalRow).where(ApprovalRow.action_id == action_id))
            .scalars()
            .all()
        )
    return any(r.decision == "reject" for r in rows)


def _case_for_action(action_id: str) -> str | None:
    with session_scope() as s:
        row = s.get(ActionRow, action_id)
        return row.case_id if row else None
