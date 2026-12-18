"""Suspense entry -> "Add as a bill" (owner, 18 Dec 2026; apps/rental/suspense.create_bill).

An Excess entry with no suspected order can become a real bill: numbered
SUS + the branch's bill prefix + six digits (one series per branch), one
returned line on a vehicle of the branch priced at the excess, settled in one
payment, invoiced like any bill, VAT inside. It has no device and never
creates a customer: an existing customer's phone links the bill to them; a
new phone stays only on the bill. The operator app never sees it."""

import datetime
from decimal import Decimal

import pytest
from django.db import IntegrityError, transaction

from apps.company.models import Branch, BranchType, CompanyConfig
from apps.fleet.models import Vehicle
from apps.rental import api, services, suspense
from apps.rental import requests as order_requests
from apps.rental.models import (
    Customer,
    Invoice,
    Order,
    OrderAction,
    OrderItemStatus,
    OrderStatus,
    Payment,
    SuspenseEntry,
    SuspenseStatus,
)
from apps.rental.tests import test_order_screens as order_screens
from apps.rental.tests.conftest import make_customer, post
from apps.tracking import calibration
from core.enums import UserScope
from core.ids import uuid7
from core.timezones import zone_for

at, shop = order_screens.at, order_screens.shop

SAVE = "/rental/suspense/save/"
PREVIEW = "/rental/suspense/bill-preview/"


def stamp(moment):
    """A time as the drawer's time picker sends it (user, 18 Dec 2026): the
    date is the entry's own."""
    return f"{moment:%H:%M}"


def full_stamp(moment):
    """The older date-and-time shape, still read."""
    return f"{moment:%d %b %Y, %H:%M}"


def bill_data(world, shop, **changes):
    yesterday = at(-1, world=world)
    values = {
        "branch": world["adc1"].pk, "entry_date": f"{yesterday.date():%d %b %Y}", "kind": "excess",
        "amount": "105", "remarks": "Cash over by 105.", "suspected_orders": [],
        "add_bill": True, "bill_vehicle": shop["mo41"].pk, "bill_dial_code": "971", "bill_phone": "55 111 2222",
        "bill_customer_name": "Walk-in Guest", "bill_payment_mode": shop["cash"].pk,
        "bill_start": stamp(yesterday), "bill_end": stamp(yesterday + datetime.timedelta(minutes=45)),
    }
    values.update(changes)
    return values


@pytest.fixture
def bills(world, client_in, shop):
    world["company"].tax_percentage = Decimal("5")
    world["company"].save(update_fields=["tax_percentage"])
    return shop


def add_bill(client_in, world, shop, **changes):
    return post(client_in, SAVE, bill_data(world, shop, **changes))


# -- The bill ------------------------------------------------------------------------------


def test_an_excess_entry_becomes_a_settled_invoiced_bill(client_in, world, bills):
    body = add_bill(client_in, world, bills).json()
    assert body["ok"] is True, body

    entry = SuspenseEntry.objects.get()
    order = entry.bill
    assert entry.status == SuspenseStatus.RESOLVED and entry.resolved_by.username == "sara.k"
    assert (order.order_no, order.status, order.is_suspense_bill) == ("SUSADC1000001", OrderStatus.COMPLETED, True)
    assert order.device is None and order.customer is None
    assert (order.customer_name, order.customer_mobile) == ("Walk-in Guest", "971551112222")
    start = at(-1, world=world)
    assert (order.booked_at, order.start_time, order.completed_at) == (
        start, start, start + datetime.timedelta(minutes=45))
    assert (order.subtotal, order.net_amount, order.discount_amount, order.rounding_adjustment) == (
        Decimal("105"), Decimal("105"), Decimal("0"), Decimal("0"))
    assert (order.tax_percentage, order.tax_amount) == (Decimal("5"), Decimal("5.000"))   # 105 x 5/105
    assert (order.paid_amount, order.balance_due, order.payment_status) == (Decimal("105"), Decimal("0"), "paid")

    item = order.items.get()
    assert (item.vehicle, item.status, item.fare, item.package_minutes, item.run_minutes) == (
        bills["mo41"], OrderItemStatus.RETURNED, None, 0, 45)
    assert (item.base_fare, item.overtime_amount, item.total_amount) == (Decimal("105"), Decimal("0"), Decimal("105"))

    payment = Payment.objects.get(order=order)
    assert (payment.mode, payment.amount, payment.device, payment.collected_by.username) == (
        bills["cash"], Decimal("105"), None, "sara.k")

    invoice = Invoice.objects.get(order=order)
    assert (invoice.invoice_no, invoice.is_suspense_bill, invoice.device, invoice.issued_by.username) == (
        "SUSADC1000001", True, None, "sara.k")
    assert (invoice.net_amount, invoice.tax_amount, invoice.issued_at) == (
        Decimal("105"), Decimal("5.000"), order.completed_at)
    assert invoice.items.get().vehicle_name == "MO 41"
    assert invoice.payments[0]["mode"] == "Cash"
    assert list(order.events.order_by("happened_at").values_list("action", flat=True)) == [
        OrderAction.BOOK, OrderAction.SETTLE]
    assert not Customer.objects.filter(mobile_full="971551112222").exists()


