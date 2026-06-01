"""Workflow orchestrator: the small state machine (Section 5.2).

Routes each case validator -> policy -> decision -> router, then maps the disposition to a
ProposedAction via the broker. Actions inside the auto-approve envelope commit immediately
(dry-run -> commit); anything outside it enters the approval queue; escalations stop. Every
step records an AgentDecision and an audit event. Re-running a non-``ingested`` case is a
no-op, so ``run`` is safe to repeat.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from opsagent.adapters import get_llm_adapter
from opsagent.engine import audit, steps
from opsagent.engine.broker import ActionBroker, RetryPolicy
from opsagent.models import Case, DomainPack
from opsagent.registry import get_domain
from opsagent.store import list_cases, load_case, save_case

_TERMINAL_STATUS = {
    "approve": "committed",
    "reject": "rejected",
    "request_info": "committed",
}


@dataclass
class RunResult:
    case_id: str
    status: str
    disposition: str | None
    proposed_action_id: str | None
    requires_approval: bool
    latency_ms: float


def run_case(
    case_id: str,
    *,
    adapter_name: str = "mock",
    broker: ActionBroker | None = None,
) -> RunResult:
    start = time.perf_counter()
    case = load_case(case_id)
    if case is None:
        raise KeyError(f"No such case {case_id!r}.")
    if case.status != "ingested":
        # Idempotent: already processed.
        return RunResult(
            case_id=case_id,
            status=case.status,
            disposition=_last_disposition(case),
            proposed_action_id=case.committed_action_id
            or (case.proposed_action.id if case.proposed_action else None),
            requires_approval=case.status == "awaiting_approval",
            latency_ms=0.0,
        )

    pack = get_domain(case.domain)
    adapter = get_llm_adapter(adapter_name)
    broker = broker or ActionBroker(pack, retry_policy=RetryPolicy())

    # 1. Validator
    v = steps.run_validator(adapter, case)
    case.decisions.append(v)
    case.status = "validated"

    if v.output.get("route") == "request_info":
        decision_output = {
            "disposition": "request_info",
            "rationale": "; ".join(v.output.get("issues", [])) or "Missing or invalid fields.",
            "confidence": v.output.get("confidence", 0.99),
        }
    else:
        # 2. Policy (RAG-grounded)
        p, policy_output = steps.run_policy(adapter, case, pack)
        case.decisions.append(p)
        case.status = "policy_checked"

        # 3. Decision
        d = steps.run_decision(adapter, case, policy_output)
        case.decisions.append(d)
        case.status = "decision_proposed"
        decision_output = d.output

    # 4. Router
    r = steps.run_router(adapter, case, decision_output)
    case.decisions.append(r)
    disposition = decision_output["disposition"]
    action_type = r.output.get("action_type")

    requires_approval = False
    proposed_action_id: str | None = None

    if action_type is None or disposition == "escalate":
        case.status = "escalated"
        audit.append(
            event_type="escalated",
            actor="agent:router",
            case_id=case.id,
            payload={"reason": decision_output.get("rationale", "escalated")},
        )
    else:
        spec = next(t for t in pack.tools() if t.name == action_type)
        if spec.state_changing:
            ok, reason = pack.auto_approve(case, decision_output)
        else:
            ok, reason = True, "non-state-changing action"
        requires_approval = spec.state_changing and not ok
        params = pack.action_params(case, action_type)  # type: ignore[attr-defined]

        action = broker.propose(
            case=case,
            action_type=action_type,
            params=params,
            rationale=decision_output.get("rationale", ""),
            within_auto_limit=ok,
            requires_approval=requires_approval,
        )
        case.proposed_action = action
        proposed_action_id = action.id

        if requires_approval:
            case.status = "awaiting_approval"
            audit.append(
                event_type="approval_requested",
                actor="system",
                case_id=case.id,
                payload={"action_id": action.id, "reason": reason},
            )
        else:
            result = broker.commit(action.id, actor="system")
            case.committed_action_id = action.id
            case.status = _TERMINAL_STATUS.get(disposition, "committed")
            _ = result

    save_case(case)
    latency_ms = (time.perf_counter() - start) * 1000.0
    return RunResult(
        case_id=case_id,
        status=case.status,
        disposition=disposition,
        proposed_action_id=proposed_action_id or case.committed_action_id,
        requires_approval=requires_approval,
        latency_ms=latency_ms,
    )


def run_all(domain: str, *, adapter_name: str = "mock") -> list[RunResult]:
    pack: DomainPack = get_domain(domain)
    broker = ActionBroker(pack)
    results: list[RunResult] = []
    for case in list_cases(domain=domain, status="ingested"):
        results.append(run_case(case.id, adapter_name=adapter_name, broker=broker))
    return results


def _last_disposition(case: Case) -> str | None:
    for d in reversed(case.decisions):
        if d.step == "decision":
            return d.output.get("disposition")
        if d.step == "validator" and d.output.get("route") == "request_info":
            return "request_info"
    return None
