"""Sends again, by itself, the real comprobantes SUNAT has not answered for.

A factura that does not reach SUNAT within three days loses its value, so it cannot depend on
somebody remembering to press a button.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.emission.application.use_cases import ResendDocument
from app.modules.emission.domain.entities import ALREADY_REGISTERED
from app.modules.emission.domain.enums import EmissionStatus, Environment
from app.modules.emission.domain.ports import SunatGateway
from app.modules.emission.infrastructure.persistence.models import ElectronicDocumentModel as Model
from app.modules.emission.infrastructure.persistence.repositories import SqlCredentialRepository, SqlDocumentRepository
from app.modules.emission.infrastructure.shop import SqlShop
from app.modules.emission.infrastructure.sunat.beta import SunatBetaGateway
from app.modules.emission.infrastructure.sunat.production import SunatByEnvironment, SunatProductionGateway

logger = logging.getLogger(__name__)

EVERY_SECONDS = 10 * 60
#: Enough for the one that is being issued right now to get its answer.
SETTLED = timedelta(minutes=2)
#: After this SUNAT would only reject it: a person has to decide.
GIVE_UP = timedelta(days=7)
BATCH = 50


def gateway(session: Session) -> SunatGateway:
    return SunatByEnvironment(SunatBetaGateway(), SunatProductionGateway(SqlCredentialRepository(session)))


def resend_pending(sessions: Callable[[], Session], make_gateway: Callable[[Session], SunatGateway] = gateway) -> int:
    """How many got an answer. Each one in its own transaction: a failure does not stop the rest."""
    now = datetime.now(timezone.utc)
    with sessions() as session:
        pending = session.execute(
            select(Model.company_id, Model.id).where(
                Model.environment == Environment.PRODUCTION.value, Model.status == EmissionStatus.PENDIENTE.value,
                Model.sunat_code != ALREADY_REGISTERED, Model.issued_at.between(now - GIVE_UP, now - SETTLED),
            ).order_by(Model.issued_at).limit(BATCH)
        ).all()
    answered = 0
    for company_id, document_id in pending:
        try:
            with sessions() as session:
                result = ResendDocument(SqlDocumentRepository(session), make_gateway(session), SqlShop(session)).execute(company_id, document_id)
                answered += result.status != EmissionStatus.PENDIENTE
        except Exception as error:  # noqa: BLE001  (one comprobante must not stop the others)
            logger.error("Could not send again a pending comprobante: %s", type(error).__name__)
    return answered


async def keep_sending(sessions: Callable[[], Session]) -> None:
    while True:
        await asyncio.sleep(EVERY_SECONDS)
        try:
            answered = await asyncio.to_thread(resend_pending, sessions)
            if answered:
                logger.info("SUNAT answered for %d pending comprobante(s).", answered)
        except Exception as error:  # noqa: BLE001  (the next round tries again)
            logger.error("The round of pending comprobantes failed: %s", type(error).__name__)
