"""Shared test fixtures: an isolated temp-SQLite database per test + helpers."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Iterator
from typing import Any

import pytest

from opsagent import config, db
from opsagent.adapters.source_dir import RawItem
from opsagent.engine import ingest, rag
from opsagent.models import Case
from opsagent.registry import get_domain


@pytest.fixture(autouse=True)
def isolated_db() -> Iterator[None]:
    """Give each test a fresh on-disk SQLite DB (so multiple sessions share state)."""
    fd, path = tempfile.mkstemp(suffix=".db", prefix="opsagent-test-")
    os.close(fd)
    prev = os.environ.get("OPSAGENT_DATABASE_URL")
    os.environ["OPSAGENT_DATABASE_URL"] = f"sqlite:///{path}"
    # Deterministic mock adapters, no keys.
    os.environ["OPSAGENT_LLM_ADAPTER"] = "mock"
    os.environ["OPSAGENT_EMBED_ADAPTER"] = "mock"
    config.reset_settings()
    db.reset_engine()
    db.init_db()

    # Reset any tool fault injection between tests.
    from domains.finance_invoices import tools as finance_tools

    finance_tools.reset_faults()

    try:
        yield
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


@pytest.fixture
def pack():  # type: ignore[no-untyped-def]
    p = get_domain("finance_invoices")
    rag.index_corpus("finance_invoices", p.policy_corpus_path())
    return p


_BASE_ITEM: dict[str, Any] = {
    "vendor": "Acme Co",
    "invoice_id": "INV-1",
    "submitter": "alice",
    "date": "2026-01-10",
    "currency": "USD",
    "amount": 250.0,
    "category": "travel",
    "line_items": [{"description": "thing", "amount": 250.0, "quantity": 1}],
    "attachment_ref": "receipt.pdf",
}


def make_case(pack, *, raw_ref: str = "item.json", **overrides: Any) -> Case:  # type: ignore[no-untyped-def]
    data = {**_BASE_ITEM, **overrides}
    item = RawItem(raw_ref=raw_ref, data=data)
    return ingest.ingest_item(pack, item, existing_keys=set())
