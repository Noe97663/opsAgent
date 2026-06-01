"""FastAPI service (Section 7). Mirrors the CLI; auth required on approval/commit."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel

from opsagent import service
from opsagent.config import PRIVILEGED_ROLES, UserToken, get_settings
from opsagent.errors import BrokerError, NotAllowlisted, NotAuthorized

app = FastAPI(title="OpsAgent", version="0.1.0")


@app.on_event("startup")
def _startup() -> None:
    service.setup()


# --- auth ---------------------------------------------------------------------------


def current_user(authorization: Annotated[str | None, Header()] = None) -> UserToken:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token.")
    token = authorization.split(" ", 1)[1].strip()
    user = get_settings().user_for_token(token)
    if user is None:
        raise HTTPException(status_code=401, detail="Invalid token.")
    return user


def require_privileged(user: Annotated[UserToken, Depends(current_user)]) -> UserToken:
    if user.role not in PRIVILEGED_ROLES:
        raise HTTPException(
            status_code=403, detail=f"Role {user.role!r} may not perform this action."
        )
    return user


# --- request models -----------------------------------------------------------------


class IngestRequest(BaseModel):
    domain: str = "finance_invoices"
    source: str = "sample_items"


class RunRequest(BaseModel):
    domain: str = "finance_invoices"
    adapter: str = "mock"


class DecisionNote(BaseModel):
    note: str | None = None


# --- endpoints ----------------------------------------------------------------------


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/ingest")
def ingest(req: IngestRequest) -> dict[str, Any]:
    result = service.ingest_domain(req.domain, req.source)
    return {"ingested": result.ingested, "errored": result.errored, "total": result.total}


@app.post("/run")
def run(req: RunRequest) -> dict[str, Any]:
    results = service.run_domain(req.domain, adapter=req.adapter)
    return {
        "results": [
            {
                "case_id": r.case_id,
                "status": r.status,
                "disposition": r.disposition,
                "proposed_action_id": r.proposed_action_id,
                "requires_approval": r.requires_approval,
            }
            for r in results
        ]
    }


@app.get("/cases")
def list_cases(domain: str = "finance_invoices", status: str | None = None) -> dict[str, Any]:
    return {
        "cases": [
            {
                "id": c.id,
                "status": c.status,
                "category": c.payload.get("category"),
                "amount": c.payload.get("amount"),
                "currency": c.payload.get("currency"),
            }
            for c in service.all_cases(domain=domain, status=status)
        ]
    }


@app.get("/cases/{case_id}")
def get_case(case_id: str) -> dict[str, Any]:
    c = service.get_case(case_id)
    if c is None:
        raise HTTPException(status_code=404, detail="No such case.")
    return c.model_dump(mode="json")


@app.get("/approvals")
def approvals() -> dict[str, Any]:
    return {
        "queue": [
            {
                "action_id": e.action_id,
                "case_id": e.case_id,
                "type": e.type,
                "params": e.params,
                "rationale": e.rationale,
            }
            for e in service.approvals_queue()
        ]
    }


@app.post("/approvals/{action_id}/approve")
def approve(
    action_id: str,
    body: DecisionNote,
    user: Annotated[UserToken, Depends(require_privileged)],
) -> dict[str, Any]:
    try:
        return service.approve_action(action_id, user=user.user, note=body.note)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@app.post("/approvals/{action_id}/reject")
def reject(
    action_id: str,
    body: DecisionNote,
    user: Annotated[UserToken, Depends(require_privileged)],
) -> dict[str, Any]:
    try:
        return service.reject_action(action_id, user=user.user, note=body.note)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@app.post("/actions/{action_id}/commit")
def commit(
    action_id: str,
    user: Annotated[UserToken, Depends(require_privileged)],
) -> dict[str, Any]:
    try:
        return service.commit_action(action_id, user=user.user)
    except NotAuthorized as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (NotAllowlisted, BrokerError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/audit/{case_id}")
def audit(case_id: str, verify: bool = False) -> dict[str, Any]:
    events = service.audit_for_case(case_id)
    out: dict[str, Any] = {"events": events}
    if verify:
        out["verification"] = service.verify_case(case_id)
    return out


@app.get("/metrics")
def metrics(domain: str = "finance_invoices") -> dict[str, Any]:
    return service.metrics_summary(domain=domain)
