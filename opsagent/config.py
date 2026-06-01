"""Runtime configuration, all driven by environment variables (no secrets in the repo).

The defaults make the *mock* pipeline run with zero configuration on a local SQLite
database. The real path (Postgres + pgvector, real LLM keys) is selected purely by
setting environment variables — no code changes required.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

# --- Auto-approve envelope / workflow thresholds -------------------------------------

# A compliant payment strictly below this amount, with no quality flags and confidence
# at/above CONFIDENCE_THRESHOLD, may auto-commit without human approval.
AUTO_APPROVE_LIMIT_USD: float = 1000.0

# Above this amount, only an ``admin`` (e.g. CFO) may authorise; between the auto limit
# and this, an ``approver`` may authorise.
ADMIN_APPROVAL_LIMIT_USD: float = 25000.0

# Minimum decision confidence required for auto-approval.
CONFIDENCE_THRESHOLD: float = 0.8

# Receipts are required for any expense at/above this amount.
RECEIPT_REQUIRED_OVER_USD: float = 75.0

# Sane upper bound for a single item; anything above is treated as malformed.
AMOUNT_SANITY_MAX_USD: float = 1_000_000.0

# --- RAG ----------------------------------------------------------------------------

# Top-k chunks retrieved for the policy step.
RAG_TOP_K: int = 4

# Minimum cosine similarity for a chunk to count as "relevant". If the best chunk is
# below this, the policy step treats the policy as NOT FOUND and escalates (never guesses).
RAG_RELEVANCE_THRESHOLD: float = 0.12

# Dimensionality of the deterministic mock embedding.
MOCK_EMBED_DIM: int = 512


@dataclass(frozen=True)
class UserToken:
    """A bearer token mapped to a user and role (local demo auth; no real IdP)."""

    token: str
    user: str
    role: str  # "submitter" | "approver" | "admin"


_DEFAULT_TOKENS = (
    "submitter-token:alice:submitter",
    "approver-token:bob:approver",
    "admin-token:carol:admin",
)

# Roles allowed to approve/reject/commit.
PRIVILEGED_ROLES: frozenset[str] = frozenset({"approver", "admin"})


def _parse_tokens(raw: str) -> dict[str, UserToken]:
    tokens: dict[str, UserToken] = {}
    for entry in raw.split(","):
        entry = entry.strip()
        if not entry:
            continue
        parts = entry.split(":")
        if len(parts) != 3:
            raise ValueError(f"Malformed OPSAGENT_TOKENS entry: {entry!r}")
        token, user, role = (p.strip() for p in parts)
        tokens[token] = UserToken(token=token, user=user, role=role)
    return tokens


@dataclass
class Settings:
    """Process-wide settings resolved from the environment."""

    database_url: str = field(
        default_factory=lambda: os.environ.get("OPSAGENT_DATABASE_URL", "sqlite:///opsagent.db")
    )
    llm_adapter: str = field(default_factory=lambda: os.environ.get("OPSAGENT_LLM_ADAPTER", "mock"))
    embed_adapter: str = field(
        default_factory=lambda: os.environ.get("OPSAGENT_EMBED_ADAPTER", "mock")
    )
    openai_api_key: str | None = field(
        default_factory=lambda: os.environ.get("OPENAI_API_KEY") or None
    )
    anthropic_api_key: str | None = field(
        default_factory=lambda: os.environ.get("ANTHROPIC_API_KEY") or None
    )
    tokens: dict[str, UserToken] = field(
        default_factory=lambda: _parse_tokens(
            os.environ.get("OPSAGENT_TOKENS", ",".join(_DEFAULT_TOKENS))
        )
    )

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    def user_for_token(self, token: str) -> UserToken | None:
        return self.tokens.get(token)

    def role_for_user(self, user: str) -> str | None:
        for ut in self.tokens.values():
            if ut.user == user:
                return ut.role
        return None


_settings: Settings | None = None


def get_settings() -> Settings:
    """Return the process-wide settings singleton (re-reads env on first access)."""
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings


def reset_settings() -> None:
    """Force re-resolution from the environment (used by tests)."""
    global _settings
    _settings = None
