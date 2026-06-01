"""Metrics + golden regression eval (Section 5.7).

Metrics are derived from persisted cases + the audit log (no separate counters to drift).
The golden eval runs the domain's golden cases through the workflow on the deterministic
mock adapter and diffs disposition + requires_approval against expectations.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from opsagent.db import session_scope
from opsagent.models import AuditRow
from opsagent.store import list_cases


@dataclass
class Metrics:
    cases_processed: int
    auto_approve_rate: float
    escalation_rate: float
    policy_citation_rate: float
    error_rate: float
    mean_decision_latency_ms: float
    by_status: dict[str, int]

    def to_dict(self) -> dict[str, Any]:
        return {
            "cases_processed": self.cases_processed,
            "auto_approve_rate": round(self.auto_approve_rate, 4),
            "escalation_rate": round(self.escalation_rate, 4),
            "policy_citation_rate": round(self.policy_citation_rate, 4),
            "error_rate": round(self.error_rate, 4),
            "mean_decision_latency_ms": round(self.mean_decision_latency_ms, 2),
            "by_status": self.by_status,
        }


def compute_metrics(domain: str | None = None) -> Metrics:
    cases = list_cases(domain=domain)
    total = len(cases)
    processed = [c for c in cases if c.status != "ingested"]
    n_proc = len(processed) or 0

    by_status: dict[str, int] = {}
    for c in cases:
        by_status[c.status] = by_status.get(c.status, 0) + 1

    auto = sum(
        1
        for c in processed
        if c.status == "committed"
        and c.proposed_action is not None
        and c.proposed_action.within_auto_limit
        and c.proposed_action.state_changing
    )
    escalated = sum(1 for c in cases if c.status == "escalated")
    errored = sum(1 for c in cases if c.status == "error")

    # Cases that reached a policy decision and carry at least one citation.
    policy_cases = [c for c in cases if any(d.step == "policy" for d in c.decisions)]
    cited = sum(
        1
        for c in policy_cases
        if any(d.step == "policy" and d.citations for d in c.decisions)
    )

    denom = n_proc or 1
    return Metrics(
        cases_processed=n_proc,
        auto_approve_rate=auto / denom,
        escalation_rate=escalated / (total or 1),
        policy_citation_rate=(cited / len(policy_cases)) if policy_cases else 0.0,
        error_rate=errored / (total or 1),
        mean_decision_latency_ms=_mean_latency(),
        by_status=by_status,
    )


def _mean_latency() -> float:
    # Approximate decision latency from the audit-log timestamps between ingest and the
    # final event per case (best-effort, mock runs are sub-millisecond).
    with session_scope() as s:
        rows = s.query(AuditRow).all()
    by_case: dict[str, list[AuditRow]] = {}
    for r in rows:
        if r.case_id:
            by_case.setdefault(r.case_id, []).append(r)
    spans = []
    for evs in by_case.values():
        evs.sort(key=lambda e: e.seq)
        if len(evs) >= 2:
            spans.append((evs[-1].timestamp - evs[0].timestamp).total_seconds() * 1000.0)
    return sum(spans) / len(spans) if spans else 0.0


# ---------------------------------------------------------------------------------------
# Golden regression eval
# ---------------------------------------------------------------------------------------


@dataclass
class GoldenCaseResult:
    name: str
    expected_disposition: str
    actual_disposition: str | None
    expected_requires_approval: bool
    actual_requires_approval: bool
    passed: bool
    note: str = ""


@dataclass
class GoldenReport:
    results: list[GoldenCaseResult] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return all(r.passed for r in self.results)

    @property
    def n_passed(self) -> int:
        return sum(1 for r in self.results if r.passed)

    def summary(self) -> str:
        lines = [f"Golden eval: {self.n_passed}/{len(self.results)} passed"]
        for r in self.results:
            mark = "PASS" if r.passed else "FAIL"
            lines.append(
                f"  [{mark}] {r.name}: disposition={r.actual_disposition} "
                f"(expected {r.expected_disposition}), "
                f"requires_approval={r.actual_requires_approval} "
                f"(expected {r.expected_requires_approval})"
                + (f" — {r.note}" if r.note else "")
            )
        return "\n".join(lines)


def load_golden(golden_dir: str) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    for f in sorted(Path(golden_dir).glob("*.json")):
        cases.append(json.loads(f.read_text(encoding="utf-8")))
    return cases


def run_golden_eval(domain: str, golden_dir: str) -> GoldenReport:
    """Run each golden case through the workflow in an isolated in-memory database."""
    from opsagent.adapters.source_dir import RawItem
    from opsagent.engine import ingest, rag, workflow
    from opsagent.registry import get_domain

    pack = get_domain(domain)
    report = GoldenReport()

    golden = load_golden(golden_dir)
    rag.index_corpus(domain, pack.policy_corpus_path())

    for spec in golden:
        name = spec["name"]
        item = RawItem(raw_ref=name, data=spec["item"])
        case = ingest.ingest_item(pack, item, existing_keys=set())
        result = workflow.run_case(case.id, adapter_name="mock")

        exp_disp = spec["expected_disposition"]
        exp_req = bool(spec["expected_requires_approval"])
        actual_disp = result.disposition
        actual_req = result.requires_approval
        passed = actual_disp == exp_disp and actual_req == exp_req
        report.results.append(
            GoldenCaseResult(
                name=name,
                expected_disposition=exp_disp,
                actual_disposition=actual_disp,
                expected_requires_approval=exp_req,
                actual_requires_approval=actual_req,
                passed=passed,
            )
        )
    return report
