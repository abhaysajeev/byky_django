"""Card discount screens show money in the company's decimals (CR1; audit
9 Dec 2026: the claim detail, the approvals and redemption lists and the
redemption export showed the stored 3 decimals)."""

import csv
import io

import pytest

from apps.company.models import CompanyMoneySetting
from apps.discount.models import ClaimStatus
from apps.discount.tests.conftest import make_claim, make_discount, make_order


@pytest.fixture
def two_decimals(world):
    company = world["ours"]
    return CompanyMoneySetting.objects.create(company=company, country=company.country, decimal_places=2)


@pytest.fixture
def claim(world):
    discount = make_discount(world["our"]["grade"], requires_approval=True)
    return make_claim(discount, world["our"]["customer"], branch=world["our"]["branch"],
                      order=make_order(world["our"]["customer"], order_no="ORD-1001"),
                      bill_amount="120.00", discount_amount="18.00", net_amount="102.00")


def test_the_claim_detail_and_list_use_the_companys_decimals(client_in, two_decimals, claim):
    detail = client_in.get(f"/discount/approval/{claim.pk}/").content.decode()
    listed = client_in.get("/discount/approval/list/").content.decode()

    for figure in ("120", "18", "102"):
        assert f"{figure}.00<" in detail and f"{figure}.000" not in detail
    assert "102.000" not in listed


def test_redemptions_and_their_export_use_the_companys_decimals(client_in, world, two_decimals):
    auto = make_discount(world["our"]["grade"])
    make_claim(auto, world["our"]["customer"], status=ClaimStatus.REDEEMED, branch=world["our"]["branch"],
               order=make_order(world["our"]["customer"], order_no="ORD-3003"), bill_amount="120.00")

    page = client_in.get("/discount/redemption/list/").content.decode()
    response = client_in.get("/discount/redemption/export/")
    rows = list(csv.reader(io.StringIO(b"".join(response.streaming_content).decode("utf-8-sig"))))

    assert "120.00<" in page and "120.000" not in page
    assert rows[1][9] == "120.00"


def test_without_a_setting_the_screens_keep_three_decimals(client_in, claim):
    assert "120.000" in client_in.get(f"/discount/approval/{claim.pk}/").content.decode()
