"""Domain-pack registry.

The engine is domain-agnostic; it discovers domain packs by name here. A new domain (e.g.
People-onboarding) is added by implementing ``DomainPack`` and registering it — no engine
code changes.
"""

from __future__ import annotations

from opsagent.models import DomainPack

_REGISTRY: dict[str, DomainPack] = {}


def register(pack: DomainPack) -> None:
    _REGISTRY[pack.name] = pack


def get_domain(name: str) -> DomainPack:
    if name not in _REGISTRY:
        _load_builtin(name)
    if name not in _REGISTRY:
        raise KeyError(f"Unknown domain pack: {name!r}. Registered: {sorted(_REGISTRY)}")
    return _REGISTRY[name]


def list_domains() -> list[str]:
    # Ensure built-ins are discoverable even before first use.
    _load_builtin("finance_invoices")
    return sorted(_REGISTRY)


def _load_builtin(name: str) -> None:
    if name == "finance_invoices" and name not in _REGISTRY:
        from domains.finance_invoices.domain import FinanceInvoicesPack

        register(FinanceInvoicesPack())
