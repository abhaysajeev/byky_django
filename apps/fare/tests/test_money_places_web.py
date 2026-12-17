"""The fare list shows the base fare in the company's decimals (CR1; audit
9 Dec 2026: it showed the stored 3 decimals)."""

from apps.company.models import CompanyMoneySetting
from apps.fare.tests.conftest import make_fare


def test_the_fare_list_uses_the_companys_decimals(client_in, world):
    company = world["company"]
    CompanyMoneySetting.objects.create(company=company, country=company.country, decimal_places=2)
    make_fare(world)

    html = client_in.get("/fare/list/").content.decode()

    assert "50.00<" in html and "50.000" not in html
