"""manage.py clear_packages (owner, 7 Dec 2026): every package goes, with every
order that used one and everything hanging off those orders; other orders stay."""

import datetime
from decimal import Decimal

import pytest
from django.core.management import CommandError, call_command
from django.db import connection

from apps.fare.models import Package, PackageItem, PackageTimeSlab
from apps.rental.models import Order, OrderAction, OrderEvent, OrderItem, Payment, PaymentKind
from apps.rental.tests.test_order_screens import at, make_order
from apps.rental.tests.test_order_screens import shop as shop_fixture
from core.ids import uuid7

shop = shop_fixture        # the Orders screen's tablet, customer, bikes and cash


@pytest.fixture
def package(world, shop):
    package = Package.objects.create(
        company=world["company"], package_code="P1", package_name="Promo", level="company",
        valid_from=datetime.date(2026, 1, 1), valid_to=datetime.date(2026, 12, 31), promotion_for="quantity",
        lower_value=Decimal("1"), upper_value=Decimal("5"), promotion_type="quantity")
    PackageItem.objects.create(package=package, vehicle_type=shop["mo41"].vehicle_type, package_minutes=60)
    PackageTimeSlab.objects.create(package=package, from_time="10:00", to_time="12:00")
    return package


def test_packages_and_their_orders_go_and_other_orders_stay(world, shop, package, user):
    used = make_order(world, shop, "ON-PKG", lines=("replaced", "active"))
    first, second = OrderItem.objects.filter(order=used).order_by("start_time", "id")
    OrderItem.objects.filter(pk=first.pk).update(offer=package)
    OrderItem.objects.filter(pk=second.pk).update(replaced_item=first)          # a line pointing at a line
    OrderEvent.objects.create(id=uuid7(), order=used, action=OrderAction.RETURN, item=first, new_item=second,
                              happened_at=at(world=world), user=user, device=shop["tablet"], detail={},
                              request_hash="x")
    Payment.objects.create(id=uuid7(), order=used, kind=PaymentKind.ADVANCE, mode=shop["cash"], amount=10,
                           paid_at=at(world=world), reference_no="R-1")
    kept = make_order(world, shop, "NO-PKG")

    call_command("clear_packages", "--dry-run")
    assert Package.objects.count() == 1 and Order.objects.filter(pk=used.pk).exists()   # a dry run changes nothing

    call_command("clear_packages")
    connection.check_constraints()      # what commit would check: no row left pointing at a deleted one

    assert not Package.objects.exists() and not PackageItem.objects.exists() and not PackageTimeSlab.objects.exists()
    assert list(Order.objects.values_list("order_no", flat=True)) == ["NO-PKG"]
    assert not OrderItem.objects.filter(order_id=used.pk).exists()
    assert not OrderEvent.objects.filter(order_id=used.pk).exists()
    assert not Payment.objects.filter(order_id=used.pk).exists()
    assert OrderItem.objects.filter(order=kept).count() == 1


def test_nothing_to_clear_is_fine(world):
    call_command("clear_packages")


def test_live_is_refused(world, monkeypatch):
    monkeypatch.setenv("DJANGO_COOKIE_PREFIX", "byky_f_live")
    with pytest.raises(CommandError):
        call_command("clear_packages")
