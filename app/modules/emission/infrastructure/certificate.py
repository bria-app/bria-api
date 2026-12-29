"""Reads the .p12/.pfx file of a digital certificate and checks it can sign for this company."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID

from app.shared.domain.errors import ValidationError


@dataclass(frozen=True)
class Certificate:
    key_pem: str = field(repr=False)
    pem: str = field(repr=False)
    name: str = ""
    expires_at: datetime = datetime.min


def read_certificate(content: bytes, password: str, ruc: str) -> Certificate:
    try:
        key, cert, _ = pkcs12.load_key_and_certificates(content, password.encode())
    except ValueError:
        raise ValidationError(message="No se pudo abrir el certificado. Revisa que sea el archivo .p12 o .pfx y su clave.") from None
    if cert is None or not isinstance(key, rsa.RSAPrivateKey):
        raise ValidationError(message="Ese archivo no trae la llave para firmar. Descarga el certificado completo (.p12 o .pfx).")
    now = datetime.now(timezone.utc)
    if cert.not_valid_after_utc <= now or cert.not_valid_before_utc > now:
        raise ValidationError(message="El certificado está vencido o todavía no es válido.")
    if ruc not in re.findall(r"\d+", cert.subject.rfc4514_string()):
        raise ValidationError(message=f"El certificado no es del RUC {ruc} de esta tienda.")
    names = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    return Certificate(
        key_pem=key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ).decode(),
        pem=cert.public_bytes(serialization.Encoding.PEM).decode(),
        name=str(names[0].value)[:200] if names else ruc, expires_at=cert.not_valid_after_utc,
    )
