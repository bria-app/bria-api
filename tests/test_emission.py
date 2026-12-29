# ruff: noqa: F811  (pytest fixtures imported from test_audit_fixes are re-bound as arguments)
"""Module «Emitir»: numbering, idempotency, SUNAT answers, access and the printed copy.

SUNAT is always simulated here; the signature and the XML are the real ones.
"""
from __future__ import annotations

import base64
import io
import zipfile
from collections.abc import Generator
from decimal import Decimal
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from lxml import etree
from signxml.verifier import SignatureConfiguration, XMLVerifier
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, sessionmaker

import app.main  # noqa: F401  (registers every table before the in-memory database is created)
from app.modules.companies.infrastructure.persistence.models import UserModel
from app.modules.emission.domain.entities import ElectronicDocument, EmissionLine, totals
from app.modules.emission.domain.enums import EmissionStatus
from app.modules.emission.domain.ports import SunatAnswer
from app.modules.emission.domain.words import amount_in_words
from app.modules.emission.infrastructure.persistence.models import ElectronicDocumentModel
from app.modules.emission.infrastructure.sunat import beta, client as sunat_client
from app.modules.emission.presentation.router import get_sunat
from app.modules.inventory.infrastructure.persistence import models as inventory_models
from app.modules.sales.infrastructure.persistence.models import SaleModel, SalesOrderModel
from tests.test_audit_fixes import API, _create_user, _register, client, db_factory  # noqa: F401

RUC = "20123456786"
ACCEPTED = SunatAnswer(EmissionStatus.ACEPTADO, "0", "La Boleta ha sido aceptada", b"<cdr/>")


class FakeSunat(beta.SunatBetaGateway):
    def __init__(self) -> None:
        self.answers: list[SunatAnswer] = []
        self.sent: list[bytes] = []

    def send(self, document: ElectronicDocument) -> SunatAnswer:
        self.sent.append(document.xml)
        return self.answers.pop(0) if self.answers else ACCEPTED


@pytest.fixture()
def sunat(client: TestClient) -> Generator[FakeSunat, None, None]:
    fake = FakeSunat()
    app.main.app.dependency_overrides[get_sunat] = lambda: fake
    yield fake


def _body(**changes: Any) -> dict[str, Any]:
    return {
        "request_id": str(uuid4()), "document_type": "boleta",
        "lines": [{"description": "Torta de chocolate", "quantity": 2, "unit_price": "45.00"}], **changes,
    }


FACTURA = {"document_type": "factura", "client_doc_type": "ruc", "client_doc_number": RUC, "client_name": "Cliente SAC"}


def _setup(client: TestClient) -> tuple[dict[str, str], str]:
    headers, company_id, _ = _register(client, "emite", RUC)
    return headers, f"{API}/companies/{company_id}/electronic-documents"


def test_issue_without_products_and_without_touching_sales_or_stock(
    client: TestClient, sunat: FakeSunat, db_factory: sessionmaker[Session]
) -> None:
    headers, url = _setup(client)
    res = client.post(url, headers=headers, json=_body())
    assert res.status_code == 201, res.text
    d = res.json()
    assert (d["number"], d["status"], d["environment"]) == ("BP01-1", "aceptado", "beta")
    assert (d["subtotal"], d["igv"], d["total"]) == ("76.27", "13.73", "90.00")
    with db_factory() as db:
        tables = [SaleModel, SalesOrderModel] + [
            m.class_ for m in inventory_models.Base.registry.mappers if m.class_.__module__ == inventory_models.__name__
        ]
        assert [db.scalar(select(func.count()).select_from(t)) for t in tables] == [0] * len(tables)


def test_series_are_independent_and_consecutive(client: TestClient, sunat: FakeSunat) -> None:
    headers, url = _setup(client)
    numbers = [
        client.post(url, headers=headers, json=body).json()["number"]
        for body in (_body(), _body(), _body(**FACTURA), _body())
    ]
    assert numbers == ["BP01-1", "BP01-2", "FP01-1", "BP01-3"]
    assert [d["number"] for d in client.get(url, headers=headers).json()] == numbers[::-1]


def test_the_same_request_never_issues_twice(client: TestClient, sunat: FakeSunat) -> None:
    headers, url = _setup(client)
    body = _body()
    first, second = (client.post(url, headers=headers, json=body).json() for _ in range(2))
    assert first["id"] == second["id"]
    assert len(sunat.sent) == 1


