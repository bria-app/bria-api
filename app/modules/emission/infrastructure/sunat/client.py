"""What SUNAT's test and real services have in common: signature, SOAP envelope and answers."""
from __future__ import annotations

import base64
import io
import logging
import re
import zipfile
from xml.sax.saxutils import escape

import httpx
from lxml import etree
from signxml.algorithms import (
    CanonicalizationMethod,
    DigestAlgorithm,
    SignatureConstructionMethod,
    SignatureMethod,
)
from signxml.signer import XMLSigner

from app.modules.emission.domain.entities import ElectronicDocument
from app.modules.emission.domain.enums import EmissionStatus
from app.modules.emission.domain.ports import SunatAnswer
from app.modules.emission.infrastructure.sunat.ubl import build_xml

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = 25
NO_ANSWER = "SUNAT no respondió. El comprobante está guardado: vuelve a enviarlo en unos minutos."
#: «Already registered»: it did arrive earlier, so it must be looked up and not issued again.
ALREADY_REGISTERED = "1033"
_BAD_USER = "SUNAT no aceptó el usuario secundario o su clave. Revísalos en Activar emisión real."
#: Trouble with the SOL user. The comprobante is fine and is sent again once it is solved.
ACCESS = {
    "0101": _BAD_USER, "0102": _BAD_USER, "0103": _BAD_USER, "0104": _BAD_USER,
    "0105": "El usuario secundario no está activo en SUNAT.", "0106": "El usuario secundario no es válido en SUNAT.",
    "0111": "El usuario secundario no tiene permiso para enviar comprobantes. Dáselo en SUNAT.",
    "0112": "El usuario debe ser secundario. No uses la clave SOL principal.",
}


def _parser() -> etree.XMLParser:
    return etree.XMLParser(resolve_entities=False, no_network=True)


def _pending(code: str = "", message: str = NO_ANSWER) -> SunatAnswer:
    return SunatAnswer(EmissionStatus.PENDIENTE, code, message)


def read_answer(content: bytes) -> SunatAnswer:
    """Turns SUNAT's SOAP response into an answer. Anything unclear stays pending."""
    try:
        body = etree.fromstring(content, _parser())
        packed = body.findtext(".//{*}applicationResponse")
        if packed:
            with zipfile.ZipFile(io.BytesIO(base64.b64decode(packed))) as z:
                cdr = z.read(next(n for n in z.namelist() if n.lower().endswith(".xml")))
            answer = etree.fromstring(cdr, _parser())
            code = (answer.findtext(".//{*}ResponseCode") or "").strip()
            message = (answer.findtext(".//{*}Description") or "").strip()
            if not code.isdigit():
                return _pending()
            # 0 = accepted; 4000 and up are observations on an accepted comprobante.
            accepted = int(code) == 0 or int(code) >= 4000
            return SunatAnswer(EmissionStatus.ACEPTADO if accepted else EmissionStatus.RECHAZADO, code, message, cdr)
        fault = " ".join(
            t.strip() for tag in ("faultcode", "faultstring", "message") for t in [body.findtext(f".//{{*}}{tag}") or ""]
        )
    except (etree.XMLSyntaxError, zipfile.BadZipFile, ValueError, StopIteration):
        return _pending()
    match = re.search(r"\b(\d{4})\b", fault)
    if match is None:
        return _pending()
    code, message = match.group(1), re.sub(r"\s+", " ", fault).strip()
    if code == ALREADY_REGISTERED:
        return _pending(code, "SUNAT indica que este número ya fue registrado. Revísalo en SUNAT antes de emitir otro.")
    if int(code) < 200:  # 0100-0199: SUNAT's own trouble (service down, access), not the comprobante
        return _pending(code, ACCESS.get(code, NO_ANSWER))
    return SunatAnswer(EmissionStatus.RECHAZADO, code, message)


def sign(document: ElectronicDocument, key_pem: bytes, certificate_pem: str) -> tuple[bytes, str]:
    signed = XMLSigner(
        method=SignatureConstructionMethod.enveloped, signature_algorithm=SignatureMethod.RSA_SHA256,
        digest_algorithm=DigestAlgorithm.SHA256,
        c14n_algorithm=CanonicalizationMethod.CANONICAL_XML_1_0,
    ).sign(etree.fromstring(build_xml(document).encode(), _parser()), key=key_pem, cert=certificate_pem)
    digest = signed.findtext(".//{http://www.w3.org/2000/09/xmldsig#}DigestValue") or ""
    return etree.tostring(signed, xml_declaration=True, encoding="UTF-8"), digest


def _call(url: str, user: str, password: str, operation: str, body: str) -> bytes:
    """Raises httpx.HTTPError. Neither the envelope nor the credentials are ever logged."""
    envelope = (
        '<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/" '
        'xmlns:ser="http://service.sunat.gob.pe" xmlns:wsse="http://docs.oasis-open.org/wss/2004/01/'
        'oasis-200401-wss-wssecurity-secext-1.0.xsd"><soapenv:Header><wsse:Security><wsse:UsernameToken>'
        f"<wsse:Username>{escape(user)}</wsse:Username><wsse:Password>{escape(password)}</wsse:Password>"
        f"</wsse:UsernameToken></wsse:Security></soapenv:Header><soapenv:Body><ser:{operation}>{body}"
        f"</ser:{operation}></soapenv:Body></soapenv:Envelope>"
    )
    return httpx.post(
        url, content=envelope.encode(), timeout=TIMEOUT_SECONDS,
        headers={"Content-Type": "text/xml; charset=utf-8", "SOAPAction": f"urn:{operation}"},
    ).content


def send(document: ElectronicDocument, url: str, user: str, password: str) -> SunatAnswer:
    name = document.file_name
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(f"{name}.xml", document.xml)
    content = base64.b64encode(packed.getvalue()).decode()
    try:
        answer = _call(
            url, user, password, "sendBill", f"<fileName>{name}.zip</fileName><contentFile>{content}</contentFile>"
        )
    except httpx.HTTPError as error:
        logger.warning("SUNAT did not answer for %s: %s", document.number, type(error).__name__)
        return _pending()
    return read_answer(answer)


def access_problem(url: str, user: str, password: str) -> str | None:
    """Asks about a ticket that does not exist: it tells whether SUNAT lets this user in, and
    issues nothing. None when it does."""
    try:
        body = etree.fromstring(_call(url, user, password, "getStatus", "<ticket>0</ticket>"), _parser())
    except (httpx.HTTPError, etree.XMLSyntaxError, ValueError):
        return "SUNAT no respondió como se esperaba. Inténtalo de nuevo en unos minutos."
    text = " ".join(str(t) for t in body.itertext())
    code = re.search(r"\b(0\d{3})\b", text)
    if code and code.group(1) in ACCESS:
        return ACCESS[code.group(1)]
    # An unknown ticket is only reported to somebody who was let in.
    if (code and code.group(1) == "0127") or "ticket" in text.lower():
        return None
    return f"SUNAT no confirmó el acceso{f' (código {code.group(1)})' if code else ''}. Inténtalo más tarde."
