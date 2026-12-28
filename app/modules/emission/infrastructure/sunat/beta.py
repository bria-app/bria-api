"""SUNAT's BETA service: signs with a throwaway certificate and sends with public test credentials.

The address and credentials are the ones SUNAT publishes for testing
(https://orientacion.sunat.gob.pe/12-pautas-servicio-beta) and are fixed here on purpose: no
setting can point this adapter at production.
"""
from __future__ import annotations

import base64
import io
import logging
import re
import zipfile
from datetime import datetime, timedelta, timezone

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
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

URL = "https://e-beta.sunat.gob.pe/ol-ti-itcpfegem-beta/billService"
TEST_USER = "MODDATOS"
TIMEOUT_SECONDS = 25
NO_ANSWER = "SUNAT no respondió. El comprobante está guardado: vuelve a enviarlo en unos minutos."
#: «Already registered»: it did arrive earlier, so it must be looked up and not issued again.
ALREADY_REGISTERED = "1033"


def _parser() -> etree.XMLParser:
    return etree.XMLParser(resolve_entities=False, no_network=True)


def _test_certificate(ruc: str) -> tuple[bytes, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, "CERTIFICADO DE PRUEBA SIN VALOR"),
        x509.NameAttribute(NameOID.ORGANIZATIONAL_UNIT_NAME, ruc),
        x509.NameAttribute(NameOID.COUNTRY_NAME, "PE"),
    ])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=30)).sign(key, hashes.SHA256())
    )
    return (
        key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ),
        cert.public_bytes(serialization.Encoding.PEM).decode(),
    )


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
        return _pending(code)
    return SunatAnswer(EmissionStatus.RECHAZADO, code, message)


class SunatBetaGateway:
    def sign(self, document: ElectronicDocument) -> tuple[bytes, str]:
        key, cert = _test_certificate(document.issuer.ruc)
        signed = XMLSigner(
            method=SignatureConstructionMethod.enveloped, signature_algorithm=SignatureMethod.RSA_SHA256,
            digest_algorithm=DigestAlgorithm.SHA256,
            c14n_algorithm=CanonicalizationMethod.CANONICAL_XML_1_0,
        ).sign(etree.fromstring(build_xml(document).encode(), _parser()), key=key, cert=cert)
        digest = signed.findtext(".//{http://www.w3.org/2000/09/xmldsig#}DigestValue") or ""
        return etree.tostring(signed, xml_declaration=True, encoding="UTF-8"), digest

    def send(self, document: ElectronicDocument) -> SunatAnswer:
        name = document.file_name
        packed = io.BytesIO()
        with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr(f"{name}.xml", document.xml)
        envelope = (
            '<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/" '
            'xmlns:ser="http://service.sunat.gob.pe" xmlns:wsse="http://docs.oasis-open.org/wss/2004/01/'
            'oasis-200401-wss-wssecurity-secext-1.0.xsd"><soapenv:Header><wsse:Security><wsse:UsernameToken>'
            f"<wsse:Username>{document.issuer.ruc}{TEST_USER}</wsse:Username><wsse:Password>{TEST_USER}</wsse:Password>"
            "</wsse:UsernameToken></wsse:Security></soapenv:Header><soapenv:Body><ser:sendBill>"
            f"<fileName>{name}.zip</fileName><contentFile>{base64.b64encode(packed.getvalue()).decode()}</contentFile>"
            "</ser:sendBill></soapenv:Body></soapenv:Envelope>"
        )
        try:
            response = httpx.post(
                URL, content=envelope.encode(), timeout=TIMEOUT_SECONDS,
                headers={"Content-Type": "text/xml; charset=utf-8", "SOAPAction": "urn:sendBill"},
            )
        except httpx.HTTPError as error:
            logger.warning("SUNAT BETA did not answer for %s: %r", document.number, error)
            return _pending()
        return read_answer(response.content)
