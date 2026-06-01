"""Regenerate DEMO.md from a fresh deterministic ``mock`` run.

Walks one auto-approved case, one that needed approval (queue -> approval -> commit ->
audit), and one escalation. Everything is labelled ``mock`` and the file is marked
``DRAFT — owner review``. No real-model output is fabricated.

Run: ``python scripts/generate_demo.py``
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _fmt_citations(case) -> str:  # type: ignore[no-untyped-def]
    policy = next((d for d in case.decisions if d.step == "policy"), None)
    if not policy or not policy.citations:
        return "_(none)_"
    return "\n".join(
        f"  - `{c.chunk_id}` (score {c.score:.3f}) — {c.text.splitlines()[0][:90]}"
        for c in policy.citations
    )


def _disposition(case) -> str:  # type: ignore[no-untyped-def]
    d = next((x for x in case.decisions if x.step == "decision"), None)
    if d:
        return str(d.output.get("disposition"))
    v = next((x for x in case.decisions if x.step == "validator"), None)
    if v and v.output.get("route") == "request_info":
        return "request_info"
    return "?"


def _audit_block(case_id: str) -> str:
    from opsagent import service

    lines = [
        f"  #{e['seq']:>3} {e['event_type']:<20} {e['actor']:<18} {e['hash'][:12]}…"
        for e in service.audit_for_case(case_id)
    ]
    v = service.verify_case(case_id)
    lines.append(f"  verify(): {'INTACT ✓' if v['intact'] else 'BROKEN ✗'}")
    return "\n".join(lines)


def main() -> None:
    fd, path = tempfile.mkstemp(suffix=".db", prefix="opsagent-demo-")
    os.close(fd)
    os.environ["OPSAGENT_DATABASE_URL"] = f"sqlite:///{path}"
    os.environ["OPSAGENT_LLM_ADAPTER"] = "mock"
    os.environ["OPSAGENT_EMBED_ADAPTER"] = "mock"

    from opsagent import config, db, service
    from opsagent.store import list_cases, load_case

    config.reset_settings()
    db.reset_engine()
    service.setup()

    service.ingest_domain("finance_invoices", "sample_items")
    service.run_domain("finance_invoices", adapter="mock")

    cases = list_cases(domain="finance_invoices")
    auto = next(
        c
        for c in cases
        if c.status == "committed" and c.proposed_action and c.proposed_action.within_auto_limit
    )
    needs = next(c for c in cases if c.status == "awaiting_approval")
    esc = next(c for c in cases if c.status == "escalated")

    # Drive the needs-approval case through approval + commit for the walkthrough.
    action_id = needs.proposed_action.id  # type: ignore[union-attr]
    service.approve_action(action_id, user="bob", note="approved for demo")
    service.commit_action(action_id, user="bob")
    needs = load_case(needs.id) or needs

    out: list[str] = []
    out.append("DRAFT — owner review")
    out.append("")
    out.append("# OpsAgent Demo Walkthrough")
    out.append("")
    out.append(
        "> All rows below were produced by the deterministic **`mock`** adapter with **no "
        "API key**. Replace them with a real `--adapter openai` run before publishing "
        "(see Section 10 of the spec). Do not treat mock rows as real-model output."
    )
    out.append("")
    out.append(
        "The pipeline is: **ingest → run (validate → policy(RAG) → decide → route) → "
        "propose (dry-run) → approve → commit → audit**. Every state-changing commit lands "
        "only in the mock ledger.")
    out.append("")

    # 1. Auto-approved
    out.append("## 1. Auto-approved case (inside the auto-approve envelope) — `mock`")
    out.append("")
    out.append(
        f"- **Case:** `{auto.id}` — {auto.payload['vendor']} / {auto.payload['invoice_id']} — "
        f"${auto.payload['amount']:,.2f} {auto.payload['currency']} ({auto.payload['category']})"
    )
    out.append(f"- **Disposition:** `{_disposition(auto)}`  ·  **Final status:** `{auto.status}`")
    out.append(f"- **Proposed action:** `{auto.proposed_action.type}` "  # type: ignore[union-attr]
               f"(state-changing, committed via auto envelope)")
    out.append("- **Policy citations:**")
    out.append(_fmt_citations(auto))
    out.append("- **Audit chain:**")
    out.append("```")
    out.append(_audit_block(auto.id))
    out.append("```")
    out.append("")

    # 2. Needs approval
    out.append("## 2. Case that needed human approval — `mock`")
    out.append("")
    out.append(
        f"- **Case:** `{needs.id}` — {needs.payload['vendor']} / {needs.payload['invoice_id']} — "
        f"${needs.payload['amount']:,.2f} {needs.payload['currency']} ({needs.payload['category']})"
    )
    out.append(
        f"- **Disposition:** `{_disposition(needs)}` — amount exceeds the auto-approve limit, "
        "so it entered the approval queue."
    )
    out.append(
        "- **Flow:** proposed (dry-run) → `approvals approve` by **bob (approver)** → "
        "`commit` (broker) → committed."
    )
    out.append("- **Policy citations:**")
    out.append(_fmt_citations(needs))
    out.append("- **Audit chain (note `approval_requested` → `approved` → `committed`):**")
    out.append("```")
    out.append(_audit_block(needs.id))
    out.append("```")
    out.append("")

    # 3. Escalation
    out.append("## 3. Escalation — `mock`")
    out.append("")
    out.append(
        f"- **Case:** `{esc.id}` — {esc.payload['vendor']} / {esc.payload['invoice_id']} — "
        f"${esc.payload['amount']:,.2f} {esc.payload['currency']} ({esc.payload['category']})"
    )
    reason = "prohibited category" if esc.payload["category"] == "alcohol" else "no matching policy"
    out.append(
        f"- **Disposition:** `escalate` — {reason}. No action is auto-proposed; a human must "
        "handle it. RAG grounding means the system never invents policy."
    )
    out.append("- **Audit chain (note `policy_not_found`/`escalated`):**")
    out.append("```")
    out.append(_audit_block(esc.id))
    out.append("```")
    out.append("")
    out.append("---")
    out.append("")
    out.append("## Metrics for this run — `mock`")
    out.append("```json")
    import json

    out.append(json.dumps(service.metrics_summary("finance_invoices"), indent=2))
    out.append("```")
    out.append("")

    (ROOT / "DEMO.md").write_text("\n".join(out) + "\n", encoding="utf-8")
    print(f"Wrote {ROOT / 'DEMO.md'}")

    db.reset_engine()
    try:
        os.remove(path)
    except OSError:
        pass


if __name__ == "__main__":
    main()
