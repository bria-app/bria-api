"""SUNAT's real service. Whatever is accepted here is a comprobante with tax value.

It only sends documents marked PRODUCTION, signed with their own company's certificate, and only
from the published server: a copy running on a laptop can never issue for real.
"""
from __future__ import annotations

from app.config import settings
from app.modules.emission.domain.entities import ElectronicDocument
from app.modules.emission.domain.enums import EmissionStatus, Environment
from app.modules.emission.domain.ports import CredentialRepository, Credentials, SunatAnswer, SunatGateway
from app.modules.emission.infrastructure.sunat import client
from app.shared.domain.errors import ConflictError

URL = "https://e-factura.sunat.gob.pe/ol-ti-itcpfegem/billService"
NO_CREDENTIALS = "Falta el certificado o el usuario de SUNAT. Cárgalos en Activar emisión real."


class RealIssuingUnavailableError(ConflictError):
    pass


def access_problem(ruc: str, credentials: Credentials) -> str | None:
    if not settings.is_production:
        return "La emisión real solo funciona en la versión publicada de bria."
    return client.access_problem(URL, f"{ruc}{credentials.sol_user}", credentials.sol_password)


class SunatProductionGateway:
    def __init__(self, credentials: CredentialRepository) -> None:
        self._credentials = credentials

    def _for(self, document: ElectronicDocument) -> Credentials | None:
        if not settings.is_production or document.environment != Environment.PRODUCTION:
            return None
        return self._credentials.credentials(document.company_id)

    def sign(self, document: ElectronicDocument) -> tuple[bytes, str]:
        credentials = self._for(document)
        if credentials is None:
            raise RealIssuingUnavailableError(message=NO_CREDENTIALS)
        return client.sign(document, credentials.key_pem.encode(), credentials.certificate_pem)

    def send(self, document: ElectronicDocument) -> SunatAnswer:
        credentials = self._for(document)
        if credentials is None:
            return SunatAnswer(EmissionStatus.PENDIENTE, "", NO_CREDENTIALS)
        return client.send(document, URL, f"{document.issuer.ruc}{credentials.sol_user}", credentials.sol_password)


class SunatByEnvironment:
    """Each comprobante goes where it was issued for, whatever is switched on now."""

    def __init__(self, beta: SunatGateway, production: SunatGateway) -> None:
        self._gateways = {Environment.BETA: beta, Environment.PRODUCTION: production}

    def sign(self, document: ElectronicDocument) -> tuple[bytes, str]:
        return self._gateways[document.environment].sign(document)

    def send(self, document: ElectronicDocument) -> SunatAnswer:
        return self._gateways[document.environment].send(document)
