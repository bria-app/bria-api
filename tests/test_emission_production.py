# ruff: noqa: F811  (pytest fixtures imported from test_audit_fixes are re-bound as arguments)
"""Real issuing: how it is switched on, what stays secret, credit notes and sending again.

SUNAT is always simulated. Nothing here can reach its real service.
"""
from __future__ import annotations

import io
import logging
import zipfile
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from cryptography import x509
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient
from lxml import etree
from pydantic import SecretStr
from signxml.verifier import SignatureConfiguration, XMLVerifier
from sqlalchemy import text, update
from sqlalchemy.orm import Session, sessionmaker

import app.main  # noqa: F401
from app.config import settings
from app.modules.companies.infrastructure.persistence.models import UserModel
from app.modules.emission.infrastructure.persistence.models import ElectronicDocumentModel, EmissionCredentialsModel
from app.modules.emission.infrastructure.persistence.repositories import SqlCredentialRepository
from app.modules.emission.infrastructure.retry import resend_pending
from app.modules.emission.infrastructure.sunat import beta, client as sunat, production
from tests.test_audit_fixes import API, _create_user, _register, client, db_factory  # noqa: F401
from tests.test_emission import FACTURA, _body, _cdr

RUC = "20123456786"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
SECRETS = {"certificate_password": "clave-cert", "sol_user": "facturas1", "sol_password": "clave&sol<1>", "password": "secret123"}
NO_TICKET = b"<S><status><content>El ticket no existe</content><statusCode>0127</statusCode></status></S>"


def _p12(ruc: str = RUC, days: int = 300, password: bytes = b"clave-cert") -> bytes:
    name = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, "TIENDA DE PRUEBA"), x509.NameAttribute(NameOID.ORGANIZATIONAL_UNIT_NAME, f"RUC {ruc}"),
    ])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(KEY.public_key()).serial_number(7)
        .not_valid_before(now - timedelta(days=400)).not_valid_after(now + timedelta(days=days)).sign(KEY, hashes.SHA256())
    )
    return pkcs12.serialize_key_and_certificates(b"c", KEY, cert, None, serialization.BestAvailableEncryption(password))


