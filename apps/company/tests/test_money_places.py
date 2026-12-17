"""The station drawer fills Hotel Commission in the company's decimals (CR1;
audit 9 Dec 2026: it showed the stored 3 decimals)."""

from apps.company.models import CompanyMoneySetting
from apps.company.tests import test_crud as crud

world, client_in, post, branch_payload = crud.world, crud.client_in, crud.post, crud.branch_payload


def test_the_station_drawer_uses_the_companys_decimals(client_in, world):
    company = world["company"]
    CompanyMoneySetting.objects.create(company=company, country=company.country, decimal_places=2)
    response = post(client_in, "/company/branch/save/", branch_payload(world, is_hotel=True, hotel_commission="12.5"))
    assert response.status_code == 200, response.content

    html = client_in.get("/company/branch/list/").content.decode()

    assert "12.50" in html and "12.500" not in html
