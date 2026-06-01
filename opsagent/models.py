"""Data schemas: pydantic models (the domain/API contract) + SQLAlchemy ORM tables.

The pydantic models mirror Section 4 of the spec. Rich nested structures are persisted
as JSON columns so the engine stays storage-agnostic and works identically on SQLite and
Postgres. (pgvector is wired in docker-compose for the real path; the in-memory vector
index in ``engine/rag.py`` is populated from the ``chunks`` table either way.)
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, Field
from sqlalchemy import JSON, Boolean, DateTime, Float, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ======================================================================================
# pydantic contract models (Section 4)
# ======================================================================================

Status = Literal[
    "ingested",
    "validated",
    "policy_checked",
    "decision_proposed",
    "awaiting_approval",
    "committed",
    "rejected",
    "escalated",
    "error",
]

StepName = Literal["validator", "policy", "decision", "router"]
Severity = Literal["info", "warn", "error"]


class QualityFlag(BaseModel):
    code: str
    message: str
    severity: Severity = "warn"


class LineageStep(BaseModel):
    step: str  # "source" | "validate" | "transform" | ...
    actor: str
    timestamp: datetime = Field(default_factory=utcnow)
    detail: str | None = None


class Citation(BaseModel):
    chunk_id: str
    doc: str
    text: str
    score: float


class AgentDecision(BaseModel):
    step: StepName
    adapter: str
    model: str
    prompt_version: str
    input_digest: str  # hash of inputs, for reproducibility
    output: dict[str, Any]  # structured output for this step
    confidence: float | None = None
    citations: list[Citation] = Field(default_factory=list)
    timestamp: datetime = Field(default_factory=utcnow)


class ProposedAction(BaseModel):
    id: str
    type: str  # must be on the domain tool allowlist
    params: dict[str, Any]
    dry_run: bool = True
    idempotency_key: str  # deterministic from case + action type + params
    within_auto_limit: bool  # broker-computed
    requires_approval: bool
    rationale: str
    state_changing: bool = False


class ApprovalRecord(BaseModel):
    action_id: str
    approver: str
    role: str  # must be "approver" or "admin"
    decision: Literal["approve", "reject"]
    note: str | None = None
    timestamp: datetime = Field(default_factory=utcnow)


class Case(BaseModel):
    id: str
    domain: str
    source: str
    raw_ref: str
    ingested_at: datetime = Field(default_factory=utcnow)
    payload: dict[str, Any]
    quality_flags: list[QualityFlag] = Field(default_factory=list)
    lineage: list[LineageStep] = Field(default_factory=list)
    status: Status = "ingested"
    decisions: list[AgentDecision] = Field(default_factory=list)
    proposed_action: ProposedAction | None = None
    committed_action_id: str | None = None


class AuditEvent(BaseModel):
    seq: int
    timestamp: datetime
    actor: str  # "system" | "agent:<step>" | "human:<user>"
    event_type: str
    payload: dict[str, Any]
    prev_hash: str
    hash: str


# ======================================================================================
# Domain-pack interface (Section 4.5)
# ======================================================================================


class ToolSpec(BaseModel):
    name: str
    params_schema: dict[str, Any] = Field(default_factory=dict)
    state_changing: bool = False
    description: str = ""


@runtime_checkable
class DomainPack(Protocol):
    name: str
    PayloadModel: type[BaseModel]

    def quality_checks(self, payload: BaseModel, *, existing_keys: set[str]) -> list[QualityFlag]:
        ...

    def policy_corpus_path(self) -> str: ...

    def tools(self) -> list[ToolSpec]: ...

    def allowlist(self) -> set[str]: ...

    def auto_approve(self, case: Case, decision: dict[str, Any]) -> tuple[bool, str]:
        ...

    def decision_rubric(self) -> str: ...

    def dedupe_key(self, payload: BaseModel) -> str:
        """Stable key used for duplicate detection at ingest time."""
        ...

    def action_params(self, case: Case, action_type: str) -> dict[str, Any]:
        """Build the tool parameters for a routed action from the case."""
        ...

    def execute_tool(self, name: str, params: dict[str, Any]) -> dict[str, Any]:
        """Perform a tool's side effect (state-changing tools write the mock ledger)."""
        ...


# ======================================================================================
# SQLAlchemy ORM (Section 4 persistence)
# ======================================================================================


class Base(DeclarativeBase):
    pass


class CaseRow(Base):
    __tablename__ = "cases"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    domain: Mapped[str] = mapped_column(String(64), index=True)
    source: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(32), index=True)
    dedupe_key: Mapped[str] = mapped_column(String(256), index=True, default="")
    data: Mapped[dict[str, Any]] = mapped_column(JSON)  # full serialised Case
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class ActionRow(Base):
    __tablename__ = "actions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    case_id: Mapped[str] = mapped_column(String(64), index=True)
    type: Mapped[str] = mapped_column(String(64))
    params: Mapped[dict[str, Any]] = mapped_column(JSON)
    dry_run: Mapped[bool] = mapped_column(Boolean, default=True)
    idempotency_key: Mapped[str] = mapped_column(String(256), unique=True, index=True)
    within_auto_limit: Mapped[bool] = mapped_column(Boolean, default=False)
    requires_approval: Mapped[bool] = mapped_column(Boolean, default=True)
    state_changing: Mapped[bool] = mapped_column(Boolean, default=False)
    rationale: Mapped[str] = mapped_column(Text, default="")
    committed: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)


class ApprovalRow(Base):
    __tablename__ = "approvals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    action_id: Mapped[str] = mapped_column(String(64), index=True)
    approver: Mapped[str] = mapped_column(String(64))
    role: Mapped[str] = mapped_column(String(32))
    decision: Mapped[str] = mapped_column(String(16))
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AuditRow(Base):
    __tablename__ = "audit_log"

    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    case_id: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    actor: Mapped[str] = mapped_column(String(64))
    event_type: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)
    prev_hash: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64))


class LedgerRow(Base):
    """The mock ledger — the only place state-changing tool side effects land."""

    __tablename__ = "ledger"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    idempotency_key: Mapped[str] = mapped_column(String(256), unique=True, index=True)
    action_type: Mapped[str] = mapped_column(String(64))
    params: Mapped[dict[str, Any]] = mapped_column(JSON)
    amount: Mapped[float] = mapped_column(Float, default=0.0)
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    timestamp: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ChunkRow(Base):
    """A policy-corpus chunk + its embedding (JSON-serialised float vector)."""

    __tablename__ = "chunks"

    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    domain: Mapped[str] = mapped_column(String(64), index=True)
    doc: Mapped[str] = mapped_column(String(256))
    text: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float]] = mapped_column(JSON)
