"""RAG: chunk -> embed -> store -> retrieve with citations (Section 5.3).

Chunks the domain policy corpus, embeds via the embedding adapter, and stores chunks +
vectors in the ``chunks`` table. Retrieval loads the domain's chunks and ranks them by
cosine similarity (an in-memory vector index, populated from the table — identical on
SQLite and Postgres; pgvector is available on the real path for scale).

If the best chunk's similarity is below ``RAG_RELEVANCE_THRESHOLD``, retrieval returns
``policy_found=False`` so the policy step ESCALATES instead of guessing.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import delete, select

from opsagent.adapters import get_embedding_adapter
from opsagent.config import RAG_RELEVANCE_THRESHOLD, RAG_TOP_K, get_settings
from opsagent.db import session_scope
from opsagent.models import ChunkRow, Citation


@dataclass
class RetrievedChunk:
    chunk_id: str
    doc: str
    text: str
    score: float


@dataclass
class RetrievalResult:
    chunks: list[RetrievedChunk]
    policy_found: bool
    best_score: float

    def citations(self) -> list[Citation]:
        return [
            Citation(chunk_id=c.chunk_id, doc=c.doc, text=c.text, score=c.score) for c in self.chunks
        ]


def _chunk_markdown(text: str) -> list[str]:
    """Split a markdown doc into chunks on blank lines / headings, keeping headings."""
    blocks: list[str] = []
    current: list[str] = []
    for line in text.splitlines():
        if line.startswith("#") and current:
            blocks.append("\n".join(current).strip())
            current = [line]
        elif line.strip() == "" and current:
            blocks.append("\n".join(current).strip())
            current = []
        else:
            current.append(line)
    if current:
        blocks.append("\n".join(current).strip())
    return [b for b in blocks if b]


def index_corpus(domain: str, corpus_path: str) -> int:
    """(Re)build the vector index for a domain's policy corpus. Returns chunk count."""
    settings = get_settings()
    embedder = get_embedding_adapter(settings.embed_adapter)

    path = Path(corpus_path)
    docs = sorted(path.glob("*.md"))
    chunk_texts: list[str] = []
    chunk_meta: list[tuple[str, str]] = []  # (chunk_id, doc)
    for doc in docs:
        content = doc.read_text(encoding="utf-8")
        for i, block in enumerate(_chunk_markdown(content)):
            chunk_id = f"{doc.stem}#{i}"
            chunk_texts.append(block)
            chunk_meta.append((chunk_id, doc.name))

    embeddings = embedder.embed(chunk_texts) if chunk_texts else []

    with session_scope() as s:
        s.execute(delete(ChunkRow).where(ChunkRow.domain == domain))
        for (chunk_id, doc_name), text, emb in zip(chunk_meta, chunk_texts, embeddings, strict=True):
            s.add(
                ChunkRow(
                    id=f"{domain}:{chunk_id}",
                    domain=domain,
                    doc=doc_name,
                    text=text,
                    embedding=emb,
                )
            )
    return len(chunk_texts)


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


_DISTINCTIVE_RE = re.compile(r"[a-z0-9_]+")


def build_query(payload: dict) -> str:
    """Construct a retrieval query emphasising the distinctive category token."""
    category = str(payload.get("category", "")).replace("_", " ")
    vendor = str(payload.get("vendor", ""))
    return f"{category} {category} category policy for {vendor}".strip()


def retrieve(domain: str, query: str, *, top_k: int = RAG_TOP_K) -> RetrievalResult:
    settings = get_settings()
    embedder = get_embedding_adapter(settings.embed_adapter)
    qvec = embedder.embed([query])[0]

    with session_scope() as s:
        rows = s.execute(select(ChunkRow).where(ChunkRow.domain == domain)).scalars().all()
        scored = [
            RetrievedChunk(
                chunk_id=r.id,
                doc=r.doc,
                text=r.text,
                score=_cosine(qvec, r.embedding),
            )
            for r in rows
        ]
    scored.sort(key=lambda c: c.score, reverse=True)
    top = scored[:top_k]
    best = top[0].score if top else 0.0
    policy_found = best >= RAG_RELEVANCE_THRESHOLD
    # Only surface chunks that clear the relevance bar.
    relevant = [c for c in top if c.score >= RAG_RELEVANCE_THRESHOLD] if policy_found else []
    return RetrievalResult(chunks=relevant, policy_found=policy_found, best_score=best)
