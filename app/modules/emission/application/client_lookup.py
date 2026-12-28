"""Emission module — a customer's name from their DNI or RUC."""
from __future__ import annotations

from typing import Protocol

from pydantic import BaseModel

from app.modules.invoicing.domain.services import is_valid_dni, is_valid_ruc
from app.shared.domain.errors import ConflictError, NotFoundError, ValidationError


class LookupUnavailableError(ConflictError):
    """The outside registry did not answer. The name can always be typed."""


class ClientFoundDTO(BaseModel):
    number: str
    name: str
    address: str = ""
    #: Something to look at before issuing (a RUC that is not active), or empty.
    warning: str = ""


class ClientRegistry(Protocol):
    def find(self, number: str) -> ClientFoundDTO | None:
        """Raises LookupUnavailableError."""
        ...


class FindClient:
    def __init__(self, registry: ClientRegistry) -> None:
        self._registry = registry

    def execute(self, number: str) -> ClientFoundDTO:
        if not (is_valid_dni(number) or is_valid_ruc(number)):
            raise ValidationError(message="Revisa el número: el DNI tiene 8 dígitos y el RUC 11.")
        found = self._registry.find(number)
        if found is None or not found.name:
            raise NotFoundError(message="No encontramos el nombre. Escríbelo tú.")
        return found
