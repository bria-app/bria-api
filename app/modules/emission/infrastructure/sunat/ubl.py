"""UBL 2.1 XML of a boleta, a factura (cash sale, all lines taxed with IGV) or their credit note."""
from __future__ import annotations

from datetime import timedelta, timezone
from decimal import Decimal
from xml.sax.saxutils import escape

from app.modules.emission.domain.entities import CANCEL_REASON, CLIENT_DOC_CODE, DOCUMENT_CODE, ElectronicDocument, EmissionLine
from app.modules.emission.domain.words import amount_in_words
from app.modules.invoicing.domain.enums import DocumentType
from app.modules.invoicing.domain.services import split_igv_inclusive

LIMA = timezone(timedelta(hours=-5))
ZERO, LONG = Decimal("0.00"), Decimal("0.0000000001")


def _tax(base: Decimal, igv: Decimal, category: str = "") -> str:
    return (
        f'<cac:TaxTotal><cbc:TaxAmount currencyID="PEN">{igv}</cbc:TaxAmount><cac:TaxSubtotal>'
        f'<cbc:TaxableAmount currencyID="PEN">{base}</cbc:TaxableAmount>'
        f'<cbc:TaxAmount currencyID="PEN">{igv}</cbc:TaxAmount><cac:TaxCategory>{category}<cac:TaxScheme>'
        "<cbc:ID>1000</cbc:ID><cbc:Name>IGV</cbc:Name><cbc:TaxTypeCode>VAT</cbc:TaxTypeCode>"
        "</cac:TaxScheme></cac:TaxCategory></cac:TaxSubtotal></cac:TaxTotal>"
    )


def _line(number: int, line: EmissionLine, note: bool) -> str:
    tag, quantity = ("CreditNoteLine", "CreditedQuantity") if note else ("InvoiceLine", "InvoicedQuantity")
    # SUNAT wants the price before the discount, the discount, and what each one ended up costing.
    off = ZERO if note else split_igv_inclusive(line.gross)[0] - line.base
    unit_value = ((line.base + off) / line.quantity).quantize(LONG)
    unit_price = line.unit_price if not line.discount else (line.total / line.quantity).quantize(LONG)
    discount = (
        "<cac:AllowanceCharge><cbc:ChargeIndicator>false</cbc:ChargeIndicator><cbc:AllowanceChargeReasonCode>00</cbc:AllowanceChargeReasonCode>"
        f"<cbc:MultiplierFactorNumeric>{(off / (line.base + off)).quantize(Decimal('0.00001'))}</cbc:MultiplierFactorNumeric>"
        f'<cbc:Amount currencyID="PEN">{off}</cbc:Amount><cbc:BaseAmount currencyID="PEN">{line.base + off}</cbc:BaseAmount></cac:AllowanceCharge>'
    ) if off else ""
    category = "<cbc:Percent>18.00</cbc:Percent><cbc:TaxExemptionReasonCode>10</cbc:TaxExemptionReasonCode>"
    return (
        f'<cac:{tag}><cbc:ID>{number}</cbc:ID>'
        f'<cbc:{quantity} unitCode="NIU">{line.quantity:f}</cbc:{quantity}>'
        f'<cbc:LineExtensionAmount currencyID="PEN">{line.base}</cbc:LineExtensionAmount>'
        "<cac:PricingReference><cac:AlternativeConditionPrice>"
        f'<cbc:PriceAmount currencyID="PEN">{unit_price:f}</cbc:PriceAmount>'
        "<cbc:PriceTypeCode>01</cbc:PriceTypeCode></cac:AlternativeConditionPrice></cac:PricingReference>"
        f"{discount}{_tax(line.base, line.igv, category)}"
        f"<cac:Item><cbc:Description>{escape(line.description)}</cbc:Description></cac:Item>"
        f'<cac:Price><cbc:PriceAmount currencyID="PEN">{unit_value:f}</cbc:PriceAmount></cac:Price></cac:{tag}>'
    )


