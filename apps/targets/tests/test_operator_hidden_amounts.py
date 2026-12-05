"""TEMPORARY (field request, 5 Dec 2026): the operator app shows only the
collection percentage, so its targets reply sends 0 for every collection
`achieved` / `pending`. Target, percent, status and customer counts are
untouched, and the manager app still gets the real amounts."""

from decimal import Decimal as D

import pytest

from apps.targets.models import TargetKind
from apps.targets.tests import test_api as api_tests
from apps.targets.tests.test_api import BRANCH, OPERATOR, at, call, data, target

pytestmark = pytest.mark.django_db

world, operator, manager, fresh_throttle = api_tests.world, api_tests.operator, api_tests.manager, api_tests.fresh_throttle
boss, sale, clock = api_tests.boss, api_tests.sale, api_tests.clock


@pytest.fixture(autouse=True)
def hidden(monkeypatch):
    monkeypatch.setattr("apps.targets.api.HIDE_OPERATOR_COLLECTION_AMOUNTS", True)


def test_the_operator_gets_zero_collected_and_pending_but_the_percent(client, world, operator, boss, sale, clock):
    target(world, boss, world["auh1"], "3000")
    target(world, boss, world["auh1"], "10", kind=TargetKind.CUSTOMERS)
    sale(at(11, 3), "450", customer="A")
    sale(at(11, 4), "300", customer="B")

    got = data(call(client, OPERATOR, {}, token=operator))

    sales = got["sales"]
    assert D(sales["achieved"]) == D(sales["pending"]) == 0
    assert D(sales["target"]) == D(3000) and sales["percent"] == "25.0"          # the percent is still real
    assert D(sales["today"]["achieved"]) == D(sales["today"]["pending"]) == 0
    assert got["customers"]["achieved"] == 2 and got["customers"]["pending"] == 8  # counts, not amounts
    for item in got["profiles"]:
        if item["metric"] == "sales":
            assert D(item["achieved"]) == D(item["pending"]) == 0 and item["percent"] == "25.0"
            if item["today"]:
                assert D(item["today"]["achieved"]) == D(item["today"]["pending"]) == 0


def test_the_manager_still_gets_the_real_amounts(client, world, manager, boss, sale, clock):
    target(world, boss, world["auh1"], "3000")
    sale(at(11, 3), "450")

    got = data(call(client, BRANCH, {"year": 2026, "month": 11, "branch_id": world["auh1"].pk}, token=manager))

    assert D(got["days"][2]["achieved"]) == D(450)
