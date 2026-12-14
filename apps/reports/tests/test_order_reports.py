"""Cancelled Orders, Complimentary Orders, Discount Details and the Rent Details
Balance / Credit note tiles (client, 14 Dec 2026)."""

import datetime
from decimal import Decimal

import pytest
from django.utils import timezone

from apps.rental import credit_notes, requests
from apps.rental.models import (
    DecisionChannel,
    DiscountSource,
    DiscountType,
    Invoice,
    Order,
    OrderRequest,
    OrderRequestKind,
    OrderRequestStatus,
    Payment,
    PaymentKind,
)
from apps.reports.tests import test_other_reports as other
from apps.reports.tests.helpers import data, page_rows, web
from core.ids import uuid7
from core.models import User

world, token, shop, settled, book, cells = other.world, other.token, other.shop, other.settled, other.book, other.cells
fresh_throttle = other.fresh_throttle
_ = web
# A cancel happens now; the bookings are dated 2 Oct 2026.
WIDE = {"from": "2026-10-01T00:00", "to": "2030-12-31T23:59"}


def kpis(d):
    return {k["label"]: k["value"] for k in d["kpis"]}


def total(d):
    return d["rows"][-1]["cells"]


def void(**fields):
    """Cancel the settled bill afterwards, as requests.cancel_settled does."""
    Invoice.objects.update(voided_at=timezone.now(), voided_by=User.objects.get(username="opr001"),
                           void_reason="Test", **fields)
    Order.objects.update(status="cancelled", cancelled_at=timezone.now())


# -- Cancelled Orders -------------------------------------------------------------------


@pytest.fixture
def cancelled(web, world, token, shop):
    """Order 232 cancelled on the web by the operator, after a 100.000 advance."""
    booked = book(web, world, shop, token, vehicles=("mo42",), number=232)
    order = Order.objects.get(order_no=booked["order_no"])
    requests.cancel_directly(User.objects.get(username="opr001"), order.pk, [world["company"].pk],
                             "Wrong vehicle booked")
    return Order.objects.get(pk=order.pk)


def test_a_cancelled_order_lists_who_asked_why_and_who_approved(web, cancelled):
    d = data(web, "cancelled-orders", **WIDE)

    [row] = cells(d)
    assert row["order_no"].endswith("232") and row["vehicles"] == "MO 42"
    assert row["reason"] == "Wrong vehicle booked" and row["via"] == "Web"
    assert row["asked_by"] == row["approved_by"] and row["asked_by"]           # a web cancel: one person
    assert (row["collected"], row["refunded"], row["kept"]) == ("100.000", "0.000", "100.000")
    assert kpis(d)["Cancelled orders"] in (1, "1") and kpis(d)["Kept"] == "100.000"
    assert total(d)["kept"] == "100.000"


def test_a_refund_on_a_cancelled_order_is_netted(web, cancelled):
    first = Payment.objects.filter(order=cancelled).first()
    Payment.objects.create(id=uuid7(), order=cancelled, mode=first.mode, kind=PaymentKind.REFUND,
                           amount=Decimal("40.000"), paid_at=timezone.now())

    [row] = cells(data(web, "cancelled-orders", **WIDE))
    assert (row["collected"], row["refunded"], row["kept"]) == ("100.000", "40.000", "60.000")


def test_cancelled_orders_are_dated_by_the_cancel(web, cancelled):
    assert data(web, "cancelled-orders")["count"] == 0                        # 2 Oct: booked, not cancelled
    assert data(web, "cancelled-orders", **WIDE)["count"] == 1


def test_cancelled_orders_filters(web, world, cancelled):
    assert data(web, "cancelled-orders", **WIDE, order_no="232")["count"] == 1
    assert data(web, "cancelled-orders", **WIDE, order_no="999")["count"] == 0
    assert data(web, "cancelled-orders", **WIDE, vehicle_no="MO 42")["count"] == 1
    assert data(web, "cancelled-orders", **WIDE, vehicle_no="ZZ")["count"] == 0
    assert data(web, "cancelled-orders", **WIDE, branch=world["adc1"].pk)["count"] == 1
    opr = User.objects.get(username="opr001")
    assert data(web, "cancelled-orders", **WIDE, cashier=opr.pk)["count"] == 1


def test_a_settled_bill_cancelled_afterwards_is_not_a_cancelled_order(web, settled):
    Order.objects.update(status="cancelled", cancelled_at=timezone.now())
    void()

    assert data(web, "cancelled-orders", **WIDE)["count"] == 0                # it is in Cancelled Invoices


# -- Complimentary Orders and Discount Details ------------------------------------------


def _approve(world, kind, **rule):
    order = Order.objects.get()
    opr, now = User.objects.get(username="opr001"), timezone.now()
    return OrderRequest.objects.create(
        id=uuid7(), kind=kind, company=world["company"], branch=order.branch, order=order,
        status=OrderRequestStatus.APPROVED, requested_by=opr, requested_at=now - datetime.timedelta(minutes=5),
        reason="Regular customer", decided_by=opr, decided_channel=DecisionChannel.MANAGER, decided_at=now,
        **rule)