class FakeSunat:
    """Stands where the network is: records every call and answers what it is told."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.bill: bytes | None = _cdr("0")
        self.status = NO_TICKET

    def post(self, url: str, *, content: bytes, **_: Any) -> httpx.Response:
        self.calls.append((url, content.decode()))
        answer = self.status if b"getStatus" in content else self.bill
        if answer is None:
            raise httpx.ConnectTimeout("lento")
        return httpx.Response(200, content=answer, request=httpx.Request("POST", url))


@pytest.fixture()
def net(monkeypatch: pytest.MonkeyPatch) -> FakeSunat:
    fake = FakeSunat()
    monkeypatch.setattr(sunat.httpx, "post", fake.post)
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "emission_secret_key", SecretStr(Fernet.generate_key().decode()))
    return fake


def _shop(client: TestClient, suffix: str = "real", ruc: str = RUC) -> tuple[dict[str, str], str]:
    headers, company_id, _ = _register(client, suffix, ruc)
    return headers, f"{API}/companies/{company_id}/electronic-documents"


def _load(client: TestClient, headers: dict[str, str], url: str, p12: bytes | None = None, **changes: str) -> httpx.Response:
    _named(client, headers, url)
    _pin(client, headers, url)
    return client.put(
        f"{url}/activation/credentials", headers=headers, data={**SECRETS, **changes},
        files={"certificate": ("c.p12", p12 or _p12(), "application/x-pkcs12")},
    )


def _switch(client: TestClient, headers: dict[str, str], url: str, live: bool = True, **changes: Any) -> httpx.Response:
    return client.put(f"{url}/activation/live", headers=headers, json={"live": live, "password": "secret123", "ruc": RUC, **changes})


def _pin(client: TestClient, headers: dict[str, str], url: str, pin: str = "2580", password: str = "secret123") -> httpx.Response:
    return client.put(f"{url}/activation/pin", headers=headers, json={"pin": pin, "password": password})


def _named(client: TestClient, headers: dict[str, str], url: str, name: str = "MUÑOZ PEREZ ROSA", password: str = "secret123") -> httpx.Response:
    return client.put(f"{url}/activation/legal-name", headers=headers, json={"legal_name": name, "password": password})


def _live(client: TestClient) -> tuple[dict[str, str], str]:
    headers, url = _shop(client)
    assert _load(client, headers, url).status_code == 200
    res = _switch(client, headers, url)
    assert res.status_code == 200 and res.json()["live"] is True, res.text
    return headers, url


PIN = "2580"
REAL = {"environment": "produccion", "pin": PIN}


def test_from_test_mode_to_a_real_boleta_and_back(client: TestClient, net: FakeSunat) -> None:
    headers, url = _shop(client)
    assert client.post(url, headers=headers, json=_body()).json()["number"] == "BP01-1"
    loaded = _load(client, headers, url, sol_user=f"{RUC}facturas1").json()
    assert (loaded["configured"], loaded["live"], loaded["sol_user_hint"]) == (True, False, "FA…S1")
    assert client.get(f"{url}/setup", headers=headers).json()["environment"] == "beta"  # loading does not switch it on
    net.calls.clear()
    assert _switch(client, headers, url).json()["live"] is True
    assert len(net.calls) == 1 and "getStatus" in net.calls[0][1]  # checking the user issues nothing
    assert client.get(f"{url}/setup", headers=headers).json()["environment"] == "produccion"

    d = client.post(url, headers=headers, json=_body(**REAL)).json()
    assert (d["number"], d["environment"], d["status"]) == ("BR01-1", "produccion", "aceptado")
    sent_to, envelope = net.calls[-1]
    assert sent_to == production.URL and f"<wsse:Username>{RUC}FACTURAS1<" in envelope and "clave&amp;sol&lt;1&gt;" in envelope
    xml = client.get(f"{url}/{d['id']}/xml", headers=headers).content
    cert = etree.fromstring(xml).findtext(".//{http://www.w3.org/2000/09/xmldsig#}X509Certificate")
    XMLVerifier().verify(xml, x509_cert=cert, expect_config=SignatureConfiguration(location=".//"))

    assert _switch(client, headers, url, live=False).json()["live"] is False
    assert client.post(url, headers=headers, json=_body()).json()["number"] == "BP01-2"
    assert net.calls[-1][0] == beta.URL


def test_the_screen_and_the_account_must_agree(client: TestClient, net: FakeSunat) -> None:
    headers, url = _shop(client)
    assert client.post(url, headers=headers, json=_body(**REAL)).status_code == 409
    _load(client, headers, url)
    _switch(client, headers, url)
    net.calls.clear()
    assert client.post(url, headers=headers, json=_body()).status_code == 409
    assert net.calls == [] and client.get(url, headers=headers).json() == []


def test_secrets_are_never_shown_logged_or_stored_in_the_clear(
    client: TestClient, net: FakeSunat, db_factory: sessionmaker[Session], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        headers, url = _live(client)
        net.bill = None
        client.post(url, headers=headers, json=_body(**REAL))
        shown = client.get(f"{url}/activation", headers=headers).text + client.get(f"{url}/setup", headers=headers).text
    with db_factory() as db:
        row = db.query(EmissionCredentialsModel).one()
        kept = repr({c.name: getattr(row, c.name) for c in row.__table__.columns})
        read = SqlCredentialRepository(db).credentials(row.company_id)
    assert read is not None and read.sol_password == SECRETS["sol_password"]
    for text in (shown, kept, caplog.text, repr(read)):
        assert not any(s in text for s in ("clave&sol", "clave-cert", "PRIVATE KEY", "secret123"))
        assert "facturas1" not in text.lower() or text == repr(read)


def test_a_copied_row_or_another_key_is_useless(
    client: TestClient, net: FakeSunat, db_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    headers, url = _live(client)
    with db_factory() as db:
        sealed = db.query(EmissionCredentialsModel).one().sealed
        thief = uuid4()
        db.add(EmissionCredentialsModel(
            company_id=thief, sealed=sealed, certificate_name="", certificate_expires_at=datetime.now(timezone.utc), sol_user_hint="", live=True,
        ))
        db.commit()
        assert SqlCredentialRepository(db).credentials(thief) is None
    monkeypatch.setattr(settings, "emission_secret_key", SecretStr(Fernet.generate_key().decode()))
    net.calls.clear()
    assert client.post(url, headers=headers, json=_body(**REAL)).status_code == 409
    assert net.calls == [] and client.get(url, headers=headers).json() == []


@pytest.mark.parametrize(("p12", "changes", "message"), [
    (b"no soy un certificado", {}, "No se pudo abrir"), (None, {"certificate_password": "otra"}, "No se pudo abrir"),
    (_p12(ruc="20100070970"), {}, "no es del RUC"), (_p12(days=-1), {}, "vencido"), (b"x" * 200_000, {}, "muy grande"),
    (None, {"sol_user": "con espacio"}, "usuario secundario"), (None, {"password": "mala"}, "contraseña"),
])
def test_bad_credentials_are_explained(client: TestClient, net: FakeSunat, p12: bytes | None, changes: dict[str, str], message: str) -> None:
    headers, url = _shop(client)
    res = _load(client, headers, url, p12, **changes)
    assert res.status_code == 422 and message in res.json()["message"], res.text
    assert client.get(f"{url}/activation", headers=headers).json()["configured"] is False


def test_switching_on_needs_everything(client: TestClient, net: FakeSunat, monkeypatch: pytest.MonkeyPatch) -> None:
    headers, url = _shop(client)
    assert _switch(client, headers, url).status_code == 409  # nothing loaded
    _load(client, headers, url)
    assert _switch(client, headers, url, ruc="").status_code == 422
    assert _switch(client, headers, url, password="mala").status_code == 422
    for code, word in (("0102", "no aceptó"), ("0111", "permiso"), ("0112", "secundario")):
        net.status = f"<S><faultcode>Client.{code}</faultcode><faultstring>x</faultstring></S>".encode()
        res = _switch(client, headers, url)
        assert res.status_code == 409 and word in res.json()["message"]
    net.status = b"<html>mantenimiento</html>"
    assert _switch(client, headers, url).status_code == 409
    assert client.get(f"{url}/activation", headers=headers).json()["live"] is False
    # A copy of bria on a laptop never issues for real, whatever its database says.
    net.status = NO_TICKET
    monkeypatch.setattr(settings, "app_env", "development")
    net.calls.clear()
    assert _switch(client, headers, url).status_code == 409 and _load(client, headers, url).status_code == 409
    assert net.calls == []


def test_only_the_owner_reaches_the_activation(client: TestClient, net: FakeSunat, db_factory: sessionmaker[Session]) -> None:
    headers, url = _live(client)
    company_id = url.split("/")[-2]
    other, _ = _shop(client, "otra", "20100070970")
    _, user = _create_user(client, headers, company_id, "ana", "seller")
    for role in ("seller", "viewer", "analyst", "admin"):
        with db_factory() as db:
            db.execute(update(UserModel).where(UserModel.username == "ana").values(role=role))
            db.commit()
        for res in (client.get(f"{url}/activation", headers=user), _switch(client, user, url, live=False), _load(client, user, url)):
            assert res.status_code == 403, role
    assert client.get(f"{url}/activation", headers=other).status_code == 403
    assert client.get(f"{url}/activation").status_code == 401
    assert client.post(f"{url}/activation/delete", headers=headers, json={"password": "secret123"}).json()["configured"] is False
    assert client.get(f"{url}/setup", headers=headers).json()["environment"] == "beta"


def test_an_expired_certificate_stops_instead_of_going_back_to_test(
    client: TestClient, net: FakeSunat, db_factory: sessionmaker[Session]
) -> None:
    headers, url = _live(client)
    with db_factory() as db:
        db.execute(update(EmissionCredentialsModel).values(certificate_expires_at=datetime.now(timezone.utc)))
        db.commit()
    setup = client.get(f"{url}/setup", headers=headers).json()
    assert setup["environment"] == "produccion" and "venció" in setup["problem"]
    assert client.post(url, headers=headers, json=_body(**REAL)).status_code in (400, 422)


@pytest.mark.parametrize(("extra", "series", "code"), [({}, "BC01-1", "03"), (FACTURA, "FC01-1", "01")])
def test_a_credit_note_undoes_the_whole_comprobante_once(
    client: TestClient, net: FakeSunat, extra: dict[str, Any], series: str, code: str
) -> None:
    headers, url = _live(client)
    d = client.post(url, headers=headers, json=_body(**REAL, **extra)).json()
    assert d["can_cancel"] is True
    body = {"request_id": str(uuid4()), "reason": "06", "pin": PIN}
    note = client.post(f"{url}/{d['id']}/cancel", headers=headers, json=body).json()
    assert (note["number"], note["corrects_number"], note["total"], note["status"]) == (series, d["number"], d["total"], "aceptado")
    assert client.post(f"{url}/{d['id']}/cancel", headers=headers, json=body).json()["id"] == note["id"]  # double tap
    again = client.post(f"{url}/{d['id']}/cancel", headers=headers, json={"request_id": str(uuid4()), "pin": PIN})
    assert series in again.json()["message"]
    assert client.post(f"{url}/{note['id']}/cancel", headers=headers, json={"request_id": str(uuid4()), "pin": PIN}).status_code in (400, 422)
    listed = {x["number"]: x for x in client.get(url, headers=headers).json()}
    assert (listed[d["number"]]["cancelled_by"], listed[d["number"]]["can_cancel"]) == (series, False)

    root = etree.fromstring(client.get(f"{url}/{note['id']}/xml", headers=headers).content)
    assert etree.QName(root).localname == "CreditNote"
    assert root.findtext(".//{*}DiscrepancyResponse/{*}ResponseCode") == "06"
    assert root.findtext(".//{*}InvoiceDocumentReference/{*}ID") == d["number"]
    assert root.findtext(".//{*}InvoiceDocumentReference/{*}DocumentTypeCode") == code
    assert root.findtext(".//{*}LegalMonetaryTotal/{*}PayableAmount") == d["total"]
    assert client.get(f"{url}/{note['id']}/pdf", headers=headers).content.startswith(b"%PDF")


def test_a_rejected_note_undoes_nothing_and_a_pending_document_cannot_be_undone(client: TestClient, net: FakeSunat) -> None:
    headers, url = _live(client)
    d = client.post(url, headers=headers, json=_body(**REAL)).json()
    net.bill = _cdr("2335")
    assert client.post(f"{url}/{d['id']}/cancel", headers=headers, json={"request_id": str(uuid4()), "pin": PIN}).json()["status"] == "rechazado"
    assert next(x for x in client.get(url, headers=headers).json() if x["id"] == d["id"])["can_cancel"] is True
    net.bill = None
    pending = client.post(url, headers=headers, json=_body(**REAL)).json()
    assert client.post(f"{url}/{pending['id']}/cancel", headers=headers, json={"request_id": str(uuid4()), "pin": PIN}).status_code in (400, 422)


def test_pending_real_ones_are_sent_again_by_themselves(
    client: TestClient, net: FakeSunat, db_factory: sessionmaker[Session]
) -> None:
    headers, url = _shop(client)
    net.bill = None
    client.post(url, headers=headers, json=_body())  # a test one: nobody needs it sent
    _load(client, headers, url)
    _switch(client, headers, url)
    ids = [client.post(url, headers=headers, json=_body(**REAL)).json()["id"] for _ in range(4)]
    net.bill = _cdr("0")
    assert resend_pending(db_factory) == 0  # just issued: its own answer may still arrive
    now = datetime.now(timezone.utc)
    with db_factory() as db:
        for document_id, changes in zip(ids, (
            {"issued_at": now - timedelta(hours=1)}, {"issued_at": now - timedelta(days=2)}, {"issued_at": now - timedelta(days=8)},
            {"issued_at": now - timedelta(hours=1), "sunat_code": sunat.ALREADY_REGISTERED},
        )):
            db.execute(update(ElectronicDocumentModel).where(ElectronicDocumentModel.id == UUID(document_id)).values(**changes))
        db.commit()
    _switch(client, headers, url, live=False)  # what was issued for real still has to arrive
    net.calls.clear()
    assert resend_pending(db_factory) == 2
    assert [u for u, _ in net.calls] == [production.URL] * 2
    assert resend_pending(db_factory) == 0


def test_backup_of_a_month(client: TestClient, net: FakeSunat) -> None:
    headers, url = _live(client)
    client.post(url, headers=headers, json=_body(**REAL))
    today = datetime.now(timezone(timedelta(hours=-5)))
    res = client.get(f"{url}/backup", headers=headers, params={"year": today.year, "month": today.month})
    with zipfile.ZipFile(io.BytesIO(res.content)) as z:
        assert sorted(z.namelist()) == [f"reales/{RUC}-03-BR01-1.xml", f"reales/R-{RUC}-03-BR01-1.xml"]
    assert client.get(f"{url}/backup", headers=headers, params={"year": 2025, "month": 12}).status_code == 200


TAKEN = b"<S><Fault><faultcode>soap-env:Client.1033</faultcode><faultstring>El comprobante fue registrado previamente</faultstring></Fault></S>"


def _number(client: TestClient, headers: dict[str, str], url: str, last: int, **changes: Any) -> httpx.Response:
    return client.put(f"{url}/activation/numbering", headers=headers, json={"series": "BR01", "last": last, "password": "secret123", **changes})


def test_numbers_never_go_back_even_if_comprobantes_disappear(
    client: TestClient, net: FakeSunat, db_factory: sessionmaker[Session]
) -> None:
    headers, url = _live(client)
    assert [client.post(url, headers=headers, json=_body(**REAL)).json()["number"] for _ in range(2)] == ["BR01-1", "BR01-2"]
    with db_factory() as session:
        session.query(ElectronicDocumentModel).delete()
        session.commit()
    assert client.post(url, headers=headers, json=_body(**REAL)).json()["number"] == "BR01-3"
    assert _number(client, headers, url, 1).json()["numbering"][0]["next"] == 4  # never lowered
    assert _number(client, headers, url, 40).json()["numbering"][0] == {"series": "BR01", "name": "Boletas", "next": 41}
    assert client.post(url, headers=headers, json=_body(**REAL)).json()["number"] == "BR01-41"


def test_a_number_sunat_already_had_stops_everything_until_the_owner_checks(client: TestClient, net: FakeSunat) -> None:
    headers, url = _live(client)
    net.bill = TAKEN
    assert client.post(url, headers=headers, json=_body(**REAL)).json()["status"] == "pendiente"
    net.bill = _cdr("0")
    sent = len(net.calls)
    res = client.post(url, headers=headers, json=_body(**REAL))
    assert res.status_code >= 400 and "BR01-1" in res.json()["message"] and len(net.calls) == sent
    assert "BR01-1" in client.get(f"{url}/setup", headers=headers).json()["problem"]
    assert client.get(f"{url}/activation", headers=headers).json()["clash"] == "BR01-1"

    assert _number(client, headers, url, 0).status_code == 422
    assert _number(client, headers, url, 7, password="otra").status_code == 422
    assert _number(client, headers, url, 7, series="B001").status_code == 422
    assert _number(client, headers, url, 7).json()["clash"] == ""
    assert client.post(url, headers=headers, json=_body(**REAL)).json()["number"] == "BR01-8"


NAMES = {"cac": "urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2", "cbc": "urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2"}


def test_the_issuer_goes_by_the_name_sunat_has(client: TestClient, net: FakeSunat, db_factory: sessionmaker[Session]) -> None:
    headers, url = _shop(client)
    shop = client.get(f"{url}/activation", headers=headers).json()["shop_name"]

    def issuer(document: dict[str, Any]) -> tuple[str | None, str | None]:
        party = etree.fromstring(client.get(f"{url}/{document['id']}/xml", headers=headers).content).find(".//cac:AccountingSupplierParty/cac:Party", NAMES)
        assert party is not None
        return party.findtext("cac:PartyLegalEntity/cbc:RegistrationName", None, NAMES), party.findtext("cac:PartyName/cbc:Name", None, NAMES)

    before = client.post(url, headers=headers, json=_body()).json()
    assert issuer(before) == (shop, None)
    _load(client, headers, url)
    assert _named(client, headers, url, password="mala").status_code == 422 and _named(client, headers, url, name=" \n ").status_code == 422
    with db_factory() as db:
        db.execute(text("UPDATE companies SET legal_name = ''"))
        db.commit()
    res = _switch(client, headers, url)
    assert res.status_code == 409 and "figura en SUNAT" in res.json()["message"]
    state = _named(client, headers, url, name="  MUÑOZ &  PEREZ\nROSA ").json()
    assert (state["legal_name"], state["shop_name"]) == ("MUÑOZ & PEREZ ROSA", shop)
    assert _switch(client, headers, url).status_code == 200
    real = client.post(url, headers=headers, json=_body(**REAL)).json()
    assert issuer(real) == ("MUÑOZ & PEREZ ROSA", shop)
    assert issuer(before) == (shop, None)  # what was issued does not change
    assert client.get(f"{url}/{real['id']}/pdf", headers=headers).status_code == 200
    _named(client, headers, url, name=shop.upper())
    assert issuer(client.post(url, headers=headers, json=_body(request_id=str(uuid4()), **REAL)).json()) == (shop.upper(), None)