def build_xml(d: ElectronicDocument) -> str:
    issued = d.issued_at.astimezone(LIMA)
    ruc, name = d.issuer.ruc, escape(d.issuer.name)
    trade = f"<cac:PartyName><cbc:Name>{escape(d.issuer.trade_name)}</cbc:Name></cac:PartyName>" if d.issuer.trade_name else ""
    payment = (
        "<cac:PaymentTerms><cbc:ID>FormaPago</cbc:ID><cbc:PaymentMeansID>Contado</cbc:PaymentMeansID></cac:PaymentTerms>"
        if d.document_type == DocumentType.FACTURA and not d.corrects else ""
    )
    lines = "".join(_line(i, line, d.corrects is not None) for i, line in enumerate(d.lines, 1))
    root = "CreditNote" if d.corrects else "Invoice"
    type_code = "" if d.corrects else (
        f'<cbc:InvoiceTypeCode listID="0101">{DOCUMENT_CODE[d.document_type]}</cbc:InvoiceTypeCode>'
    )
    reference = (
        f"<cac:DiscrepancyResponse><cbc:ReferenceID>{d.corrects.number}</cbc:ReferenceID>"
        f"<cbc:ResponseCode>{d.corrects.reason.value}</cbc:ResponseCode>"
        f"<cbc:Description>{CANCEL_REASON[d.corrects.reason]}</cbc:Description></cac:DiscrepancyResponse>"
        f"<cac:BillingReference><cac:InvoiceDocumentReference><cbc:ID>{d.corrects.number}</cbc:ID>"
        f"<cbc:DocumentTypeCode>{DOCUMENT_CODE[d.document_type]}</cbc:DocumentTypeCode>"
        "</cac:InvoiceDocumentReference></cac:BillingReference>"
    ) if d.corrects else ""
    return f"""<{root} xmlns="urn:oasis:names:specification:ubl:schema:xsd:{root}-2"
xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2"
xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2"
xmlns:ds="http://www.w3.org/2000/09/xmldsig#"
xmlns:ext="urn:oasis:names:specification:ubl:schema:xsd:CommonExtensionComponents-2">
<ext:UBLExtensions><ext:UBLExtension><ext:ExtensionContent><ds:Signature Id="placeholder"/></ext:ExtensionContent></ext:UBLExtension></ext:UBLExtensions>
<cbc:UBLVersionID>2.1</cbc:UBLVersionID><cbc:CustomizationID>2.0</cbc:CustomizationID><cbc:ID>{d.number}</cbc:ID>
<cbc:IssueDate>{issued:%Y-%m-%d}</cbc:IssueDate><cbc:IssueTime>{issued:%H:%M:%S}</cbc:IssueTime>
{type_code}
<cbc:Note languageLocaleID="1000">{amount_in_words(d.total)}</cbc:Note><cbc:DocumentCurrencyCode>PEN</cbc:DocumentCurrencyCode>
{reference}<cac:Signature><cbc:ID>{ruc}</cbc:ID><cac:SignatoryParty><cac:PartyIdentification><cbc:ID>{ruc}</cbc:ID></cac:PartyIdentification>
<cac:PartyName><cbc:Name>{name}</cbc:Name></cac:PartyName></cac:SignatoryParty><cac:DigitalSignatureAttachment><cac:ExternalReference>
<cbc:URI>#firma</cbc:URI></cac:ExternalReference></cac:DigitalSignatureAttachment></cac:Signature>
<cac:AccountingSupplierParty><cac:Party><cac:PartyIdentification><cbc:ID schemeID="6">{ruc}</cbc:ID></cac:PartyIdentification>{trade}
<cac:PartyLegalEntity><cbc:RegistrationName>{name}</cbc:RegistrationName><cac:RegistrationAddress><cbc:AddressTypeCode>0000</cbc:AddressTypeCode>
</cac:RegistrationAddress></cac:PartyLegalEntity></cac:Party></cac:AccountingSupplierParty>
<cac:AccountingCustomerParty><cac:Party><cac:PartyIdentification><cbc:ID schemeID="{CLIENT_DOC_CODE[d.client_doc_type]}">{d.client_doc_number or "-"}</cbc:ID></cac:PartyIdentification>
<cac:PartyLegalEntity><cbc:RegistrationName>{escape(d.client_name or "CLIENTES VARIOS")}</cbc:RegistrationName></cac:PartyLegalEntity></cac:Party></cac:AccountingCustomerParty>
{payment}{_tax(d.subtotal, d.igv)}
<cac:LegalMonetaryTotal><cbc:LineExtensionAmount currencyID="PEN">{d.subtotal}</cbc:LineExtensionAmount>
<cbc:TaxInclusiveAmount currencyID="PEN">{d.total}</cbc:TaxInclusiveAmount><cbc:PayableAmount currencyID="PEN">{d.total}</cbc:PayableAmount>
</cac:LegalMonetaryTotal>{lines}</{root}>"""
