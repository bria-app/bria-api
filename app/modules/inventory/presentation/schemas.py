"""Inventory module — presentation request schemas."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, model_validator


class CreateMovementRequest(BaseModel):
    product_id: UUID
    movement_type: str
    quantity: int = Field(gt=0)
    reason: str = ""
    occurred_at: datetime | None = None
    # Inbound only: cost of the received units → updates the weighted-average cost.
    unit_cost: Decimal | None = Field(default=None, ge=0)
    reference_type: str | None = Field(default=None, max_length=20)
    reference_id: UUID | None = None


class ArrivalLineRequest(BaseModel):
    """A product the shop has, or the name and price of a new one."""

    product_id: UUID | None = None
    name: str = Field(default="", max_length=255)
    unit_price: Decimal = Field(default=Decimal("0"), ge=0, le=9_999_999, decimal_places=2)
    barcode: str | None = Field(default=None, max_length=64)
    #: What each one cost her, all of it: without a factura there is no IGV to take back.
    unit_cost: Decimal | None = Field(default=None, ge=0, le=9_999_999, decimal_places=2)
    quantity: int = Field(gt=0, le=99_999)

    @model_validator(mode="after")
    def _says_which(self) -> ArrivalLineRequest:
        if self.product_id is None and not self.name.strip():
            raise ValueError("Falta el producto")
        return self


class ArrivalRequest(BaseModel):
    #: Made by the app once per arrival: repeating it adds nothing more.
    request_id: UUID
    lines: list[ArrivalLineRequest] = Field(min_length=1, max_length=100)


class StockAdjustmentRequest(BaseModel):
    product_id: UUID
    mode: Literal["set", "delta"]
    quantity: int
    reason: Literal["conteo", "merma", "robo", "vencido", "otro"]
    note: str | None = Field(default=None, max_length=180)


class CreateSnapshotRequest(BaseModel):
    product_id: UUID
    quantity_on_hand: int
    snapshot_at: datetime | None = None


class CreateReplenishmentRequest(BaseModel):
    product_id: UUID
    quantity: int


class UpdateReplenishmentRequest(BaseModel):
    status: str


class CreateStockoutRequest(BaseModel):
    product_id: UUID
    started_at: datetime | None = None


class CloseStockoutRequest(BaseModel):
    ended_at: datetime | None = None
