"""High-level service functions shared by the CLI and the FastAPI app.

Keeps orchestration in one place so the two interfaces stay in sync.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from opsagent.config import PRIVILEGED_ROLES, get_settings
from opsagent.db import init_db
from opsagent.engine import approvals, audit, ingest, metrics, rag, workflow
from opsagent.engine.broker import ActionBroker
from opsagent.errors import BrokerError
from opsagent.models import Case
from opsagent.registry import get_domain
from opsagent.store import list_cases, load_case


class AuthError(Exception):
    """Caller is not permitted to perform the action."""


def setup() -> None:
    init_db()


def _resolve_source(domain: str, source: str) -> str:
    pack = get_domain(domain)
    if Path(source).exists():
        return source
    base = Path(pack.policy_corpus_path()).parent
    candidate = base / source
    if candidate.exists():
        return str(candidate)
    raise FileNotFoundError(f"Could not resolve source {source!r} for domain {domain!r}.")


def ingest_domain(domain: str, source: str) -> ingest.IngestResult:
    setup()
    pack = get_domain(domain)
    # (Re)build the RAG index so policy retrieval is ready for the run.
    rag.index_corpus(domain, pack.policy_corpus_path())
    src = _resolve_source(domain, source)
    return ingest.ingest_directory(pack, src)


def run_domain(domain: str, *, adapter: str = "mock") -> list[workflow.RunResult]:
    setup()
    return workflow.run_all(domain, adapter_name=adapter)


def get_case(case_id: str) -> Case | None:
    return load_case(case_id)


def all_cases(domain: str | None = None, status: str | None = None) -> list[Case]:
    return list_cases(domain=domain, status=status)


def approvals_queue() -> list[approvals.QueueEntry]:
    return approvals.list_queue()


def _role_for_user(user: str) -> str:
    role = get_settings().role_for_user(user)
    if role is None:
        raise AuthError(f"Unknown user {user!r}.")
    return role


def approve_action(action_id: str, *, user: str, note: str | None = None) -> dict[str, Any]:
    role = _role_for_user(user)
    if role not in PRIVILEGED_ROLES:
        raise AuthError(f"User {user!r} (role {role!r}) may not approve.")
    record = approvals.approve(action_id, approver=user, role=role, note=note)
    return record.model_dump(mode="json")


def reject_action(action_id: str, *, user: str, note: str | None = None) -> dict[str, Any]:
    role = _role_for_user(user)
    if role not in PRIVILEGED_ROLES:
        raise AuthError(f"User {user!r} (role {role!r}) may not reject.")
    record = approvals.reject(action_id, approver=user, role=role, note=note)
    return record.model_dump(mode="json")


def commit_action(action_id: str, *, user: str) -> dict[str, Any]:
    role = _role_for_user(user)
    if role not in PRIVILEGED_ROLES:
        raise AuthError(f"User {user!r} (role {role!r}) may not commit.")
    # Find the case + domain for the broker.
    from opsagent.db import session_scope
    from opsagent.models import ActionRow

    with session_scope() as s:
        row = s.get(ActionRow, action_id)
        if row is None:
            raise BrokerError(f"No such action {action_id!r}.")
        case_id = row.case_id
    case = load_case(case_id)
    assert case is not None
    pack = get_domain(case.domain)
    broker = ActionBroker(pack)
    result = broker.commit(action_id, actor=f"human:{user}")

    # Reflect the commit in the case status.
    if not result.idempotent_replay or case.status == "awaiting_approval":
        case.committed_action_id = action_id
        case.status = "committed"
        from opsagent.store import save_case

        save_case(case)
    return {
        "action_id": result.action_id,
        "committed": result.committed,
        "idempotent_replay": result.idempotent_replay,
        "result": result.result,
    }


def audit_for_case(case_id: str) -> list[dict[str, Any]]:
    return [e.model_dump(mode="json") for e in audit.for_case(case_id)]


def verify_case(case_id: str) -> dict[str, Any]:
    r = audit.verify(case_id)
    return {"intact": r.intact, "checked": r.checked, "broken_at": r.broken_at, "reason": r.reason}


def metrics_summary(domain: str | None = None) -> dict[str, Any]:
    return metrics.compute_metrics(domain=domain).to_dict()


def run_eval(domain: str) -> metrics.GoldenReport:
    setup()
    pack = get_domain(domain)
    golden_dir = str(Path(pack.policy_corpus_path()).parent / "golden")
    return metrics.run_golden_eval(domain, golden_dir)
