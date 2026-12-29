"""Rent Summary's and Consolidated's added filters (client, 22 Nov 2026):
payment mode, discount type, order status, vehicles, customer and order, and
on Rent Summary the cashier and the tablet -- plus Clear's business-day
defaults. On the settled 231 of test_money_reports (100.000 cash + 10.000
card), with 232 running and 233 cancelled beside it for Consolidated."""

from decimal import Decimal

import pytest

from apps.company.models import PaymentMode
from apps.fleet.models import Vehicle
from apps.rental import credit_notes
from apps.rental.models import DiscountSource, Invoice
from apps.reports.common import Share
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


# -- A vehicle filter's share of each bill (owner, 17 Dec 2026) ----------------------
# The settled 231: MO 41 fare 60.000 and DC 02 fare 50.000 (110.000), net 110.000
# with 5.240 VAT inside, 100.000 cash + 10.000 card.


@pytest.mark.parametrize("amount", ["10.000", "5.240", "0.001", "-0.250", "0.000", "1234.567"])
def test_a_share_split_adds_back_to_the_amount_to_the_fils(amount):
    weights, amount = [Decimal("60"), Decimal("40"), Decimal("7")], Decimal(amount)
    parts = [Share(weights, [i == n for i in range(3)], 3).of(amount) for n in range(3)]
    assert sum(parts) == amount
    assert Share(weights, [True, True, True], 3).of(amount) == amount


def test_split_modes_add_up_to_the_collected_share_and_back_to_each_mode():
    """Three bikes, 100 paid as 33.34 / 33.33 / 33.33 at 2 decimals: rounding each
    mode on its own would drift a fils from the bike's collected share."""
    paid = {"cash": Decimal("33.34"), "card": Decimal("33.33"), "tap": Decimal("33.33"), "upi": Decimal(0),
            "other": Decimal(0)}
    bikes = [Share([Decimal(1)] * 3, [i == n for i in range(3)], 2) for n in range(3)]
    parts = [b.of_modes(paid) for b in bikes]
    for bike, part in zip(bikes, parts, strict=True):
        assert sum(part.values()) == bike.of(Decimal("100.00"))
    for mode, amount in paid.items():
        assert sum(p[mode] for p in parts) == amount
    # card in, cash back: each keeps its own column and sign
    assert bikes[0].of_modes({"cash": Decimal("-6"), "card": Decimal("30")}) == {"cash": Decimal("-2"),
                                                                                "card": Decimal("10")}


def test_a_share_with_no_fare_splits_equally_and_no_match_is_zero():
    assert Share([Decimal(0), Decimal(0)], [True, False], 3).of(Decimal("10.000")) == Decimal("5.000")
    assert Share([Decimal(60)], [False], 3).of(Decimal("10.000")) == Decimal("0.000")
    assert Share([], [], 3).of(Decimal("10.000")) == Decimal("0.000")


def test_rent_summary_by_vehicle_shows_its_share_and_the_payment_modes(web, world, shop, settled):
    Vehicle.objects.filter(pk=shop["dc02"].pk).update(vehicle_type=world["berg"])

    picked = data(web, "rent-summary", vehicle_type=world["berg"].pk)

    assert orders(picked) == 1
    [row] = [r["cells"] for r in picked["rows"] if r["kind"] == "data"]
    assert (row["net"], row["credit"], row["actual"]) == ("50.000", "0.000", "50.000")       # 50 of 110
    # 100 cash + 10 card, by 50 of 110 (client, 29 Dec 2026)
    assert [row[k] for k in ("pay_cash", "pay_card", "pay_tap", "pay_upi")] == ["45.455", "4.545", "0.000", "0.000"]
    grand = picked["rows"][-1]["cells"]
    assert (grand["net"], grand["pay_cash"]) == ("50.000", "45.455")
    assert "pay_other" not in [c["key"] for c in picked["columns"]]
    assert picked["note"] == ""
    assert orders(data(web, "rent-summary", category=world["berg"].category_id)) == 1