@pytest.fixture
def complimentary(world, settled):
    Invoice.objects.update(discount_source=DiscountSource.COMPLIMENTARY, discount_amount="110.000",
                           net_amount="0.000", tax_amount="0.000")
    return _approve(world, OrderRequestKind.COMPLIMENTARY)


def test_a_complimentary_ride_shows_its_value_and_approval(web, complimentary):
    d = data(web, "complimentary-orders")

    [row] = cells(d)
    assert (row["value"], row["reason"], row["via"]) == ("110.000", "Regular customer", "Manager app")
    assert row["approved_by"] and row["settled_by"] and row["vehicles"] == "MO 41, DC 02"
    assert kpis(d)["Value given"] == total(d)["value"] == "110.000"


def test_only_live_complimentary_bills_are_listed(web, settled):
    assert data(web, "complimentary-orders")["count"] == 0                    # no discount
    Invoice.objects.update(discount_source=DiscountSource.MANAGER, discount_amount="10.000")
    assert data(web, "complimentary-orders")["count"] == 0                    # a regular discount
    void(discount_source=DiscountSource.COMPLIMENTARY)
    assert data(web, "complimentary-orders")["count"] == 0                    # cancelled afterwards


@pytest.fixture
def discounted(world, settled):
    Invoice.objects.update(discount_source=DiscountSource.MANAGER, subtotal="110.000",
                           discount_amount="11.000", manager_discount_amount="11.000",
                           manager_discount_percentage="10.00", net_amount="99.000")
    return _approve(world, OrderRequestKind.DISCOUNT, discount_type=DiscountType.PERCENT,
                    discount_value=Decimal("10"))


def test_a_regular_discount_shows_its_rule_and_amount(web, discounted):
    d = data(web, "discount-details")

    [row] = cells(d)
    assert (row["rule"], row["subtotal"], row["discount"], row["card"], row["net"]) == (
        "10 %", "110.000", "11.000", "0.000", "99.000")
    assert kpis(d)["Discount given"] == "11.000" and kpis(d)["Net billed"] == "99.000"


def test_a_card_plus_manager_bill_shows_both_parts(web, discounted):
    Invoice.objects.update(discount_source=DiscountSource.CARD_MANAGER, card_discount_amount="5.500",
                           discount_amount="16.500", net_amount="93.500")

    [row] = cells(data(web, "discount-details"))
    assert (row["discount"], row["card"], row["net"]) == ("11.000", "5.500", "93.500")
    sub, disc, card, net, rnd = (Decimal(row[k]) for k in ("subtotal", "discount", "card", "net", "rounding"))
    assert sub - disc - card + rnd == net


def test_an_amount_rule_reads_in_aed(web, discounted):
    OrderRequest.objects.update(discount_type=DiscountType.AMOUNT, discount_value=Decimal("11"))
    [row] = cells(data(web, "discount-details"))
    assert row["rule"] == "AED 11.000"


def test_card_only_complimentary_and_voided_bills_are_not_regular_discounts(web, discounted):
    Invoice.objects.update(discount_source=DiscountSource.CARD)
    assert data(web, "discount-details")["count"] == 0
    Invoice.objects.update(discount_source=DiscountSource.COMPLIMENTARY)
    assert data(web, "discount-details")["count"] == 0
    void(discount_source=DiscountSource.MANAGER)
    assert data(web, "discount-details")["count"] == 0


def test_approved_bills_are_dated_by_the_settle(web, discounted):
    assert data(web, "discount-details", **{"from": "2026-10-03T00:00", "to": "2026-10-03T23:59"})["count"] == 0


# -- Rent Details tiles --------------------------------------------------------------------


def test_rent_details_tiles_show_the_balance_and_credit_notes_of_the_whole_range(web, world, settled):
    credit_notes.issue_directly(User.objects.get(username="opr001"), Invoice.objects.get().pk,
                                [world["company"].pk], "20")
    Order.objects.update(amount_received=Decimal("100.000"), amount_refunded=0)   # 10.000 short of 110.000

    d = data(web, "rent-details", **WIDE)
    tiles = kpis(d)
    row = [r for r in d["rows"] if r.get("label") == "TOTAL"][0]["cells"]
    assert tiles["Balance to pay"] == row["balance"] == "10.000"
    assert tiles["Credit notes"] == row["credit"]
    assert tiles["Net after credit notes"] == row["actual"]
    assert "Vehicles" not in tiles
    assert page_rows(d)


@pytest.mark.parametrize("slug,title", [("cancelled-orders", "Cancelled Orders Report"),
                                        ("complimentary-orders", "Complimentary Orders Report"),
                                        ("discount-details", "Discount Details Report")])
def test_the_new_reports_render_and_export(web, slug, title):
    import io

    import openpyxl

    from apps.reports.tests.helpers import DAY

    assert web.get(f"/reports/{slug}/", DAY).status_code == 200
    response = web.get(f"/reports/{slug}/export/", DAY)
    assert response.status_code == 200
    assert openpyxl.load_workbook(io.BytesIO(response.content)).active["A1"].value == title
