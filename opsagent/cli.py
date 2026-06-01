"""OpsAgent CLI (Typer). Mirrors the API surface (Section 7)."""

from __future__ import annotations

import json
import os
import tempfile
from typing import Optional

import typer

from opsagent import service

app = typer.Typer(help="OpsAgent — safe, auditable back-office automation.", no_args_is_help=True)
cases_app = typer.Typer(help="Inspect cases.")
approvals_app = typer.Typer(help="Approval queue.")
app.add_typer(cases_app, name="cases")
app.add_typer(approvals_app, name="approvals")


def _echo_json(obj: object) -> None:
    typer.echo(json.dumps(obj, indent=2, default=str))


@app.command()
def ingest(
    domain: str = typer.Option("finance_invoices", "--domain"),
    source: str = typer.Option("sample_items", "--source"),
) -> None:
    """Ingest items from a source into validated cases."""
    result = service.ingest_domain(domain, source)
    typer.echo(
        f"Ingested {len(result.ingested)} case(s), {len(result.errored)} errored "
        f"(of {result.total})."
    )
    for cid in result.ingested:
        typer.echo(f"  ok    {cid}")
    for cid in result.errored:
        typer.echo(f"  error {cid}")


@app.command()
def run(
    all_: bool = typer.Option(False, "--all", help="Process all queued cases."),
    case: Optional[str] = typer.Option(None, "--case", help="Process a single case id."),
    domain: str = typer.Option("finance_invoices", "--domain"),
    adapter: str = typer.Option("mock", "--adapter", help="LLM adapter: mock | openai | anthropic"),
) -> None:
    """Run the multi-agent workflow over queued cases (dry-run + auto-commit envelope)."""
    service.setup()
    if case:
        from opsagent.engine import workflow

        r = workflow.run_case(case, adapter_name=adapter)
        results = [r]
    elif all_:
        results = service.run_domain(domain, adapter=adapter)
    else:
        raise typer.BadParameter("Pass --all or --case <id>.")
    for r in results:
        flag = "APPROVAL" if r.requires_approval else ""
        typer.echo(
            f"{r.case_id}: {r.status:<16} disposition={r.disposition} "
            f"action={r.proposed_action_id} {flag}"
        )


@cases_app.command("list")
def cases_list(
    domain: str = typer.Option("finance_invoices", "--domain"),
    status: Optional[str] = typer.Option(None, "--status"),
) -> None:
    """List cases."""
    for c in service.all_cases(domain=domain, status=status):
        typer.echo(
            f"{c.id}  {c.status:<16} {c.payload.get('category', '?'):<16} "
            f"{c.payload.get('amount', '?')} {c.payload.get('currency', '')}"
        )


@cases_app.command("show")
def cases_show(case_id: str) -> None:
    """Show a case's full reasoning, citations, lineage and status."""
    c = service.get_case(case_id)
    if c is None:
        typer.echo(f"No such case {case_id!r}.")
        raise typer.Exit(1)
    _echo_json(c.model_dump(mode="json"))


@approvals_app.command("list")
def approvals_list() -> None:
    """List actions awaiting approval."""
    queue = service.approvals_queue()
    if not queue:
        typer.echo("(approval queue is empty)")
    for e in queue:
        typer.echo(
            f"{e.action_id}  case={e.case_id}  type={e.type}  "
            f"amount={e.params.get('amount')}  — {e.rationale}"
        )


@approvals_app.command("approve")
def approvals_approve(
    action_id: str,
    as_user: str = typer.Option(..., "--as", help="User performing the approval."),
    note: Optional[str] = typer.Option(None, "--note"),
) -> None:
    """Approve a queued action (requires approver/admin)."""
    try:
        rec = service.approve_action(action_id, user=as_user, note=note)
    except Exception as exc:  # noqa: BLE001 - surface as CLI error
        typer.echo(f"Denied: {exc}")
        raise typer.Exit(1) from exc
    typer.echo(f"Approved {action_id} by {rec['approver']} ({rec['role']}).")


@approvals_app.command("reject")
def approvals_reject(
    action_id: str,
    as_user: str = typer.Option(..., "--as"),
    note: Optional[str] = typer.Option(None, "--note"),
) -> None:
    """Reject a queued action (requires approver/admin)."""
    try:
        rec = service.reject_action(action_id, user=as_user, note=note)
    except Exception as exc:  # noqa: BLE001
        typer.echo(f"Denied: {exc}")
        raise typer.Exit(1) from exc
    typer.echo(f"Rejected {action_id} by {rec['approver']} ({rec['role']}).")


@app.command()
def commit(
    action_id: str,
    as_user: str = typer.Option("carol", "--as", help="User performing the commit."),
) -> None:
    """Commit an authorised action through the broker (idempotent)."""
    try:
        result = service.commit_action(action_id, user=as_user)
    except Exception as exc:  # noqa: BLE001
        typer.echo(f"Refused: {exc}")
        raise typer.Exit(1) from exc
    replay = " (idempotent replay — no new side effect)" if result["idempotent_replay"] else ""
    typer.echo(f"Committed {action_id}{replay}: {json.dumps(result['result'])}")


@app.command()
def audit(
    case_id: str,
    verify: bool = typer.Option(False, "--verify", help="Verify chain integrity."),
) -> None:
    """Print a case's audit chain; --verify checks integrity."""
    service.setup()
    for e in service.audit_for_case(case_id):
        typer.echo(
            f"#{e['seq']:>4} {e['event_type']:<20} {e['actor']:<18} hash={e['hash'][:12]}…"
        )
    if verify:
        v = service.verify_case(case_id)
        if v["intact"]:
            typer.echo(f"\nAUDIT INTACT ✓  (checked {v['checked']} events)")
        else:
            typer.echo(f"\nAUDIT BROKEN ✗  at seq={v['broken_at']}: {v['reason']}")
            raise typer.Exit(1)


@app.command()
def metrics(domain: str = typer.Option("finance_invoices", "--domain")) -> None:
    """Print the metrics summary."""
    service.setup()
    _echo_json(service.metrics_summary(domain=domain))


@app.command()
def eval(  # noqa: A001 - command name per spec
    domain: str = typer.Option("finance_invoices", "--domain"),
) -> None:
    """Run the golden regression eval (deterministic, mock adapter)."""
    # Isolate eval in a throwaway database so it never pollutes the working set.
    from opsagent import config, db

    fd, path = tempfile.mkstemp(suffix=".db", prefix="opsagent-eval-")
    os.close(fd)
    prev = os.environ.get("OPSAGENT_DATABASE_URL")
    os.environ["OPSAGENT_DATABASE_URL"] = f"sqlite:///{path}"
    try:
        config.reset_settings()
        db.reset_engine()
        service.setup()
        report = service.run_eval(domain)
        typer.echo(report.summary())
        if not report.passed:
            raise typer.Exit(1)
    finally:
        if prev is None:
            os.environ.pop("OPSAGENT_DATABASE_URL", None)
        else:
            os.environ["OPSAGENT_DATABASE_URL"] = prev
        config.reset_settings()
        db.reset_engine()
        try:
            os.remove(path)
        except OSError:
            pass


if __name__ == "__main__":
    app()