def test_each_vehicles_share_adds_back_to_the_whole_bill(web, world, shop, settled):
    credit_notes.issue_directly(User.objects.get(username="opr001"), Invoice.objects.get().pk,
                                [world["company"].pk], "20")
    Vehicle.objects.filter(pk=shop["dc02"].pk).update(vehicle_type=world["berg"])
    mo41 = Vehicle.objects.get(vehicle_code="MO 41").vehicle_type_id
    assert mo41 != world["berg"].pk

    def row(**filters):
        [r] = [r["cells"] for r in data(web, "rent-summary", **filters)["rows"] if r["kind"] == "data"]
        return r

    dc, mo, whole = row(vehicle_type=world["berg"].pk), row(vehicle_type=mo41), row()
    assert (dc["credit"], mo["credit"]) == ("9.091", "10.909")              # 20 by 50 : 60, to the fils
    for key in ("net", "credit", "actual", "pay_cash", "pay_card"):
        assert Decimal(dc[key]) + Decimal(mo[key]) == Decimal(whole[key]), key
    assert whole["pay_cash"] == "100.000"                                    # no filter: as before


def test_rent_summary_by_one_picked_vehicle(web, world, shop, settled):
    """Vehicle No picks one exact vehicle (client, 22 Dec 2026): its share of the bill."""
    def row(**filters):
        rows = [r["cells"] for r in data(web, "rent-summary", **filters)["rows"] if r["kind"] == "data"]
        return rows[0] if rows else None

    dc, mo = row(vehicle=shop["dc02"].pk), row(vehicle=shop["mo41"].pk)
    assert (dc["net"], mo["net"]) == ("50.000", "60.000")                    # 50 and 60 of 110
    assert (dc["pay_cash"], mo["pay_cash"]) == ("45.455", "54.545")
    assert row(vehicle=Vehicle.objects.get(vehicle_code="MO 42").pk) is None   # not on any settled bill
    assert row(vehicle="KB 16")["pay_cash"] == "100.000"                     # not an id: ignored, as All


def test_rent_summary_page_offers_the_vehicle_pick_list(web, world, shop, settled):
    page = web.get("/reports/rent-summary/", {"vehicle": shop["dc02"].pk})
    html = page.content.decode()
    assert page.status_code == 200
    assert 'id="rpt-opts-vehicle"' in html and "data-rpt-combo" in html
    assert f'name="vehicle" value="{shop["dc02"].pk}"' in html
    assert f'value="{shop["dc02"].vehicle_name} — {shop["dc02"].vehicle_code}"' in html
    scope = data(web, "rent-summary", vehicle=shop["dc02"].pk)["scope"]
    assert any(shop["dc02"].vehicle_name in part for part in scope)          # "Vehicle No : DC 02"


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


def test_consolidated_by_vehicle_type_shows_its_share_of_the_settled_bill(web, world, shop, mixed):
    Vehicle.objects.filter(pk=shop["dc02"].pk).update(vehicle_type=world["berg"])
    mo41 = Vehicle.objects.get(vehicle_code="MO 41").vehicle_type_id

    def money_cells(**filters):
        rows = [r["cells"] for r in data(web, "consolidated", **filters)["rows"] if r["kind"] == "data"]
        return {k: sum(Decimal(r[k]) for r in rows) for k in ("bill", "tax", "net", "actual", "pay_cash", "pay_card")}

    dc = money_cells(vehicle_type=world["berg"].pk)
    mo = money_cells(vehicle_type=mo41)
    whole = money_cells()

    assert (dc["net"], dc["tax"], dc["bill"]) == (Decimal("50.000"), Decimal("2.382"), Decimal("47.618"))
    for key in dc:
        assert dc[key] + mo[key] == whole[key], key
    assert (dc["pay_cash"], dc["pay_card"]) == (Decimal("45.455"), Decimal("4.545"))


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
