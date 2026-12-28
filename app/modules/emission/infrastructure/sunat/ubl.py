"""UBL 2.1 XML of a boleta or factura (cash sale, all lines taxed with IGV)."""
from __future__ import annotations

from datetime import timedelta, timezone
from decimal import Decimal
from xml.sax.saxutils import escape

from app.modules.emission.domain.entities import CLIENT_DOC_CODE, DOCUMENT_CODE, ElectronicDocument, EmissionLine
from app.modules.emission.domain.words import amount_in_words
from app.modules.invoicing.domain.enums import DocumentType

LIMA = timezone(timedelta(hours=-5))


def _tax(base: Decimal, igv: Decimal, category: str = "") -> str:
    return (
        f'<cac:TaxTotal><cbc:TaxAmount currencyID="PEN">{igv}</cbc:TaxAmount><cac:TaxSubtotal>'
        f'<cbc:TaxableAmount currencyID="PEN">{base}</cbc:TaxableAmount>'
        f'<cbc:TaxAmount currencyID="PEN">{igv}</cbc:TaxAmount><cac:TaxCategory>{category}<cac:TaxScheme>'
        "<cbc:ID>1000</cbc:ID><cbc:Name>IGV</cbc:Name><cbc:TaxTypeCode>VAT</cbc:TaxTypeCode>"
        "</cac:TaxScheme></cac:TaxCategory></cac:TaxSubtotal></cac:TaxTotal>"
    )


def _line(number: int, line: EmissionLine) -> str:
    unit_value = (line.base / line.quantity).quantize(Decimal("0.0000000001"))
    category = "<cbc:Percent>18.00</cbc:Percent><cbc:TaxExemptionReasonCode>10</cbc:TaxExemptionReasonCode>"
    return (
        f'<cac:InvoiceLine><cbc:ID>{number}</cbc:ID>'
        f'<cbc:InvoicedQuantity unitCode="NIU">{line.quantity:f}</cbc:InvoicedQuantity>'
        f'<cbc:LineExtensionAmount currencyID="PEN">{line.base}</cbc:LineExtensionAmount>'
        "<cac:PricingReference><cac:AlternativeConditionPrice>"
        f'<cbc:PriceAmount currencyID="PEN">{line.unit_price}</cbc:PriceAmount>'
        "<cbc:PriceTypeCode>01</cbc:PriceTypeCode></cac:AlternativeConditionPrice></cac:PricingReference>"
        f"{_tax(line.base, line.igv, category)}"
        f"<cac:Item><cbc:Description>{escape(line.description)}</cbc:Description></cac:Item>"
        f'<cac:Price><cbc:PriceAmount currencyID="PEN">{unit_value:f}</cbc:PriceAmount></cac:Price></cac:InvoiceLine>'
    )


def build_xml(d: ElectronicDocument) -> str:
    issued = d.issued_at.astimezone(LIMA)
    ruc, name = d.issuer.ruc, escape(d.issuer.name)
    payment = (
        "<cac:PaymentTerms><cbc:ID>FormaPago</cbc:ID><cbc:PaymentMeansID>Contado</cbc:PaymentMeansID></cac:PaymentTerms>"
        if d.document_type == DocumentType.FACTURA else ""
    )
    lines = "".join(_line(i, line) for i, line in enumerate(d.lines, 1))
    return f"""<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"
xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2"
xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2"
xmlns:ds="http://www.w3.org/2000/09/xmldsig#"
xmlns:ext="urn:oasis:names:specification:ubl:schema:xsd:CommonExtensionComponents-2">
<ext:UBLExtensions><ext:UBLExtension><ext:ExtensionContent><ds:Signature Id="placeholder"/></ext:ExtensionContent></ext:UBLExtension></ext:UBLExtensions>
<cbc:UBLVersionID>2.1</cbc:UBLVersionID><cbc:CustomizationID>2.0</cbc:CustomizationID><cbc:ID>{d.number}</cbc:ID>
<cbc:IssueDate>{issued:%Y-%m-%d}</cbc:IssueDate><cbc:IssueTime>{issued:%H:%M:%S}</cbc:IssueTime>
<cbc:InvoiceTypeCode listID="0101">{DOCUMENT_CODE[d.document_type]}</cbc:InvoiceTypeCode>
<cbc:Note languageLocaleID="1000">{amount_in_words(d.total)}</cbc:Note><cbc:DocumentCurrencyCode>PEN</cbc:DocumentCurrencyCode>
<cac:Signature><cbc:ID>{ruc}</cbc:ID><cac:SignatoryParty><cac:PartyIdentification><cbc:ID>{ruc}</cbc:ID></cac:PartyIdentification>
<cac:PartyName><cbc:Name>{name}</cbc:Name></cac:PartyName></cac:SignatoryParty><cac:DigitalSignatureAttachment><cac:ExternalReference>
<cbc:URI>#firma</cbc:URI></cac:ExternalReference></cac:DigitalSignatureAttachment></cac:Signature>
<cac:AccountingSupplierParty><cac:Party><cac:PartyIdentification><cbc:ID schemeID="6">{ruc}</cbc:ID></cac:PartyIdentification>
<cac:PartyLegalEntity><cbc:RegistrationName>{name}</cbc:RegistrationName><cac:RegistrationAddress><cbc:AddressTypeCode>0000</cbc:AddressTypeCode>
</cac:RegistrationAddress></cac:PartyLegalEntity></cac:Party></cac:AccountingSupplierParty>
<cac:AccountingCustomerParty><cac:Party><cac:PartyIdentification><cbc:ID schemeID="{CLIENT_DOC_CODE[d.client_doc_type]}">{d.client_doc_number or "-"}</cbc:ID></cac:PartyIdentification>
<cac:PartyLegalEntity><cbc:RegistrationName>{escape(d.client_name or "CLIENTES VARIOS")}</cbc:RegistrationName></cac:PartyLegalEntity></cac:Party></cac:AccountingCustomerParty>
{payment}{_tax(d.subtotal, d.igv)}
<cac:LegalMonetaryTotal><cbc:LineExtensionAmount currencyID="PEN">{d.subtotal}</cbc:LineExtensionAmount>
<cbc:TaxInclusiveAmount currencyID="PEN">{d.total}</cbc:TaxInclusiveAmount><cbc:PayableAmount currencyID="PEN">{d.total}</cbc:PayableAmount>
</cac:LegalMonetaryTotal>{lines}</Invoice>"""