def test_each_branch_numbers_its_own_series(client_in, world, bills):
    add_bill(client_in, world, bills)
    add_bill(client_in, world, bills, bill_vehicle=bills["dc02"].pk)
    other = Branch.objects.create(company=world["company"], location=world["adc1"].location, short_code="DUB",
                                  name="Dubai Creek", branch_type=BranchType.STATION)
    Vehicle.objects.filter(pk=bills["dc02"].pk).update(current_branch=other)
    add_bill(client_in, world, bills, branch=other.pk, bill_vehicle=bills["dc02"].pk)

    assert sorted(Order.objects.values_list("order_no", flat=True)) == [
        "SUSADC1000001", "SUSADC1000002", "SUSDUB000001"]


def test_an_existing_customers_phone_uses_that_customer(client_in, world, bills):
    ahmed = bills["ahmed"]                     # +971 501234567, Ahmed Al Mansoori
    Customer.objects.filter(pk=ahmed.pk).update(is_blocked=True)
    body = add_bill(client_in, world, bills, bill_phone="501234567", bill_customer_name="Typed Name").json()

    assert body["ok"] is True, body
    order = SuspenseEntry.objects.get().bill
    assert order.customer == ahmed                                 # blocked is allowed
    assert order.customer_name == "Ahmed Al Mansoori"              # the record's name, not the typed one
    assert Customer.objects.count() == 1


def test_another_companys_customer_is_treated_as_new(client_in, world, bills):
    make_customer({"company": world["other"]}, customer_code="CU900", mobile_no="551112222")
    add_bill(client_in, world, bills)

    order = SuspenseEntry.objects.get().bill
    assert order.customer is None and order.customer_name == "Walk-in Guest"


def test_the_customer_lookup_answers_only_for_this_company(client_in, world, bills):
    url = "/rental/suspense/customer/"
    found = client_in.get(url, {"branch": world["adc1"].pk, "dial": "971", "phone": "501234567"}).json()
    assert found["customer"] == {"name": "Ahmed Al Mansoori", "code": "CU001", "is_blocked": False}
    assert client_in.get(url, {"branch": world["adc1"].pk, "dial": "971", "phone": "559"}).json()["customer"] is None


def test_the_bill_info_gives_the_next_number_and_the_branchs_vehicles(client_in, world, bills):
    info = client_in.get("/rental/suspense/bill-info/", {"branch": world["adc1"].pk}).json()

    assert info["bill_no"] == "SUSADC1000001"
    assert {v["id"] for v in info["vehicles"]} == {bills["mo41"].pk, bills["dc02"].pk}
    assert info["default_payment_mode"] == bills["cash"].pk
    assert info["tax_percentage"] == "5.00"


# -- Refusals ------------------------------------------------------------------------------


@pytest.mark.parametrize("changes, field", [
    ({"kind": "short"}, "Add as a bill"),
    ({"bill_vehicle": ""}, "Vehicle"),
    ({"bill_phone": ""}, "Phone"),
    ({"bill_dial_code": ""}, "Country code"),
    ({"bill_customer_name": ""}, "Customer name"),
    ({"bill_payment_mode": ""}, "Payment mode"),
    ({"bill_start": ""}, "Start time"),
    ({"bill_end": ""}, "Return time"),
])
def test_bad_bill_values_are_refused(client_in, world, bills, changes, field):
    response = add_bill(client_in, world, bills, **changes)

    assert response.status_code == 400
    assert field in [e["field"] for e in response.json()["errors"]]
    assert not SuspenseEntry.objects.exists() and not Order.objects.exists()


