"""Rent Summary's and Consolidated's added filters (client, 22 Nov 2026):
payment mode, discount type, order status, vehicles, customer and order, and
on Rent Summary the cashier and the tablet -- plus Clear's business-day
defaults. On the settled 231 of test_money_reports (100.000 cash + 10.000
card), with 232 running and 233 cancelled beside it for Consolidated."""

import pytest

from apps.company.models import PaymentMode
from apps.fleet.models import Vehicle
from apps.rental.models import DiscountSource, Invoice
from apps.reports.tests import test_money_reports as money
from apps.reports.tests.helpers import data, web
from core.models import User

world, token, fresh_throttle, shop = money.world, money.token, money.fresh_throttle, money.shop
settled, dubai, book, mixed = money.settled, money.dubai, money.book, money.mixed
_ = web


def orders(d):
    return sum(r["cells"]["orders"] for r in d["rows"] if r["kind"] == "data")


# -- Rent Summary ----------------------------------------------------------------------


def test_rent_summary_by_payment_mode(web, world, settled):
    card = PaymentMode.objects.get(company=world["company"], name="Card")
    cheque = PaymentMode.objects.create(company=world["company"], name="Cheque")
    assert orders(data(web, "rent-summary", payment_mode=card.pk)) == 1
    assert orders(data(web, "rent-summary", payment_mode=cheque.pk)) == 0


@pytest.mark.parametrize(("source", "pick", "found"), [
    ("", "none", 1), ("", "card", 0), (DiscountSource.CARD, "card", 1), (DiscountSource.CARD, "none", 0),
    (DiscountSource.CARD_MANAGER, "card_manager", 1), (DiscountSource.COMPLIMENTARY, "complimentary", 1),
    (DiscountSource.MANAGER, "card_manager", 0),
])
def test_rent_summary_by_discount_type(web, settled, source, pick, found):
    Invoice.objects.update(discount_source=source)
    assert orders(data(web, "rent-summary", discount=pick)) == found


def test_rent_summary_by_cashier_and_device(web, settled):
    operator = User.objects.get(username="opr001")
    assert orders(data(web, "rent-summary", cashier=operator.pk)) == 1
    assert orders(data(web, "rent-summary", cashier=User.objects.get(username="rep.user").pk)) == 0
    assert orders(data(web, "rent-summary", device="no such tablet")) == 0
    # No customer / order filters on Rent Summary (client, 24 Nov 2026): ignored.
    assert orders(data(web, "rent-summary", customer="nobody", order_no="999")) == 1


def test_rent_summary_by_vehicle_keeps_the_whole_bill(web, world, shop, settled):
    """A bill with a vehicle of that type is kept, with its whole amounts."""
    whole = data(web, "rent-summary")
    Vehicle.objects.filter(pk=shop["dc02"].pk).update(vehicle_type=world["berg"])
    picked = data(web, "rent-summary", vehicle_type=world["berg"].pk)
    assert orders(picked) == 1 and picked["rows"] == whole["rows"]      # whole-bill amounts
    assert orders(data(web, "rent-summary", category=world["berg"].category_id)) == 1


def test_an_unknown_discount_type_is_all(web, settled):
    assert orders(data(web, "rent-summary", discount="bogus")) == 1


# -- Consolidated --------------------------------------------------------------------


@pytest.mark.parametrize(("status", "found"), [("received", 1), ("running", 1), ("cancelled", 1),
                                               ("partially_received", 0)])
def test_consolidated_by_order_status(web, mixed, status, found):
    assert orders(data(web, "consolidated", status=status)) == found


def test_consolidated_by_payment_mode_and_discount(web, world, mixed):
    card = PaymentMode.objects.get(company=world["company"], name="Card")
    assert orders(data(web, "consolidated", payment_mode=card.pk)) == 1
    Invoice.objects.update(discount_source=DiscountSource.CARD)
    assert orders(data(web, "consolidated", discount="card")) == 1


def test_consolidated_by_vehicle_type(web, world, shop, mixed):
    Vehicle.objects.filter(pk=shop["dc02"].pk).update(vehicle_type=world["berg"])
    assert orders(data(web, "consolidated", vehicle_type=world["berg"].pk)) == 1      # only 231 had DC 02
    assert orders(data(web, "consolidated", category=world["berg"].category_id)) >= 1


