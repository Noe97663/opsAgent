"""FastAPI surface + auth/permissions (Section 7 / 8.2)."""

from __future__ import annotations

from fastapi.testclient import TestClient

from opsagent.api import app

SUBMITTER = {"Authorization": "Bearer submitter-token"}
APPROVER = {"Authorization": "Bearer approver-token"}


def _ingest_and_run(client: TestClient) -> str:
    client.post("/ingest", json={"domain": "finance_invoices", "source": "sample_items"})
    client.post("/run", json={"domain": "finance_invoices", "adapter": "mock"})
    queue = client.get("/approvals").json()["queue"]
    assert queue, "expected at least one action awaiting approval"
    return queue[0]["action_id"]


def test_health() -> None:
    with TestClient(app) as client:
        assert client.get("/health").json()["status"] == "ok"


def test_full_pipeline_and_permissions() -> None:
    with TestClient(app) as client:
        action_id = _ingest_and_run(client)

        # No token -> 401.
        assert client.post(f"/approvals/{action_id}/approve", json={}).status_code == 401

        # Submitter cannot approve -> 403.
        r = client.post(f"/approvals/{action_id}/approve", json={}, headers=SUBMITTER)
        assert r.status_code == 403

        # Submitter cannot commit -> 403.
        assert (
            client.post(f"/actions/{action_id}/commit", headers=SUBMITTER).status_code == 403
        )

        # Approver can approve, then commit.
        r = client.post(f"/approvals/{action_id}/approve", json={"note": "ok"}, headers=APPROVER)
        assert r.status_code == 200
        r = client.post(f"/actions/{action_id}/commit", headers=APPROVER)
        assert r.status_code == 200
        assert r.json()["committed"] is True

        # Idempotent re-commit.
        r2 = client.post(f"/actions/{action_id}/commit", headers=APPROVER)
        assert r2.json()["idempotent_replay"] is True


def test_cases_and_audit_endpoints() -> None:
    with TestClient(app) as client:
        client.post("/ingest", json={})
        client.post("/run", json={})
        cases = client.get("/cases").json()["cases"]
        assert cases
        case_id = cases[0]["id"]

        detail = client.get(f"/cases/{case_id}")
        assert detail.status_code == 200

        audit = client.get(f"/audit/{case_id}", params={"verify": True}).json()
        assert audit["events"]
        assert audit["verification"]["intact"] is True


def test_metrics_endpoint() -> None:
    with TestClient(app) as client:
        client.post("/ingest", json={})
        client.post("/run", json={})
        m = client.get("/metrics").json()
        assert m["cases_processed"] > 0
