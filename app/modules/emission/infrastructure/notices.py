"""Tells the owners by email about each real comprobante and each change to real issuing.

So something issued by somebody else is known at once. Sent after the answer; a failure is only
logged, because the comprobante is already in SUNAT.
"""
from __future__ import annotations

from datetime import datetime
from html import escape
from uuid import UUID

from fastapi import BackgroundTasks, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.companies.domain.enums import UserRole, UserStatus
from app.modules.companies.infrastructure.persistence.models import UserModel
from app.modules.emission.application.dtos import ElectronicDocumentDTO
from app.modules.emission.domain.enums import EmissionStatus, Environment
from app.modules.emission.infrastructure.persistence.models import ElectronicDocumentModel
from app.modules.emission.infrastructure.sunat.ubl import LIMA
from app.shared.infrastructure.database import get_db
from app.shared.infrastructure.email import brevo
from app.shared.infrastructure.email.layout import FONT, page

#: The free plan sends 300 a day and the sign-in codes need theirs.
DAILY = 100
NOT_YOU = (
    "¿No fuiste tú? Entra a bria, ve a Emitir → Activar emisión real y vuelve al modo prueba. "
    "Después cambia tu contraseña y tu clave de emisión."
)
STATE = {
    EmissionStatus.ACEPTADO: "Aceptada por SUNAT", EmissionStatus.RECHAZADO: "SUNAT la rechazó: no vale",
    EmissionStatus.PENDIENTE: "SUNAT todavía no responde; bria la enviará otra vez",
}


def _send(to: str, name: str, subject: str, title: str, rows: list[tuple[str, str]], foot: str) -> None:
    cells = "".join(
        f'<tr><td style="padding:9px 0;border-top:1px solid #2a2d34;color:#a4a9b3;">{escape(k)}</td>'
        f'<td align="right" style="padding:9px 0 9px 14px;border-top:1px solid #2a2d34;color:#f4f5f7;font-weight:700;">{escape(v)}</td></tr>'
        for k, v in rows
    )
    body = (
        f'<tr><td style="padding:20px 32px 0;"><table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        f'style="{FONT}font-size:15px;line-height:1.4;">{cells}</table></td></tr>'
    )
    brevo.send_email(
        to=to, name=name, subject=subject,
        html=page(preview=escape(" · ".join(v for _, v in rows)[:120]), title=escape(title), body=body, foot=escape(foot)),
        text="\n".join([title, "", *(f"{k}: {v}" for k, v in rows), "", foot, ""]),
    )


class Notices:
    def __init__(self, session: Session, background: BackgroundTasks) -> None:
        self._s = session
        self._background = background

    def _tell(self, company_id: UUID, subject: str, title: str, rows: list[tuple[str, str]], foot: str = NOT_YOU) -> None:
        if not brevo.is_configured():
            return
        for email, name in self._s.execute(select(UserModel.email, UserModel.full_name).where(
            UserModel.company_id == company_id, UserModel.role == UserRole.OWNER.value,
            UserModel.status != UserStatus.DISABLED.value, UserModel.email.is_not(None),
        )).all():
            self._background.add_task(_send, str(email), name, subject, title, rows, foot)

    def _who(self, user_id: UUID) -> str:
        return self._s.execute(select(UserModel.full_name).where(UserModel.id == user_id)).scalar_one_or_none() or "Alguien"

    def issued(self, company_id: UUID, user_id: UUID, d: ElectronicDocumentDTO) -> None:
        if d.environment != Environment.PRODUCTION:
            return
        at = d.issued_at.astimezone(LIMA)
        midnight = at.replace(hour=0, minute=0, second=0, microsecond=0)
        today = self._s.execute(select(func.count()).select_from(ElectronicDocumentModel).where(
            ElectronicDocumentModel.company_id == company_id, ElectronicDocumentModel.environment == Environment.PRODUCTION.value,
            ElectronicDocumentModel.issued_at >= midnight,
        )).scalar_one()
        if today > DAILY:
            return
        kind = "Nota de crédito" if d.corrects_number else d.document_type.value.capitalize()
        rows = [
            ("Número", d.number), ("Total", f"S/ {d.total:,.2f}"), ("Cliente", d.client_name or "Sin nombre"),
            *([("Anula", d.corrects_number)] if d.corrects_number else []),
            ("La emitió", self._who(user_id)), ("Hora", f"{at:%d/%m/%Y %H:%M}"), ("Estado", STATE[d.status]),
        ]
        if today == DAILY:
            rows.append(("Aviso", f"Hoy ya van {DAILY}. No avisaremos de las demás hasta mañana; míralas en Emitir."))
        self._tell(company_id, f"{kind} {d.number} por S/ {d.total:,.2f}", f"Se emitió una {kind.lower()} real", rows)

    def changed(self, company_id: UUID, user_id: UUID, what: str) -> None:
        now = datetime.now(LIMA)
        self._tell(company_id, f"bria: {what[0].lower()}{what[1:]}", what, [("Lo hizo", self._who(user_id)), ("Hora", f"{now:%d/%m/%Y %H:%M}")])


def get_notices(background: BackgroundTasks, db: Session = Depends(get_db, scope="function")) -> Notices:
    return Notices(db, background)
