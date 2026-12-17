"""The invoice screens show money in the company's decimals (CR1; audit 9 Dec
2026: the line amounts and the payments showed the stored 3 decimals)."""

from apps.company.models import CompanyMoneySetting
from apps.rental.tests import test_invoice_screens as screens

shop, invoice = screens.shop, screens.invoice


def test_the_invoice_and_its_receipt_use_the_companys_decimals(client_in, world, invoice):
    company = world["company"]
    CompanyMoneySetting.objects.create(company=company, country=company.country, decimal_places=2)

    for url in (f"/rental/invoice/{invoice.pk}/", f"/rental/invoice/{invoice.pk}/receipt/"):
        html = client_in.get(url).content.decode()
        assert "60.00" in html and "60.000" not in html, url


def test_without_a_setting_the_invoice_keeps_three_decimals(client_in, invoice):
    assert "60.000" in client_in.get(f"/rental/invoice/{invoice.pk}/receipt/").content.decode()