def test_the_filters_in_each_bar(web, settled):
    """Client, 22 and 24 Nov 2026: no customer, phone or order filters on
    Consolidated or Rent Summary; Rent Summary gains category and type."""
    page = web.get("/reports/consolidated/").content.decode()
    for name in ("payment_mode", "discount", "status", "category", "vehicle_type"):
        assert f'name="{name}"' in page, name
    assert "Card + manager discount" in page
    summary = web.get("/reports/rent-summary/").content.decode()
    for name in ("payment_mode", "discount", "category", "vehicle_type"):
        assert f'name="{name}"' in summary, name
    for report in (page, summary):
        for name in ("customer", "phone", "order_no"):
            assert f'name="{name}"' not in report, name


def test_clear_goes_back_to_the_business_day_not_the_opened_range(web, settled):
    page = web.get("/reports/rent-summary/", {"from": "2026-10-02T00:00", "to": "2026-10-02T23:59"}).content.decode()
    assert 'value="2026-10-02T00:00"' in page
    assert 'data-default="2026-10-02T00:00"' not in page


# -- Daily time window on the booking time (owner, 10 Dec 2026) ---------------------------


def _booked(world, *times):
    """Move orders 231, 232, 233 (in order) to these local booking times: (day, "HH:MM[:SS]")."""
    import datetime

    from apps.rental.models import Order
    from core.timezones import zone_for

    zone = zone_for(world["company"])
    for no, (day, clock) in zip(("231", "232", "233"), times, strict=False):
        parts = [int(x) for x in clock.split(":")]
        when = datetime.datetime(2026, 10, day, *parts, tzinfo=zone)
        Order.objects.filter(order_no__endswith=no).update(booked_at=when)


TWO_DAYS = {"from": "2026-10-02T00:00", "to": "2026-10-03T23:59"}


def test_the_window_keeps_bookings_inside_it_on_every_day(web, world, mixed):
    _booked(world, (2, "10:00"), (3, "12:00:59"), (2, "12:01"))

    window = {**TWO_DAYS, "time_from": "10:00", "time_to": "12:00"}

    assert orders(data(web, "consolidated", **window)) == 2            # 10:00 day 1, 12:00:59 day 2
    assert data(web, "rent-details", **window)["count"] == 2
    assert orders(data(web, "consolidated", **TWO_DAYS)) == 3          # no window: all three


def test_an_overnight_window_runs_past_midnight(web, world, mixed):
    _booked(world, (2, "23:30"), (3, "01:15"), (2, "12:00"))

    d = data(web, "consolidated", **TWO_DAYS, time_from="22:00", time_to="02:00")

    assert orders(d) == 2
    assert data(web, "rent-details", **TWO_DAYS, time_from="22:00", time_to="02:00")["count"] == 2


def test_half_a_window_is_ignored(web, world, mixed):
    _booked(world, (2, "10:00"), (2, "15:00"), (2, "20:00"))

    d = data(web, "consolidated", time_from="09:00")

    assert orders(d) == 3 and not any("Time window" in part for part in d["scope"])


def test_rent_summary_windows_the_booking_time_not_the_invoice_time(web, world, settled):
    _booked(world, (2, "09:00"))                                       # invoiced 17:13 the same day

    assert data(web, "rent-summary", time_from="08:30", time_to="09:30")["count"] == 1
    assert data(web, "rent-summary", time_from="17:00", time_to="18:00")["count"] == 0


def test_the_window_is_in_the_scope_line_and_the_export(web, world, settled):
    _booked(world, (2, "09:00"))

    d = data(web, "rent-summary", time_from="22:00", time_to="02:00")
    export = web.get("/reports/rent-summary/export/", {"from": "2026-10-02T00:00", "to": "2026-10-02T23:59",
                                                        "time_from": "22:00", "time_to": "02:00"})

    assert "Time window : 22:00 – 02:00" in d["scope"]
    assert "time_from=22%3A00" in d["query"] and export.status_code == 200


def test_the_time_fields_are_in_more_filters_with_their_values(web, world, settled):
    html = web.get("/reports/rent-summary/", {"time_from": "22:00", "time_to": "02:00"}).content.decode()

    start = html.index("data-rpt-more-panel")
    more = html[start:html.index("</form>", start)]
    assert more.count('type="time"') == 2 and 'value="22:00"' in more and 'value="02:00"' in more