def test_suspected_orders_rule_out_a_bill(client_in, world, bills):
    order = order_screens.make_order(world, bills, "ADC1-9", day=-1)
    response = add_bill(client_in, world, bills, suspected_orders=[str(order.pk)])

    assert response.status_code == 400
    assert "Add as a bill" in [e["field"] for e in response.json()["errors"]]


def test_a_vehicle_of_another_branch_is_refused(client_in, world, bills):
    Vehicle.objects.filter(pk=bills["mo41"].pk).update(current_branch=None)
    response = add_bill(client_in, world, bills)
    assert "Vehicle" in [e["field"] for e in response.json()["errors"]]


def test_times_must_fall_in_the_business_day_and_in_order(client_in, world, bills):
    today = at(0, world=world)
    outside = add_bill(client_in, world, bills, bill_end=full_stamp(today)).json()["errors"]
    assert "Start time" in [e["field"] for e in outside]

    yesterday = at(-1, world=world)
    backwards = add_bill(client_in, world, bills, bill_start=stamp(yesterday),
                         bill_end=stamp(yesterday - datetime.timedelta(minutes=5))).json()["errors"]
    assert "Return time" in [e["field"] for e in backwards]


def test_times_are_on_the_entrys_date_and_after_midnight_is_the_same_business_day(client_in, world, bills):
    """The drawer sends the time only; before the day start is the next morning."""
    CompanyConfig.objects.update_or_create(company=world["company"],
                                           defaults={"report_day_start": datetime.time(4)})
    assert add_bill(client_in, world, bills, bill_start="23:30", bill_end="01:30").json()["ok"] is True

    order = Order.objects.get()
    day = at(-1, world=world)
    assert order.start_time == day.replace(hour=23, minute=30)
    assert order.completed_at == (day + datetime.timedelta(days=1)).replace(hour=1, minute=30)
    assert order.items.get().run_minutes == 120


def test_no_availability_check_on_the_vehicle(client_in, world, bills):
    """Owner, 18 Dec 2026: the vehicle may have been on other orders at the time."""
    order_screens.make_order(world, bills, "ADC1-1", day=-1)             # MO 41 still active on an order
    assert add_bill(client_in, world, bills).json()["ok"] is True


# -- Where it shows ------------------------------------------------------------------------


def test_the_operator_app_never_sees_it(client_in, world, bills):
    add_bill(client_in, world, bills)
    order = Order.objects.get()

    assert order not in services.station_changes(world["adc1"], None)[0]
    assert services.recent_invoices(world["adc1"]) == []
    assert services.invoice_at_station(world["adc1"], order_id=order.pk) is None
    with pytest.raises(services.OrderRefused):
        services.order_at_station(world["adc1"], sync_id=order.pk)


def test_order_and_invoice_screens_show_it_as_a_web_bill(client_in, world, bills):
    add_bill(client_in, world, bills)
    order = Order.objects.get()

    assert client_in.get(f"/rental/order/{order.pk}/").status_code == 200
    assert b"Web (suspense)" in client_in.get("/rental/order/list/").content
    detail = client_in.get(f"/rental/suspense/{SuspenseEntry.objects.get().pk}/")
    assert detail.status_code == 200 and b"SUSADC1000001" in detail.content


def test_cancel_invoice_voids_it_and_reopens_the_entry(client_in, world, bills, user):
    """User, 18 Dec 2026: the entry goes back to Open, so it can be billed again."""
    add_bill(client_in, world, bills)
    order = Order.objects.get()
    user.scope = UserScope.SYSTEM
    order_requests.cancel_settled(user, order.pk, "Entered twice")

    order.refresh_from_db()
    assert order.status == OrderStatus.CANCELLED and order.invoice.is_void
    entry = SuspenseEntry.objects.get()
    assert (entry.status, entry.bill, entry.resolved_at, entry.resolution_remarks) == (
        SuspenseStatus.OPEN, None, None, "")
    assert "Bill SUSADC1000001 cancelled" in entry.remarks and "Entered twice" in entry.remarks

    again = post(client_in, SAVE, {**bill_data(world, bills), "pk": str(entry.pk)}).json()
    assert again["ok"] is True, again
    entry.refresh_from_db()
    assert entry.status == SuspenseStatus.RESOLVED and entry.bill.order_no == "SUSADC1000002"