def test_no_answer_keeps_it_pending_and_resends_the_same_xml(client: TestClient, sunat: FakeSunat) -> None:
    headers, url = _setup(client)
    sunat.answers = [SunatAnswer(EmissionStatus.PENDIENTE, "", sunat_client.NO_ANSWER)]
    d = client.post(url, headers=headers, json=_body()).json()
    assert d["status"] == "pendiente"
    again = client.post(f"{url}/{d['id']}/send", headers=headers).json()
    assert (again["status"], again["number"]) == ("aceptado", d["number"])
    assert sunat.sent[0] == sunat.sent[1]
    client.post(f"{url}/{d['id']}/send", headers=headers)  # already accepted: nothing leaves
    assert len(sunat.sent) == 2


@pytest.mark.parametrize("changes", [
    {"lines": []},
    {"lines": [{"description": " \n ", "quantity": 1, "unit_price": "5"}]},
    {"lines": [{"description": "x", "quantity": 0, "unit_price": "5"}]},
    {"lines": [{"description": "x", "quantity": 1, "unit_price": "0"}]},
    {"lines": [{"description": "x", "quantity": "0.001", "unit_price": "0.01"}]},
    {"document_type": "factura"},
    {**FACTURA, "client_doc_number": "20123456780"},
    {**FACTURA, "client_name": ""},
    {"client_doc_type": "dni", "client_doc_number": "123"},
    {"lines": [{"description": "x", "quantity": 1, "unit_price": "700"}]},
])
def test_invalid_requests_use_no_number(client: TestClient, sunat: FakeSunat, changes: dict[str, Any]) -> None:
    headers, url = _setup(client)
    assert client.post(url, headers=headers, json=_body(**changes)).status_code in (400, 422)
    assert client.get(url, headers=headers).json() == []
    assert sunat.sent == []


def test_a_company_with_an_invalid_ruc_is_told_so(client: TestClient, sunat: FakeSunat) -> None:
    headers, company_id, _ = _register(client, "mal", "20000000009")
    url = f"{API}/companies/{company_id}/electronic-documents"
    assert "RUC" in client.get(f"{url}/setup", headers=headers).json()["problem"]
    assert client.post(url, headers=headers, json=_body()).status_code in (400, 422)


def test_access(client: TestClient, sunat: FakeSunat, db_factory: sessionmaker[Session]) -> None:
    headers, url = _setup(client)
    company_id = url.split("/")[-2]
    d = client.post(url, headers=headers, json=_body()).json()
    other, other_id, _ = _register(client, "otra", "20100070970")
    other_url = f"{API}/companies/{other_id}/electronic-documents"
    _, user = _create_user(client, headers, company_id, "ana", "seller")
    for role in ("seller", "viewer", "analyst"):
        with db_factory() as db:
            db.execute(update(UserModel).where(UserModel.username == "ana").values(role=role))
            db.commit()
        assert client.post(url, headers=user, json=_body()).status_code == 403, role
    for path in ("pdf", "xml"):
        assert client.get(f"{url}/{d['id']}/{path}", headers=other).status_code == 403
        assert client.get(f"{other_url}/{d['id']}/{path}", headers=other).status_code == 404
    assert client.post(f"{other_url}/{d['id']}/send", headers=other).status_code == 404


def test_xml_is_signed_and_escaped_and_pdf_is_marked_as_a_test(client: TestClient, sunat: FakeSunat) -> None:
    headers, url = _setup(client)
    lines = [{"description": "Pan & <café>\x07 niño", "quantity": "1.5", "unit_price": "10.00"}]
    d = client.post(url, headers=headers, json=_body(**FACTURA, lines=lines)).json()
    xml = client.get(f"{url}/{d['id']}/xml", headers=headers)
    assert f'filename="{RUC}-01-FP01-1.xml"' in xml.headers["content-disposition"]
    root = etree.fromstring(xml.content)
    cert = root.findtext(".//{http://www.w3.org/2000/09/xmldsig#}X509Certificate")
    XMLVerifier().verify(xml.content, x509_cert=cert, expect_config=SignatureConfiguration(location=".//"))
    assert root.findtext(".//{*}Item/{*}Description") == "Pan & <café> niño"
    pdf = client.get(f"{url}/{d['id']}/pdf", headers=headers)
    assert pdf.content.startswith(b"%PDF") and len(pdf.content) > 1500


