"""RAG: grounded retrieval with citations + escalation when no policy matches."""

from __future__ import annotations

from opsagent.engine import rag


def test_index_builds_chunks(pack) -> None:  # type: ignore[no-untyped-def]
    # The pack fixture already indexed; re-index and confirm a positive chunk count.
    n = rag.index_corpus("finance_invoices", pack.policy_corpus_path())
    assert n > 0


def test_retrieve_known_category_returns_relevant_cited_chunk(pack) -> None:  # type: ignore[no-untyped-def]
    query = rag.build_query({"category": "travel", "vendor": "United Airlines"})
    result = rag.retrieve("finance_invoices", query)
    assert result.policy_found is True
    assert result.chunks
    assert any("travel" in c.doc.lower() for c in result.chunks)
    # Citations are emitted and scored.
    cites = result.citations()
    assert cites and all(c.score > 0 for c in cites)


def test_retrieve_unknown_category_finds_no_policy(pack) -> None:  # type: ignore[no-untyped-def]
    query = rag.build_query({"category": "cryptocurrency", "vendor": "Zephyr Holdings"})
    result = rag.retrieve("finance_invoices", query)
    assert result.policy_found is False
    assert result.chunks == []


def test_prohibited_category_is_retrievable(pack) -> None:  # type: ignore[no-untyped-def]
    query = rag.build_query({"category": "alcohol", "vendor": "City Wine"})
    result = rag.retrieve("finance_invoices", query)
    assert result.policy_found is True
    assert any("prohibited" in c.doc.lower() for c in result.chunks)
