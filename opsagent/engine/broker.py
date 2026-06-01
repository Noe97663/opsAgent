"""ActionBroker — the safety core (Section 5.4).

Enforces, in order, for every state-changing action:
  1. Allowlist        — reject any type not in ``DomainPack.allowlist()``.
  2. Dry-run default  — ``propose()`` has NO side effects (dry_run=True).
  3. Authorization    — ``commit()`` refuses unless ``within_auto_limit`` OR a valid
                        ApprovalRecord (by an approver/admin) exists.
  4. Idempotency      — ``commit()`` is keyed on ``idempotency_key``; a repeat is a true
                        no-op that returns the prior result.
  5. Retries/limits   — outbound tool calls use exponential backoff + jitter, honour
                        ``Retry-After``, and remain idempotent under simulated 429s.

Side effects land only in the mock ledger, via ``DomainPack.execute_tool``.
"""

from __future__ import annotations

import hashlib
import json
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select

from opsagent.db import session_scope
from opsagent.engine import approvals, audit
from opsagent.errors import NotAllowlisted, NotAuthorized, RateLimitError
from opsagent.models import (
    ActionRow,
    Case,
    DomainPack,
    ProposedAction,
)


def make_idempotency_key(case_id: str, action_type: str, params: dict[str, Any]) -> str:
    material = json.dumps(
        {"case": case_id, "type": action_type, "params": params},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:32]


@dataclass
class RetryPolicy:
    max_attempts: int = 5
    base_delay: float = 0.05
    max_delay: float = 2.0
    jitter: float = 0.05


@dataclass
class CommitResult:
    action_id: str
    committed: bool
    idempotent_replay: bool
    result: dict[str, Any]


class ActionBroker:
    def __init__(
        self,
        pack: DomainPack,
        *,
        retry_policy: RetryPolicy | None = None,
        sleeper: Callable[[float], None] | None = None,
    ) -> None:
        self.pack = pack
        self.allowlist = set(pack.allowlist())
        self.tools = {t.name: t for t in pack.tools()}
        self.retry_policy = retry_policy or RetryPolicy()
        # Injectable sleeper so tests can run retries without real delays.
        self._sleep = sleeper if sleeper is not None else time.sleep

    # -- 1+2: propose (dry-run, no side effects) ------------------------------------
    def propose(
        self,
        *,
        case: Case,
        action_type: str,
        params: dict[str, Any],
        rationale: str,
        within_auto_limit: bool,
        requires_approval: bool,
    ) -> ProposedAction:
        if action_type not in self.allowlist:
            raise NotAllowlisted(
                f"Action type {action_type!r} is not on the allowlist {sorted(self.allowlist)}."
            )
        spec = self.tools[action_type]
        idem = make_idempotency_key(case.id, action_type, params)
        action_id = f"act-{idem[:12]}"
        action = ProposedAction(
            id=action_id,
            type=action_type,
            params=params,
            dry_run=True,  # NO side effects from propose()
            idempotency_key=idem,
            within_auto_limit=within_auto_limit,
            requires_approval=requires_approval,
            rationale=rationale,
            state_changing=spec.state_changing,
        )
        self._persist_action(case.id, action)
        audit.append(
            event_type="proposed_action",
            actor="agent:router",
            case_id=case.id,
            payload={
                "action_id": action_id,
                "type": action_type,
                "params": params,
                "dry_run": True,
                "within_auto_limit": within_auto_limit,
                "requires_approval": requires_approval,
            },
        )
        return action

    # -- 3+4+5: commit (authorize, idempotent, retried) -----------------------------
    def commit(self, action_id: str, *, actor: str = "system") -> CommitResult:
        action_row = self._get_action(action_id)
        if action_row is None:
            raise NotAllowlisted(f"No such action {action_id!r}.")

        # 1. Allowlist (re-checked at commit; defence in depth).
        if action_row.type not in self.allowlist:
            raise NotAllowlisted(f"Action type {action_row.type!r} is not on the allowlist.")

        # 4. Idempotency — if already committed, replay the stored result, no side effect.
        if action_row.committed:
            audit.append(
                event_type="committed",
                actor=actor,
                case_id=action_row.case_id,
                payload={
                    "action_id": action_id,
                    "idempotent_replay": True,
                    "idempotency_key": action_row.idempotency_key,
                },
            )
            return CommitResult(
                action_id=action_id,
                committed=True,
                idempotent_replay=True,
                result=action_row.result or {},
            )

        # 3. Authorization — only state-changing actions need an envelope/approval.
        if action_row.state_changing and not action_row.within_auto_limit:
            if not approvals.has_valid_approval(action_id):
                raise NotAuthorized(
                    f"Action {action_id!r} requires approval and none was granted."
                )

        # 5. Execute with idempotent retries/backoff.
        result = self._execute_with_retries(
            action_type=action_row.type,
            params=dict(action_row.params),
            idempotency_key=action_row.idempotency_key,
        )

        self._mark_committed(action_id, result)
        audit.append(
            event_type="committed",
            actor=actor,
            case_id=action_row.case_id,
            payload={
                "action_id": action_id,
                "idempotent_replay": False,
                "idempotency_key": action_row.idempotency_key,
                "result": result,
            },
        )
        return CommitResult(
            action_id=action_id, committed=True, idempotent_replay=False, result=result
        )

    def _execute_with_retries(
        self, *, action_type: str, params: dict[str, Any], idempotency_key: str
    ) -> dict[str, Any]:
        # The idempotency key is threaded into the tool so the ledger write is a no-op on
        # replay — meaning retries after a partial/late 429 cannot double-act.
        params = {**params, "idempotency_key": idempotency_key}
        rp = self.retry_policy
        last_exc: Exception | None = None
        for attempt in range(rp.max_attempts):
            try:
                return self.pack.execute_tool(action_type, params)
            except RateLimitError as exc:
                last_exc = exc
                if attempt == rp.max_attempts - 1:
                    break
                delay = min(rp.base_delay * (2**attempt), rp.max_delay)
                delay += random.uniform(0, rp.jitter)
                if exc.retry_after is not None:
                    delay = max(delay, exc.retry_after)
                self._sleep(delay)
        assert last_exc is not None
        raise last_exc

    # -- persistence helpers --------------------------------------------------------
    def _persist_action(self, case_id: str, action: ProposedAction) -> None:
        with session_scope() as s:
            row = s.execute(
                select(ActionRow).where(ActionRow.idempotency_key == action.idempotency_key)
            ).scalar_one_or_none()
            if row is None:
                row = ActionRow(id=action.id, idempotency_key=action.idempotency_key)
                s.add(row)
            row.case_id = case_id
            row.type = action.type
            row.params = action.params
            row.dry_run = True
            row.within_auto_limit = action.within_auto_limit
            row.requires_approval = action.requires_approval
            row.state_changing = action.state_changing
            row.rationale = action.rationale

    def _get_action(self, action_id: str) -> ActionRow | None:
        with session_scope() as s:
            return s.get(ActionRow, action_id)

    def _mark_committed(self, action_id: str, result: dict[str, Any]) -> None:
        with session_scope() as s:
            row = s.get(ActionRow, action_id)
            assert row is not None
            row.committed = True
            row.dry_run = False
            row.result = result