def test_a_cancelled_bill_never_reaches_a_tablet(client_in, world, bills, user):
    add_bill(client_in, world, bills)
    order = Order.objects.get()
    user.scope = UserScope.SYSTEM
    order_requests.cancel_settled(user, order.pk, "Entered twice")

    for _source, queryset in order_requests._station_sources(world["adc1"], None):
        assert not queryset.filter(order=order).exists()
    assert api.order_details_for([order.pk], zone_for(world["company"])) == {}


# -- Printing ------------------------------------------------------------------------------


@pytest.mark.parametrize("phone", ["55 111 2222", "50 123 4567"])         # a new phone / Ahmed's
def test_the_invoice_previews_prints_and_opens(client_in, world, bills, phone):
    add_bill(client_in, world, bills, bill_phone=phone)
    invoice = Invoice.objects.get()

    for url in (f"/rental/invoice/{invoice.pk}/receipt/", f"/rental/invoice/{invoice.pk}/print/",
                f"/rental/invoice/{invoice.pk}/"):
        response = client_in.get(url)
        assert response.status_code == 200, url
        assert b"SUSADC1000001" in response.content


def test_the_order_history_describes_the_bill(client_in, world, bills):
    add_bill(client_in, world, bills)
    html = client_in.get(f"/rental/order/{Order.objects.get().pk}/").content.decode()
    assert "Suspense bill · AED 105" in html and "Settled · Net AED 105" in html
    assert "None" not in html.split("History", 1)[-1]


# -- Confirm with the invoice first --------------------------------------------------------


def test_the_preview_shows_the_invoice_and_keeps_nothing(client_in, world, bills):
    body = post(client_in, PREVIEW, bill_data(world, bills)).json()

    assert body["ok"] is True and body["bill_no"] == "SUSADC1000001"
    assert "SUSADC1000001" in body["html"] and "Walk-in Guest" in body["html"]
    assert not (SuspenseEntry.objects.exists() or Order.objects.exists() or Invoice.objects.exists()
                or Payment.objects.exists())
    assert add_bill(client_in, world, bills).json()["ok"] is True
    assert Order.objects.get().order_no == "SUSADC1000001"          # the number was not used up


def test_the_preview_refuses_what_the_save_would(client_in, world, bills):
    body = post(client_in, PREVIEW, bill_data(world, bills, bill_phone="")).json()
    assert body["ok"] is False and "Phone" in [e["field"] for e in body["errors"]]
    unticked = post(client_in, PREVIEW, bill_data(world, bills, add_bill=False)).json()
    assert unticked["ok"] is False and not SuspenseEntry.objects.exists()


# -- Elsewhere -----------------------------------------------------------------------------


def test_a_bill_is_never_a_suspected_order(client_in, world, bills, user):
    add_bill(client_in, world, bills)
    tablet = order_screens.make_order(world, bills, "ADC1-1", day=-1)

    day = at(-1, world=world).date()
    assert list(suspense.orders_for_day(user, world["adc1"], day)) == [tablet]


def test_calibration_ignores_the_bills_typed_times(client_in, world, bills):
    add_bill(client_in, world, bills)
    day = at(-1, world=world)
    away = calibration._away_intervals([bills["mo41"].pk], day - datetime.timedelta(hours=1),
                                       day + datetime.timedelta(hours=2))
    assert away == {}


# -- The database keeps tablet bills whole -------------------------------------------------


def test_a_tablet_order_still_needs_its_device_and_customer(world, bills):
    with pytest.raises(IntegrityError), transaction.atomic():
        Order.objects.create(id=uuid7(), company=world["company"], branch=world["adc1"], device=None,
                             customer=bills["ahmed"], order_no="X-1", booked_at=at(world=world),
                             start_time=at(world=world))
    with pytest.raises(IntegrityError), transaction.atomic():
        Order.objects.create(id=uuid7(), company=world["company"], branch=world["adc1"], device=bills["tablet"],
                             customer=None, order_no="X-2", booked_at=at(world=world), start_time=at(world=world))
