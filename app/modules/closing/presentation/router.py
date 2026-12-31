"""Closing module — «Cierre del día»."""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy.orm import Session

from app.modules.closing.application.closing import CloseDay, Count, DayDTO
from app.modules.closing.infrastructure.repositories import SqlClosingStore, SqlDayReader
from app.modules.emission.application.dictation import one_line
from app.modules.emission.application.use_cases import current_environment
from app.modules.emission.domain.ports import Activation
from app.modules.emission.presentation.router import get_activation
from app.modules.sales.domain.services import lima_today
from app.shared.infrastructure.database import get_db
from app.shared.presentation.deps import AuthenticatedUser, require_company_access

router = APIRouter()

Money = Annotated[Decimal, Field(ge=0, le=9_999_999, decimal_places=2)]


class CloseRequest(BaseModel):
    opening: Money = Decimal("0")
    withdrawn: Money = Decimal("0")
    counted: Money
    note: Annotated[str, Field(max_length=250), AfterValidator(one_line)] = ""


def get_closing(
    db: Session = Depends(get_db, scope="function"), activation: Activation | None = Depends(get_activation)
) -> CloseDay:
    return CloseDay(SqlDayReader(db, current_environment(activation)), SqlClosingStore(db))


@router.get("", response_model=DayDTO)
def read_day(
    company_id: UUID,
    day: date | None = None,
    _: AuthenticatedUser = Depends(require_company_access),
    closing: CloseDay = Depends(get_closing),
) -> DayDTO:
    return closing.read(company_id, day or lima_today())


@router.put("/{day}", response_model=DayDTO)
def close_day(
    company_id: UUID,
    day: date,
    request: CloseRequest,
    _: AuthenticatedUser = Depends(require_company_access),
    closing: CloseDay = Depends(get_closing),
) -> DayDTO:
    return closing.close(company_id, day, Count(**request.model_dump()), datetime.now(timezone.utc), lima_today())