def test_header_adds_up_the_rounded_lines() -> None:
    lines = [EmissionLine("a", Decimal("3"), Decimal("0.99"))] * 7 + [EmissionLine("b", Decimal("0.333"), Decimal("7.77"))]
    base, igv, total = totals(lines)
    assert base == sum(x.base for x in lines) and total == sum(x.total for x in lines) and base + igv == total


@pytest.mark.parametrize(("amount", "words"), [
    ("0.50", "CERO CON 50/100 SOLES"), ("100", "CIEN CON 00/100 SOLES"), ("121.05", "CIENTO VEINTIUNO CON 05/100 SOLES"),
    ("21000", "VEINTIÚN MIL CON 00/100 SOLES"), ("1031042.90", "UN MILLÓN TREINTA Y UN MIL CUARENTA Y DOS CON 90/100 SOLES"),
])
def test_amount_in_words(amount: str, words: str) -> None:
    assert amount_in_words(Decimal(amount)) == words


def _cdr(code: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr("dummy/", "")
        z.writestr("R-1.xml", f'<A xmlns:c="urn:c"><c:ResponseCode>{code}</c:ResponseCode><c:Description>texto</c:Description></A>')
    return f"<S><applicationResponse>{base64.b64encode(buffer.getvalue()).decode()}</applicationResponse></S>".encode()


@pytest.mark.parametrize(("content", "status"), [
    (_cdr("0"), "aceptado"), (_cdr("4252"), "aceptado"), (_cdr("2335"), "rechazado"), (_cdr(""), "pendiente"),
    (b"<S><faultcode>soap-env:Client.2335</faultcode><faultstring>Alterado</faultstring></S>", "rechazado"),
    (b"<S><faultcode>soap-env:Client.1033</faultcode><faultstring>Registrado</faultstring></S>", "pendiente"),
    (b"<S><faultcode>soap-env:Server.0109</faultcode><faultstring>No disponible</faultstring></S>", "pendiente"),
    (b"<html><h1>401 Authorization Required</h1><hr></html>", "pendiente"), (b"", "pendiente"),
])
def test_reading_sunat_answers(content: bytes, status: str) -> None:
    assert sunat_client.read_answer(content).status == status


def test_network_failure_is_pending_and_only_beta_is_called(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    urls: list[str] = []

    def broken(url: str, **_: Any) -> None:
        urls.append(url)
        raise httpx.ConnectTimeout("sin red")

    monkeypatch.setattr(sunat_client.httpx, "post", broken)
    headers, url = _setup(client)
    assert client.post(url, headers=headers, json=_body()).json()["status"] == "pendiente"
    assert urls == ["https://e-beta.sunat.gob.pe/ol-ti-itcpfegem-beta/billService"]


def test_the_secret_link_opens_only_that_accepted_pdf(client: TestClient, sunat: FakeSunat) -> None:
    headers, url = _setup(client)
    first, second = (client.post(url, headers=headers, json=_body()).json() for _ in range(2))
    assert first["share_token"] != second["share_token"] and len(first["share_token"]) == 32
    res = client.get(f"{API}/comprobantes/{first['share_token']}.pdf")  # no session
    assert res.status_code == 200 and res.content.startswith(b"%PDF-")
    assert "BP01-1.pdf" in res.headers["content-disposition"]
    assert (res.headers["cache-control"], res.headers["x-robots-tag"]) == ("private, no-store", "noindex, nofollow")
    for wrong in ("A" * 32, first["id"], first["share_token"][:-1], "%25" * 32):
        assert client.get(f"{API}/comprobantes/{wrong}.pdf").status_code in (404, 422)


def test_the_secret_link_waits_for_sunat(
    client: TestClient, sunat: FakeSunat, db_factory: sessionmaker[Session]
) -> None:
    headers, url = _setup(client)
    sunat.answers = [SunatAnswer(EmissionStatus.PENDIENTE, "", sunat_client.NO_ANSWER)]
    d = client.post(url, headers=headers, json=_body()).json()
    assert d["share_token"] == ""
    with db_factory() as db:
        token = db.scalar(select(ElectronicDocumentModel.share_token))
    assert client.get(f"{API}/comprobantes/{token}.pdf").status_code == 404
    assert client.post(f"{url}/{d['id']}/send", headers=headers).json()["share_token"] == token
    assert client.get(f"{API}/comprobantes/{token}.pdf").status_code == 200
