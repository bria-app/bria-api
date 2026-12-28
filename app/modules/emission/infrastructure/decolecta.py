"""Names from SUNAT (RUC) and RENIEC (DNI) through Decolecta (https://decolecta.gitbook.io/docs).

Off until `CLIENT_LOOKUP_TOKEN` is set. It sends the number and nothing else, and logs neither the
number nor the name.
"""
from __future__ import annotations

import logging

import httpx

from app.config import settings
from app.modules.emission.application.client_lookup import ClientFoundDTO, LookupUnavailableError
from app.modules.emission.application.dictation import one_line

logger = logging.getLogger(__name__)

URL = "https://api.decolecta.com/v1"
UNAVAILABLE = "No se pudo buscar el nombre ahora. Escríbelo tú."


def is_configured() -> bool:
    return bool(settings.client_lookup_token.get_secret_value().strip())


class DecolectaRegistry:
    def find(self, number: str) -> ClientFoundDTO | None:
        if not is_configured():
            raise LookupUnavailableError(message=UNAVAILABLE)
        company = len(number) == 11
        try:
            response = httpx.get(
                f"{URL}/{'sunat/ruc' if company else 'reniec/dni'}",
                params={"numero": number},
                headers={"Authorization": f"Bearer {settings.client_lookup_token.get_secret_value().strip()}"},
                timeout=8,
            )
            if response.status_code in (400, 404, 422):
                return None
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError) as error:
            status = error.response.status_code if isinstance(error, httpx.HTTPStatusError) else type(error).__name__
            logger.warning("The customer registry did not answer: %s", status)
            raise LookupUnavailableError(message=UNAVAILABLE) from None
        if not isinstance(data, dict):
            return None
        if not company:
            return ClientFoundDTO(number=number, name=one_line(" ".join(
                str(data.get(k) or "") for k in ("first_name", "first_last_name", "second_last_name")
            )))
        address = ", ".join(
            part for part in (one_line(data.get(k)) for k in ("direccion", "distrito", "provincia")) if part and part != "-"
        )
        state, condition = one_line(data.get("estado")).upper(), one_line(data.get("condicion")).upper()
        bad = [s.lower() for s, good in ((state, "ACTIVO"), (condition, "HABIDO")) if s and s != good]
        return ClientFoundDTO(
            number=number, name=one_line(data.get("razon_social")), address=address[:250],
            warning=f"SUNAT marca este RUC como {' y '.join(bad)}." if bad else "",
        )
