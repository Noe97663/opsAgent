"""Ingestion: schema validation, quality checks, duplicate detection, lineage."""

from __future__ import annotations

from opsagent.adapters.source_dir import RawItem
from opsagent.engine import ingest


def test_valid_item_ingests_with_lineage(pack) -> None:  # type: ignore[no-untyped-def]
    from tests.conftest import make_case

    case = make_case(pack, amount=250.0)
    assert case.status == "ingested"
    steps = [step.step for step in case.lineage]
    assert "source" in steps and "validate" in steps and "quality_check" in steps


def test_malformed_item_becomes_error_case_without_crashing(pack) -> None:  # type: ignore[no-untyped-def]
    item = RawItem(raw_ref="bad.json", data={"vendor": "", "amount": "not-a-number"})
    case = ingest.ingest_item(pack, item, existing_keys=set())
    assert case.status == "error"
    assert any(f.code == "schema_invalid" for f in case.quality_flags)


def test_missing_receipt_over_threshold_flagged(pack) -> None:  # type: ignore[no-untyped-def]
    from tests.conftest import make_case

    case = make_case(pack, amount=300.0, attachment_ref=None)
    assert any(f.code == "missing_receipt" for f in case.quality_flags)


def test_duplicate_detected_against_existing(pack) -> None:  # type: ignore[no-untyped-def]
    data = {
        "vendor": "Acme Co",
        "invoice_id": "DUP-1",
        "submitter": "alice",
        "date": "2026-01-10",
        "currency": "USD",
        "amount": 100.0,
        "category": "travel",
        "line_items": [],
        "attachment_ref": "r.pdf",
    }
    existing: set[str] = set()
    first = ingest.ingest_item(pack, RawItem(raw_ref="a.json", data=data), existing_keys=existing)
    assert not any(f.code == "duplicate" for f in first.quality_flags)
    second = ingest.ingest_item(pack, RawItem(raw_ref="b.json", data=data), existing_keys=existing)
    assert any(f.code == "duplicate" for f in second.quality_flags)


def test_unknown_currency_flagged_as_error(pack) -> None:  # type: ignore[no-untyped-def]
    from tests.conftest import make_case

    case = make_case(pack, currency="JPY")
    assert any(f.code == "unknown_currency" and f.severity == "error" for f in case.quality_flags)
