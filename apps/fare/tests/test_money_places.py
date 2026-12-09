"""The fare and package downloads send money in the company's decimals (CR1;
audit 9 Dec 2026: base_fare, amount bands and item values went out with 3)."""

from decimal import Decimal

import pytest

from apps.company.models import CompanyMoneySetting
from apps.fare.models import PromotionFor, PromotionType
from apps.fare.tests import test_package_api as pk
from apps.fare.tests.conftest import make_fare, make_package, make_rule
from apps.fare.tests.test_api import fares

world, token, fresh_throttle = pk.world, pk.token, pk.fresh_throttle
APPROVED = pk.APPROVED


@pytest.fixture
def two_decimals(world):
    company = world["company"]
    return CompanyMoneySetting.objects.create(company=company, country=company.country, decimal_places=2)


def test_the_fares_use_the_companys_decimals(client, world, two_decimals, token):
    fare = make_fare(world, **APPROVED)
    make_rule(fare, "every_day", 480, 1200, base_fare=Decimal("60"))

    [sent] = fares(client, token).json()["data"]["vehicle_types"][0]["packages"][0]["fares"]

    assert (sent["price"]["base_fare"], sent["price"]["concurrent_fare"]) == ("50.00", "10.00")
    assert sent["special_prices"][0]["price"]["base_fare"] == "60.00"


def test_package_money_uses_the_companys_decimals(client, world, two_decimals, token):
    priced = make_package(world, code="PP", promotion_for=PromotionFor.AMOUNT, lower_value=Decimal("200"),
                          upper_value=Decimal("500"), promotion_type=PromotionType.PACKAGE_PRICE, **APPROVED)
    pk.item(priced, world["monaco"], value="22.5")
    percent = make_package(world, code="PC", promotion_type=PromotionType.PERCENTAGE, **APPROVED)
    pk.item(percent, world["monaco"], value="10")

    rows = {p["code"]: p for p in pk.packages(client, token)["packages"]}

    assert rows["PP"]["qualifies"] == {"promotion_for": "amount", "lower": "200.00", "upper": "500.00"}
    assert rows["PP"]["items"][0]["value"] == "22.50"
    assert rows["PC"]["items"][0]["value"] == "10.000"            # a percentage is not money: as stored


def test_without_a_setting_the_downloads_keep_three_decimals(client, world, token):
    make_fare(world, **APPROVED)
    priced = make_package(world, code="PP", promotion_type=PromotionType.PACKAGE_PRICE, **APPROVED)
    pk.item(priced, world["monaco"], value="22.5")

    [sent] = fares(client, token).json()["data"]["vehicle_types"][0]["packages"][0]["fares"]
    [row] = pk.packages(client, token)["packages"]

    assert (sent["price"]["base_fare"], row["items"][0]["value"]) == ("50.000", "22.500")
