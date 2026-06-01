"""Thin persistence helpers for Cases (load/save the serialised pydantic Case)."""

from __future__ import annotations

from sqlalchemy import select

from opsagent.db import session_scope
from opsagent.models import Case, CaseRow


def load_case(case_id: str) -> Case | None:
    with session_scope() as s:
        row = s.get(CaseRow, case_id)
        if row is None:
            return None
        return Case.model_validate(row.data)


def save_case(case: Case, *, dedupe_key: str | None = None) -> None:
    with session_scope() as s:
        row = s.get(CaseRow, case.id)
        if row is None:
            row = CaseRow(id=case.id, dedupe_key=dedupe_key or "")
            s.add(row)
        row.domain = case.domain
        row.source = case.source
        row.status = case.status
        if dedupe_key is not None:
            row.dedupe_key = dedupe_key
        row.data = case.model_dump(mode="json")


def list_cases(domain: str | None = None, status: str | None = None) -> list[Case]:
    with session_scope() as s:
        stmt = select(CaseRow).order_by(CaseRow.created_at)
        if domain:
            stmt = stmt.where(CaseRow.domain == domain)
        if status:
            stmt = stmt.where(CaseRow.status == status)
        rows = s.execute(stmt).scalars().all()
        return [Case.model_validate(r.data) for r in rows]
