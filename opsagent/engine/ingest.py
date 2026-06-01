"""Ingestion: source -> schema validation -> quality checks -> lineage (Section 5.1).

Invalid items become ``error``-status cases (the batch never crashes). Valid items get
quality flags (including duplicate detection against existing cases) and a recorded
lineage trail, then are persisted as ``ingested`` cases and audited.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from pydantic import ValidationError
from sqlalchemy import select

from opsagent.adapters.source_dir import DirectorySource, RawItem
from opsagent.db import session_scope
from opsagent.engine import audit
from opsagent.models import (
    Case,
    CaseRow,
    DomainPack,
    LineageStep,
    QualityFlag,
    utcnow,
)


@dataclass
class IngestResult:
    ingested: list[str]
    errored: list[str]

    @property
    def total(self) -> int:
        return len(self.ingested) + len(self.errored)


def _existing_dedupe_keys(domain: str) -> set[str]:
    with session_scope() as s:
        rows = (
            s.execute(select(CaseRow.dedupe_key).where(CaseRow.domain == domain)).scalars().all()
        )
        return {r for r in rows if r}


def _new_case_id() -> str:
    return f"case-{uuid.uuid4().hex[:12]}"


def ingest_item(pack: DomainPack, item: RawItem, *, existing_keys: set[str]) -> Case:
    """Validate and persist a single raw item as a Case. Never raises on bad data."""
    case_id = _new_case_id()
    lineage = [
        LineageStep(step="source", actor=f"source:{getattr(item, 'source', 'sample_items')}",
                    detail=item.raw_ref),
    ]

    try:
        payload_model = pack.PayloadModel.model_validate(item.data)
    except ValidationError as exc:
        case = Case(
            id=case_id,
            domain=pack.name,
            source="sample_items",
            raw_ref=item.raw_ref,
            ingested_at=utcnow(),
            payload=item.data,
            quality_flags=[
                QualityFlag(
                    code="schema_invalid",
                    message=f"Payload failed schema validation: {exc.error_count()} error(s).",
                    severity="error",
                )
            ],
            lineage=lineage
            + [LineageStep(step="validate", actor="system", detail="schema_invalid")],
            status="error",
        )
        _persist(case, dedupe_key="")
        audit.append(
            event_type="error",
            actor="system",
            case_id=case_id,
            payload={"stage": "ingest", "raw_ref": item.raw_ref, "errors": exc.errors()},
        )
        return case

    lineage.append(LineageStep(step="validate", actor="system", detail="schema_ok"))

    dedupe_key = pack.dedupe_key(payload_model)
    flags = list(pack.quality_checks(payload_model, existing_keys=existing_keys))
    if dedupe_key and dedupe_key in existing_keys:
        flags.append(
            QualityFlag(
                code="duplicate",
                message="An item with the same vendor/invoice/amount was already ingested.",
                severity="error",
            )
        )

    lineage.append(
        LineageStep(step="quality_check", actor="system", detail=f"{len(flags)} flag(s)")
    )

    case = Case(
        id=case_id,
        domain=pack.name,
        source="sample_items",
        raw_ref=item.raw_ref,
        ingested_at=utcnow(),
        payload=payload_model.model_dump(mode="json"),
        quality_flags=flags,
        lineage=lineage,
        status="ingested",
    )
    _persist(case, dedupe_key=dedupe_key)
    existing_keys.add(dedupe_key)
    audit.append(
        event_type="ingested",
        actor="system",
        case_id=case_id,
        payload={
            "raw_ref": item.raw_ref,
            "dedupe_key": dedupe_key,
            "quality_flags": [f.model_dump() for f in flags],
        },
    )
    return case


def ingest_directory(pack: DomainPack, directory: str) -> IngestResult:
    source = DirectorySource(directory)
    existing = _existing_dedupe_keys(pack.name)
    ingested: list[str] = []
    errored: list[str] = []
    for item in source:
        case = ingest_item(pack, item, existing_keys=existing)
        if case.status == "error":
            errored.append(case.id)
        else:
            ingested.append(case.id)
    return IngestResult(ingested=ingested, errored=errored)


def _persist(case: Case, *, dedupe_key: str) -> None:
    with session_scope() as s:
        row = s.get(CaseRow, case.id)
        if row is None:
            row = CaseRow(id=case.id)
            s.add(row)
        row.domain = case.domain
        row.source = case.source
        row.status = case.status
        row.dedupe_key = dedupe_key
        row.data = case.model_dump(mode="json")
