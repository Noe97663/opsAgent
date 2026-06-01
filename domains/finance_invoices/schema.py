"""Finance invoice/expense payload schema (Section 6)."""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel, Field


class LineItem(BaseModel):
    description: str
    amount: float
    quantity: int = 1


class InvoicePayload(BaseModel):
    vendor: str = Field(min_length=1)
    invoice_id: str = Field(min_length=1)
    submitter: str = Field(min_length=1)
    date: date
    currency: str = Field(min_length=3, max_length=3)
    amount: float
    category: str = Field(min_length=1)
    line_items: list[LineItem] = Field(default_factory=list)
    attachment_ref: str | None = None

    @property
    def has_receipt(self) -> bool:
        return bool(self.attachment_ref)
