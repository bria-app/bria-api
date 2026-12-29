"""SUNAT's BETA service: signs with a throwaway certificate and sends with public test credentials.

The address and credentials are the ones SUNAT publishes for testing
(https://orientacion.sunat.gob.pe/12-pautas-servicio-beta) and are fixed here on purpose: no
setting can point this adapter at production.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from app.modules.emission.domain.entities import ElectronicDocument
from app.modules.emission.domain.ports import SunatAnswer
from app.modules.emission.infrastructure.sunat import client

URL = "https://e-beta.sunat.gob.pe/ol-ti-itcpfegem-beta/billService"
TEST_USER = "MODDATOS"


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


class SunatBetaGateway:
    def sign(self, document: ElectronicDocument) -> tuple[bytes, str]:
        return client.sign(document, *_test_certificate(document.issuer.ruc))

    def send(self, document: ElectronicDocument) -> SunatAnswer:
        return client.send(document, URL, f"{document.issuer.ruc}{TEST_USER}", TEST_USER)
