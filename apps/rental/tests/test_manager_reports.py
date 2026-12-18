"""The manager app's masters and reports (apps/rental/manager_api.py,
apps/rental/reports.py): states and stations, collections per state and per
station (settled orders by settle day), and the orders booked in a range with
a status summary -- narrowed by state, station, vehicle type and vehicle --
and the vehicle type and vehicle masters."""

import datetime

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.company.models import Branch, BranchType, Location, State
from apps.crew.models import Designation, DutyRoster, Employee
from apps.fleet.models import Category, Vehicle, VehicleType
from apps.rental import credit_notes, reports
from apps.rental.models import Invoice, InvoiceItem, Order, OrderItem, OrderItemStatus, OrderStatus
from apps.rental.tests import test_order_requests as rq
from apps.rental.tests.test_order_return import RETURN, back
from core.enums import ApprovalStatus
from core.ids import uuid7
from core.models import User

call, shape, booking = rq.call, rq.shape, rq.booking
world, token, fresh_throttle, shop, manager = rq.world, rq.token, rq.fresh_throttle, rq.shop, rq.manager
bill, return_all, SETTLE = rq.bill, rq.return_all, rq.SETTLE

STATES = "/api/v1/manager/states"
BRANCHES = "/api/v1/manager/branches"
LOCATIONS = "/api/v1/manager/locations"
BY_STATE = "/api/v1/manager/reports/collections/states"
BY_BRANCH = "/api/v1/manager/reports/collections/branches"
DUBAI_ZONE = datetime.timezone(datetime.timedelta(hours=4))
ORDERS = "/api/v1/manager/reports/orders"
CATEGORIES = "/api/v1/manager/categories"
TYPES = "/api/v1/manager/vehicle-types"
VEHICLES = "/api/v1/manager/vehicles/list"
APPROVED = ApprovalStatus.APPROVED
DAY = {"from_date": "2026-10-02", "to_date": "2026-10-02"}


@pytest.fixture
def dubai(world):
    """A second state: one active station and one closed."""
    adc1 = world["adc1"]
    state = State.objects.create(country=adc1.location.country, short_code="DXB", name="Dubai")
    location = Location.objects.create(country=adc1.location.country, state=state, short_code="CRK", name="Creek")

    def station(code, name, active=True):
        return Branch.objects.create(company=world["company"], location=location, short_code=code, name=name,
                                     branch_type=BranchType.STATION, is_active=active)

    return {"state": state, "open": station("CPG1", "Creek Park Gate 1"),
            "closed": station("CPG9", "Creek Park Old", active=False)}


def book(client, world, shop, token, vehicles=("mo41", "dc02"), number=231, **overrides):
    data = booking(world, shop, number=number, **overrides)
    data["items"] = [{**data["items"][0], "sync_id": str(uuid7()), "vehicle_id": shop[code].pk}
                     for code in vehicles]
    data["payments"] = [{**data["payments"][0], "sync_id": str(uuid7()), "amount": "100.00"}]
    assert call(client, rq.orders.BOOK, data, token=token).json()["code"] == "ok"
    return data


@pytest.fixture
def settled(client, world, token, shop):
    """Booked and settled on 2 Oct: lines 110.000, net 110.000."""
    data = book(client, world, shop, token)
    return_all(client, token, data)
    assert call(client, SETTLE, bill(data, shop), token=token).json()["code"] == "ok"
    return data


def get(client, manager, url, **request_data):
    body = call(client, url, request_data, token=manager).json()
    assert body["code"] == "ok", body
    return body["data"]


# -- Masters ------------------------------------------------------------------------


def test_states_are_those_with_active_stations(client, world, manager, dubai):
    rows = get(client, manager, STATES)["states"]

    assert [(r["name"], r["branch_count"]) for r in rows] == [("Abu Dhabi", 2), ("Dubai", 1)]
    assert shape(rows[0]) == shape(reports_sample("_STATES_SAMPLE")["states"][0])


def test_branches_are_the_active_stations_optionally_of_one_state(client, world, manager, dubai):
    everything = get(client, manager, BRANCHES)["branches"]
    in_dubai = get(client, manager, BRANCHES, state_id=dubai["state"].pk)["branches"]

    assert [b["name"] for b in everything] == ["Abu Dhabi Corniche 1", "Abu Dhabi Corniche 2", "Creek Park Gate 1"]
    assert [(b["branch_id"], b["state"]) for b in in_dubai] == [(dubai["open"].pk, "Dubai")]


def test_another_companys_stations_are_not_listed(client, world, manager):
    names = [b["name"] for b in get(client, manager, BRANCHES)["branches"]]

    assert "Elsewhere" not in names and len(names) == 2


@pytest.mark.parametrize("url", [STATES, BRANCHES, LOCATIONS, CATEGORIES, TYPES, VEHICLES, BY_STATE, BY_BRANCH, ORDERS])
def test_an_operator_token_is_refused(client, token, url):
    assert call(client, url, {}, token=token).json()["code"] == "wrong_channel"


# -- Collections ----------------------------------------------------------------------


def test_collections_per_state_count_settled_orders_on_their_settle_day(client, world, token, manager, shop,
                                                                       settled, dubai):
    book(client, world, shop, token, vehicles=("mo42",), number=232)            # running: not a collection

    data = get(client, manager, BY_STATE, **DAY)

    assert [(s["name"], s["orders"], s["net_amount"], s["credit_notes"]) for s in data["states"]] == [
        ("Abu Dhabi", 1, "110.000", "0.000"), ("Dubai", 0, "0.000", "0.000")]
    assert data["total"] == {"orders": 1, "net_amount": "110.000", "credit_notes": "0.000"}
    assert shape(data) == shape(reports_sample("_BY_STATE_SAMPLE"))
    empty = get(client, manager, BY_STATE, from_date="2026-10-03", to_date="2026-10-09")
    assert empty["total"]["orders"] == 0


def test_credit_notes_are_shown_beside_the_net_not_taken_off(client, world, manager, settled):
    invoice = Invoice.objects.get()
    credit_notes.issue_directly(User.objects.get(username="opr001"), invoice.pk, [world["company"].pk], "20")

    data = get(client, manager, BY_STATE, **DAY)

    assert (data["total"]["net_amount"], data["total"]["credit_notes"]) == ("110.000", "20.000")


def test_collections_per_station_of_one_state(client, world, manager, settled, dubai):
    Invoice.objects.update(branch=dubai["closed"])         # a closed station that sold: still counted

    data = get(client, manager, BY_BRANCH, state_id=dubai["state"].pk, **DAY)

    assert [(b["name"], b["orders"], b["net_amount"]) for b in data["branches"]] == [
        ("Creek Park Old", 1, "110.000")]                 # Creek Park Gate 1 sold nothing: not listed
    assert data["total"]["net_amount"] == "110.000"
    assert get(client, manager, BY_BRANCH, state_id=world["adc1"].location.state_id, **DAY)["total"] == {
        "orders": 0, "net_amount": "0.000", "credit_notes": "0.000",
        "total_card_payment": "0.000", "total_cash_payment": "0.000"}


def test_one_state_carries_card_and_cash(client, world, manager, settled):
    """Owner, 29 Oct 2026: card and cash payments per station and in the total.
    The settled order took 100.000 cash at booking and 10.000 by card at settle."""
    data = get(client, manager, BY_BRANCH, state_id=world["adc1"].location.state_id, **DAY)

    [sold] = [b for b in data["branches"] if b["orders"]]
    assert (sold["net_amount"], sold["card_payment"], sold["cash_payment"]) == ("110.000", "10.000", "100.000")
    assert "states" not in data
    assert shape(data) == shape(reports_sample("_BY_BRANCH_SAMPLE"))


def test_no_state_groups_every_station_under_its_state(client, world, manager, settled, dubai):
    """Owner, 29 Oct 2026: without state_id, every station under its state, a
    summary per state (the total's keys), states highest first, then the total."""
    data = get(client, manager, BY_BRANCH, **DAY)

    assert (data["state_id"], "branches" in data) == (None, False)
    # Owner, 15 Dec 2026: only stations that sold -- Corniche 2 and both Dubai
    # stations sold nothing, so they and the Dubai state are left out.
    assert [(s["name"], [b["name"] for b in s["branches"]]) for s in data["states"]] == [
        ("Abu Dhabi", ["Abu Dhabi Corniche 1"])]
    [abu_dhabi] = data["states"]
    assert abu_dhabi["summary"] == data["total"] == {
        "orders": 1, "net_amount": "110.000", "credit_notes": "0.000",
        "total_card_payment": "10.000", "total_cash_payment": "100.000"}
    assert shape(data) == shape(reports_sample("_BY_STATE_AND_BRANCH_SAMPLE"))


def test_grouped_states_order_by_net_and_add_up_to_the_total(client, world, manager, settled, dubai):
    Invoice.objects.update(branch=dubai["closed"])         # a closed station that sold: listed, under Dubai

    data = get(client, manager, BY_BRANCH, **DAY)

    # Owner, 15 Dec 2026: only stations that sold -- Abu Dhabi and Creek Park Gate 1 sold nothing now
    assert [s["name"] for s in data["states"]] == ["Dubai"]
    assert [b["name"] for b in data["states"][0]["branches"]] == ["Creek Park Old"]
    assert data["total"]["net_amount"] == "110.000"
    assert sum(s["summary"]["orders"] for s in data["states"]) == data["total"]["orders"]


# -- Collections filters: station, category, vehicle type (owner, 29 Oct 2026) --------------

NULLS = {"credit_notes": None, "card_payment": None, "cash_payment": None}
NULL_TOTALS = {"credit_notes": None, "total_card_payment": None, "total_cash_payment": None}


@pytest.fixture
def split(world, shop, settled):
    """The settled bill: MO 41 a Monaco billed 50.000, DC 02 a Berg billed
    60.000; both types in category Byky, and a Karts category with neither."""
    Vehicle.objects.filter(pk=shop["dc02"].pk).update(vehicle_type=world["berg"])
    InvoiceItem.objects.filter(order_item__vehicle=shop["mo41"]).update(total_amount="50.000")
    InvoiceItem.objects.filter(order_item__vehicle=shop["dc02"]).update(total_amount="60.000")
    karts = Category.objects.create(company=world["company"], category_code="KRT", category_name="Karts")
    return {"byky": world["monaco"].category, "karts": karts}


def adc1_row(data):
    return next(b for b in data["branches"] if b["name"] == "Abu Dhabi Corniche 1")


def test_no_filter_echoes_nulls_and_keeps_the_whole_order(client, world, manager, settled):
    data = get(client, manager, BY_BRANCH, state_id=world["adc1"].location.state_id, **DAY)

    assert (data["branch_id"], data["category_id"], data["vehicle_type_id"]) == (None, None, None)
    assert (adc1_row(data)["net_amount"], adc1_row(data)["credit_notes"], adc1_row(data)["card_payment"]) == (
        "110.000", "0.000", "10.000")


def test_a_vehicle_type_is_its_share_with_nulls_for_the_bill(client, world, manager, split):
    state = world["adc1"].location.state_id
    monaco = get(client, manager, BY_BRANCH, state_id=state, vehicle_type_id=world["monaco"].pk, **DAY)
    berg = get(client, manager, BY_BRANCH, state_id=state, vehicle_type_id=world["berg"].pk, **DAY)

    assert adc1_row(monaco) == {"branch_id": world["adc1"].pk, "code": "ADC1", "name": "Abu Dhabi Corniche 1",
                                "orders": 1, "net_amount": "50.000", **NULLS}
    assert (adc1_row(berg)["orders"], adc1_row(berg)["net_amount"]) == (1, "60.000")
    assert monaco["total"] == {"orders": 1, "net_amount": "50.000", **NULL_TOTALS}
    assert monaco["vehicle_type_id"] == world["monaco"].pk
    assert [b["name"] for b in monaco["branches"]] == ["Abu Dhabi Corniche 1"]     # Corniche 2 rented none


def test_a_category_is_the_share_of_its_types(client, world, manager, split):
    state = world["adc1"].location.state_id
    byky = get(client, manager, BY_BRANCH, state_id=state, category_id=split["byky"].pk, **DAY)
    karts = get(client, manager, BY_BRANCH, state_id=state, category_id=split["karts"].pk, **DAY)
    mismatched = get(client, manager, BY_BRANCH, state_id=state, category_id=split["karts"].pk,
                     vehicle_type_id=world["monaco"].pk, **DAY)

    assert byky["total"] == {"orders": 1, "net_amount": "110.000", **NULL_TOTALS}
    assert karts["total"] == mismatched["total"] == {"orders": 0, "net_amount": "0.000", **NULL_TOTALS}


def test_grouped_by_state_with_a_type_uses_the_share(client, world, manager, split, dubai):
    data = get(client, manager, BY_BRANCH, vehicle_type_id=world["berg"].pk, **DAY)

    [abu_dhabi] = data["states"]                           # Dubai rented no Berg: not listed
    assert abu_dhabi["summary"] == data["total"] == {"orders": 1, "net_amount": "60.000", **NULL_TOTALS}
    assert abu_dhabi["branches"] == [{"branch_id": world["adc1"].pk, "code": "ADC1",
                                      "name": "Abu Dhabi Corniche 1", "orders": 1, "net_amount": "60.000", **NULLS}]
    assert shape(data) == shape(reports_sample("_BY_SHARE_SAMPLE"))


def test_a_replaced_vehicle_is_not_billed_so_adds_nothing(client, world, manager, split):
    InvoiceItem.objects.filter(order_item__vehicle__vehicle_type=world["berg"]).delete()   # not on the bill

    data = get(client, manager, BY_BRANCH, vehicle_type_id=world["berg"].pk, **DAY)

    assert data["total"] == {"orders": 0, "net_amount": "0.000", **NULL_TOTALS}


def test_one_station(client, world, manager, settled, dubai):
    grouped = get(client, manager, BY_BRANCH, branch_id=world["adc1"].pk, **DAY)
    flat = get(client, manager, BY_BRANCH, state_id=world["adc1"].location.state_id, branch_id=world["adc1"].pk,
               **DAY)
    elsewhere = get(client, manager, BY_BRANCH, state_id=dubai["state"].pk, branch_id=world["adc1"].pk, **DAY)

    assert [(s["name"], [b["name"] for b in s["branches"]]) for s in grouped["states"]] == [
        ("Abu Dhabi", ["Abu Dhabi Corniche 1"])]
    assert [b["name"] for b in flat["branches"]] == ["Abu Dhabi Corniche 1"]
    assert flat["total"]["net_amount"] == "110.000" and flat["branch_id"] == world["adc1"].pk
    assert (elsewhere["branches"], elsewhere["total"]["orders"]) == ([], 0)


def test_a_station_of_another_company_is_unknown_to_collections(client, world, manager):
    elsewhere = Branch.objects.create(company=world["other"], location=world["adc1"].location, short_code="OTH1",
                                      name="Elsewhere", branch_type=BranchType.STATION)

    body = call(client, BY_BRANCH, {"branch_id": elsewhere.pk, **DAY}, token=manager).json()

    assert body["code"] == "unknown_branch"


def test_states_collections_are_unchanged_by_the_new_filters(client, world, manager, split):
    data = get(client, manager, BY_STATE, vehicle_type_id=world["berg"].pk, **DAY)

    assert data["total"] == {"orders": 1, "net_amount": "110.000", "credit_notes": "0.000"}


def test_categories_are_the_companys_active_approved_ones(client, world, manager, split):
    Category.objects.filter(pk=split["byky"].pk).update(approval_status=APPROVED)
    Category.objects.filter(pk=split["karts"].pk).update(approval_status=APPROVED, is_active=False)
    Category.objects.create(company=world["company"], category_code="PND", category_name="Pending")
    Category.objects.create(company=world["other"], category_code="OTH", category_name="Theirs",
                            approval_status=APPROVED)

    rows = get(client, manager, CATEGORIES)["categories"]

    assert rows == [{"category_id": split["byky"].pk, "code": split["byky"].category_code,
                     "name": split["byky"].category_name}]
    assert shape(rows[0]) == shape(reports_sample("_CATEGORIES_SAMPLE")["categories"][0])


@pytest.mark.parametrize(("dates", "field"), [
    ({"from_date": "2026-10-05", "to_date": "2026-10-01"}, "to_date"),
    ({"to_date": "2026-10-01"}, "from_date"),
    ({"from_date": "2026-10-01", "to_date": "01-10-2026"}, "to_date"),
], ids=["to-before-from", "missing", "wrong-format"])
def test_the_dates_are_checked(client, manager, dates, field):
    body = call(client, BY_STATE, dates, token=manager).json()

    assert body["code"] == "invalid_request" and field in body["data"]["errors"]


# -- Order details ------------------------------------------------------------------------


def statuses(client, manager, world, **extra):
    data = get(client, manager, ORDERS, branch_id=world["adc1"].pk, **DAY, **extra)
    return data, [o["order_status"] for o in data["orders"]]


def test_an_order_moves_through_the_statuses(client, world, token, manager, shop):
    data = book(client, world, shop, token)
    assert statuses(client, manager, world)[1] == ["running"]

    call(client, RETURN, back(data, 1), token=token)
    assert statuses(client, manager, world)[1] == ["partially_received"]

    call(client, RETURN, back(data, 0), token=token)
    assert statuses(client, manager, world)[1] == ["awaiting_settlement"]

    call(client, SETTLE, bill(data, shop, subtotal="100.000", tax_amount="4.762", net_amount="100.000",
                              payments=[]), token=token)
    report, found = statuses(client, manager, world)
    assert found == ["received"]
    [order] = report["orders"]
    assert (order["amount"], order["invoice_no"], order["end_time"], order["duration_minutes"]) == (
        "100.000", data["order_no"], "2026-10-02 17:00:00", 60)

    Order.objects.update(status=OrderStatus.CANCELLED)
    assert statuses(client, manager, world)[1] == ["cancelled"]


def test_the_summary_counts_the_whole_range_and_the_filter_narrows_the_list(client, world, token, manager, shop):
    first = book(client, world, shop, token, vehicles=("mo41",), number=231)
    book(client, world, shop, token, vehicles=("dc02",), number=232)
    call(client, RETURN, back(first, 0), token=token)

    report, found = statuses(client, manager, world, order_status="running")

    assert report["summary"] == {"all": 2, "running": 1, "replaced": 0, "partially_received": 0,
                                 "replaced_partially_received": 0, "awaiting_settlement": 1, "received": 0,
                                 "replaced_received": 0, "cancelled": 0}
    assert found == ["running"] and report["total_orders"] == 1


def test_a_running_order_shows_its_lines_payments_and_money_so_far(client, world, token, manager, shop):
    data = book(client, world, shop, token)
    call(client, RETURN, back(data, 1), token=token)

    report = get(client, manager, ORDERS, branch_id=world["adc1"].pk, **DAY)

    [order] = report["orders"]
    assert (order["order_no"], order["customer_name"], order["station_name"]) == (
        data["order_no"], "Ahmed Al Mansoori", "Abu Dhabi Corniche 1")
    assert (order["amount"], order["advance_paid"], order["end_time"], order["invoice_no"]) == (
        "100.000", "100.000", "2026-10-02 17:00:00", None)
    assert sorted((v["vehicle_name"], v["vehicle_status"]) for v in order["vehicles"]) == [
        ("DC 02", "returned"), ("MO 41", "running")]
    assert [(p["mode"], p["kind"], p["amount"]) for p in order["payments"]] == [("Cash", "advance", "100.000")]
    assert shape(report) == shape(reports_sample("_ORDERS_SAMPLE")) | {"orders": shape(report)["orders"]}


def test_orders_are_chosen_by_booking_day(client, world, token, manager, shop):
    book(client, world, shop, token)

    later = get(client, manager, ORDERS, branch_id=world["adc1"].pk, from_date="2026-10-03",
                to_date="2026-10-03")

    assert (later["total_orders"], later["summary"]["all"]) == (0, 0)


def test_a_station_of_another_company_is_unknown(client, world, manager):
    elsewhere = Branch.objects.create(company=world["other"], location=world["adc1"].location, short_code="OTH1",
                                      name="Elsewhere", branch_type=BranchType.STATION)

    body = call(client, ORDERS, {"branch_id": elsewhere.pk, **DAY}, token=manager).json()

    assert body["code"] == "unknown_branch"


def test_the_list_is_paged_and_a_page_costs_the_same(client, world, token, manager, shop, monkeypatch):
    for number, vehicle in enumerate(("mo41", "dc02", "mo42"), start=231):
        book(client, world, shop, token, vehicles=(vehicle,), number=number)
    monkeypatch.setattr(reports, "PAGE_SIZE", 1)

    def page(n):
        with CaptureQueriesContext(connection) as queries:
            data = get(client, manager, ORDERS, branch_id=world["adc1"].pk, page=n, **DAY)
        return data, len(queries)

    first, cost_one = page(1)
    monkeypatch.setattr(reports, "PAGE_SIZE", 3)
    everything, cost_three = page(1)

    assert (first["pages"], len(first["orders"]), first["total_orders"]) == (3, 1, 3)
    assert len(everything["orders"]) == 3
    assert cost_three == cost_one          # lines, payments, credit notes: one query each per page


def test_the_report_endpoints_are_in_the_api_docs(client, db):
    schema = client.get("/api/schema/").content.decode()
    for path in ("states", "branches", "categories", "vehicle-types", "vehicles/list", "reports/collections/states",
                 "reports/collections/branches", "reports/orders"):
        assert f"/api/v1/{{app}}/{path}" in schema, path


# -- Order filters: state, station, vehicle type, vehicle ----------------------------------

ECHOED = ("state_id", "branch_id", "branch_name", "vehicle_type_id", "vehicle_id")


def report(client, manager, **filters):
    return get(client, manager, ORDERS, **DAY, **filters)


def numbers(data):
    return sorted(o["order_no"] for o in data["orders"])


@pytest.fixture
def spread(client, world, token, shop, dubai):
    """Three orders on 2 Oct: MO 41 + DC 02 (DC 02 back) and MO 42 at Corniche 1
    (Abu Dhabi), and DC 02 again, moved to Creek Park Gate 1 (Dubai). DC 02 is
    a Berg; the rest Monacos."""
    Vehicle.objects.filter(pk=shop["dc02"].pk).update(vehicle_type=world["berg"])
    both = book(client, world, shop, token, vehicles=("mo41", "dc02"), number=231)
    alone = book(client, world, shop, token, vehicles=("mo42",), number=232)
    call(client, RETURN, back(both, 1), token=token)
    creek = book(client, world, shop, token, vehicles=("dc02",), number=233)
    Order.objects.filter(order_no=creek["order_no"]).update(branch=dubai["open"])
    return {"both": both["order_no"], "alone": alone["order_no"], "creek": creek["order_no"]}


def every(spread):
    return sorted([spread["both"], spread["alone"], spread["creek"]])


def test_no_filter_is_every_station_each_row_with_its_own(client, manager, spread):
    data = report(client, manager)

    assert numbers(data) == every(spread)
    assert (data["summary"]["all"], data["total_orders"]) == (3, 3)
    assert {o["order_no"]: o["station_name"] for o in data["orders"]}[spread["creek"]] == "Creek Park Gate 1"
    assert {key: data[key] for key in ECHOED} == dict.fromkeys(ECHOED)


def test_a_state_is_its_stations_orders(client, world, manager, spread, dubai):
    in_dubai = report(client, manager, state_id=dubai["state"].pk)
    in_abu_dhabi = report(client, manager, state_id=world["adc1"].location.state_id)

    assert (numbers(in_dubai), in_dubai["summary"]["all"], in_dubai["state_id"]) == (
        [spread["creek"]], 1, dubai["state"].pk)
    assert numbers(in_abu_dhabi) == sorted([spread["both"], spread["alone"]])


def test_a_station_outside_the_state_finds_nothing(client, world, manager, spread, dubai):
    data = report(client, manager, state_id=dubai["state"].pk, branch_id=world["adc1"].pk)

    assert (data["orders"], data["summary"]["all"], data["total_orders"]) == ([], 0, 0)
    assert (data["branch_id"], data["branch_name"]) == (world["adc1"].pk, "Abu Dhabi Corniche 1")


def test_a_vehicle_type_counts_each_order_once(client, world, token, manager, shop, spread):
    Vehicle.objects.filter(pk=shop["mo42"].pk).update(vehicle_type=world["berg"])
    # MO 42 and DC 02 back, free to go out again (Creek's order is not the tablet's station to return).
    OrderItem.objects.filter(order__order_no__in=[spread["alone"], spread["creek"]]).update(
        status=OrderItemStatus.RETURNED)
    two_bergs = book(client, world, shop, token, vehicles=("dc02", "mo42"), number=234)

    bergs = report(client, manager, vehicle_type_id=world["berg"].pk)
    monacos = report(client, manager, vehicle_type_id=world["monaco"].pk, branch_id=world["adc1"].pk)

    assert numbers(bergs) == sorted([*every(spread), two_bergs["order_no"]])
    assert (bergs["summary"]["all"], bergs["total_orders"]) == (4, 4)
    assert numbers(monacos) == [spread["both"]]
    lines = {v["vehicle_name"]: (v["vehicle_id"], v["vehicle_type_id"])
             for o in bergs["orders"] for v in o["vehicles"]}
    assert lines["DC 02"] == (shop["dc02"].pk, world["berg"].pk)


def test_a_vehicle_finds_its_orders_and_a_vehicle_of_another_type_nothing(client, world, manager, shop, spread):
    dc02 = report(client, manager, vehicle_id=shop["dc02"].pk)
    mismatched = report(client, manager, vehicle_id=shop["dc02"].pk, vehicle_type_id=world["monaco"].pk)

    assert numbers(dc02) == sorted([spread["both"], spread["creek"]])
    assert (dc02["vehicle_id"], mismatched["orders"], mismatched["summary"]["all"]) == (shop["dc02"].pk, [], 0)


def test_a_replaced_vehicle_still_finds_its_order(client, manager, shop, spread):
    OrderItem.objects.filter(order__order_no=spread["alone"]).update(status=OrderItemStatus.REPLACED)

    assert numbers(report(client, manager, vehicle_id=shop["mo42"].pk)) == [spread["alone"]]


def test_the_summary_follows_the_filters_and_the_status_narrows_only_the_list(client, manager, shop, spread):
    Order.objects.filter(order_no=spread["creek"]).update(status=OrderStatus.CANCELLED)

    data = report(client, manager, vehicle_id=shop["dc02"].pk, order_status="cancelled")

    assert (data["summary"]["all"], data["summary"]["partially_received"], data["summary"]["cancelled"]) == (
        2, 1, 1)
    assert (numbers(data), data["total_orders"]) == ([spread["creek"]], 1)


def test_another_companys_vehicle_finds_nothing(client, world, manager, shop, spread):
    theirs = Vehicle.objects.create(company=world["other"], vehicle_code="T1", vehicle_name="T1",
                                    vehicle_type=world["their_type"], uom=shop["mo41"].uom, approval_status=APPROVED)

    data = report(client, manager, vehicle_id=theirs.pk, vehicle_type_id=world["their_type"].pk)

    assert (data["orders"], data["summary"]["all"]) == ([], 0)


# -- Vehicle masters -------------------------------------------------------------------


@pytest.fixture
def fleet(world, shop):
    """Every type approved; DC 02 a Berg, MO 42 still waiting for approval,
    MO 99 retired, and another company's T1."""
    VehicleType.objects.update(approval_status=APPROVED)
    Vehicle.objects.filter(pk=shop["dc02"].pk).update(vehicle_type=world["berg"])
    Vehicle.objects.filter(pk=shop["mo42"].pk).update(approval_status=ApprovalStatus.PENDING)
    Vehicle.objects.filter(pk=shop["away"].pk).update(is_active=False)
    Vehicle.objects.create(company=world["other"], vehicle_code="T1", vehicle_name="T1",
                           vehicle_type=world["their_type"], uom=shop["mo41"].uom, approval_status=APPROVED)
    return shop


def test_vehicle_types_are_the_companys_active_approved_types(client, world, manager, fleet):
    VehicleType.objects.filter(pk=world["berg"].pk).update(is_active=False)
    karts = Category.objects.create(company=world["company"], category_code="KRT", category_name="Karts")
    drift = VehicleType.objects.create(company=world["company"], category=karts, brand=world["monaco"].brand,
                                       vehicle_type_name="Drift", approval_status=APPROVED)
    VehicleType.objects.create(company=world["company"], category=karts, brand=world["monaco"].brand,
                               vehicle_type_name="Pending Kart")

    rows = get(client, manager, TYPES)["vehicle_types"]
    in_karts = get(client, manager, TYPES, category_id=karts.pk)["vehicle_types"]

    assert [r["name"] for r in rows] == ["Drift", "Monaco"]
    assert in_karts == [{"vehicle_type_id": drift.pk, "name": "Drift", "category_id": karts.pk,
                         "category": "Karts"}]
    assert shape(rows[0]) == shape(reports_sample("_VEHICLE_TYPES_SAMPLE")["vehicle_types"][0])
    assert get(client, manager, TYPES, category_id=999999)["vehicle_types"] == []


def test_vehicles_are_the_companys_active_approved_vehicles(client, world, manager, fleet):
    data = get(client, manager, VEHICLES)
    bergs = get(client, manager, VEHICLES, vehicle_type_id=world["berg"].pk)["vehicles"]

    assert [v["vehicle_name"] for v in data["vehicles"]] == ["DC 02", "MO 41"]
    assert (data["page"], data["pages"], data["total_vehicles"]) == (1, 1, 2)
    assert bergs == [{"vehicle_id": fleet["dc02"].pk, "vehicle_name": "DC 02",
                      "identifier": Vehicle.objects.get(pk=fleet["dc02"].pk).identifier,
                      "vehicle_type_id": world["berg"].pk, "vehicle_type": "Berg"}]
    assert shape(data) == shape(reports_sample("_VEHICLES_SAMPLE")) | {"vehicles": shape(data)["vehicles"]}
    assert get(client, manager, VEHICLES, vehicle_type_id=999999)["vehicles"] == []


@pytest.mark.parametrize("term", ["mo 4", "MO 41", "{identifier}"])
def test_vehicles_are_searched_by_name_code_and_identifier(client, manager, fleet, term):
    identifier = Vehicle.objects.get(pk=fleet["mo41"].pk).identifier

    rows = get(client, manager, VEHICLES, search=f" {term.format(identifier=identifier.lower())} ")["vehicles"]

    assert [v["vehicle_name"] for v in rows] == ["MO 41"]


def test_vehicles_are_paged(client, manager, fleet, monkeypatch):
    monkeypatch.setattr(reports, "PAGE_SIZE", 1)

    second = get(client, manager, VEHICLES, page=2)

    assert ([v["vehicle_name"] for v in second["vehicles"]], second["pages"], second["total_vehicles"]) == (
        ["MO 41"], 2, 2)


def reports_sample(name):
    from apps.rental import manager_api
    return getattr(manager_api, name)


# -- Vehicle master (owner, 18 Nov 2026) -------------------------------------------------------

MASTER = "/api/v1/manager/vehicles"     # shares the operator app's path (apps/fleet/api.py)


def test_the_master_lists_every_vehicle_at_the_active_stations(client, world, token, manager, shop, dubai):
    mo41 = shop["mo41"]
    mo41.rfid_epc = "E2806894000050ABCDEF"
    mo41.save()
    parked_at_closed = Vehicle.objects.create(company=world["company"], vehicle_code="OLD 1", vehicle_name="OLD 1",
                                              vehicle_type=world["monaco"], uom=mo41.uom,
                                              current_branch=dubai["closed"], approval_status=APPROVED)
    book(client, world, shop, token, vehicles=("dc02",))                    # DC 02 out on rent

    data = get(client, manager, MASTER)
    rows = {v["vehicle_id"]: v for v in data["vehicles"]}
    assert parked_at_closed.pk not in rows                                  # closed station: left out
    expected = {mo41.pk, shop["dc02"].pk, shop["mo42"].pk, shop["away"].pk}
    assert expected <= set(rows) and data["total_vehicles"] == len(rows)
    row = rows[mo41.pk]
    assert (row["vehicle_code"], row["vehicle_name"], row["rfid_epc"]) == ("MO 41", "MO 41", "E2806894000050ABCDEF")
    assert row["vehicle_identifier"] == mo41.identifier and row["vehicle_type"] == world["monaco"].vehicle_type_name
    assert row["branch"]["branch_id"] == world["adc1"].pk and row["branch"]["state"] == "Abu Dhabi"
    assert (row["on_rent"], rows[shop["dc02"].pk]["on_rent"]) == (False, True)
    assert shape(row) == shape(reports_sample("_MASTER_SAMPLE")["vehicles"][0])
    assert set(data) == {"vehicles", "page", "pages", "page_size", "total_vehicles"}


def test_the_master_is_filtered_and_paged(client, world, manager, shop):
    shop["mo42"].rfid_epc = "E28000AA77"
    shop["mo42"].save()
    at_adc2 = get(client, manager, MASTER, branch_id=world["adc2"].pk)["vehicles"]
    assert [v["vehicle_id"] for v in at_adc2] == [shop["away"].pk]
    by_tag = get(client, manager, MASTER, search=" aa77 ")["vehicles"]
    assert [v["vehicle_id"] for v in by_tag] == [shop["mo42"].pk]
    in_state = get(client, manager, MASTER, state_id=world["adc1"].location.state_id)["total_vehicles"]
    assert in_state == get(client, manager, MASTER)["total_vehicles"]
    first = get(client, manager, MASTER, page_size=2)
    assert (len(first["vehicles"]), first["pages"]) == (2, -(-first["total_vehicles"] // 2))
    refused = call(client, MASTER, {"page_size": 5000}, token=manager).json()
    assert refused["code"] == "invalid_request"


def test_the_operator_token_on_the_manager_path_is_refused_and_its_own_path_is_unchanged(client, token, shop):
    assert call(client, MASTER, {}, token=token).json()["code"] == "wrong_channel"
    own = call(client, "/api/v1/operator/vehicles", {}, token=token).json()
    assert own["code"] == "ok" and "categories" in own["data"]          # the station's nested list, as before


def test_the_master_is_in_the_api_docs(client, db):
    schema = client.get("/api/schema/").content.decode()
    assert "/api/v1/{app}/vehicles/master" not in schema and "vehicle master" in schema


# -- Owner, 15 Dec 2026 ---------------------------------------------------------------


def rostered(world, branch, on="2026-10-02", day_type="working", code="RST1"):
    """One employee's roster day at `branch` (owner, 17 Dec 2026: rostered stations are listed)."""
    designation, _ = Designation.objects.get_or_create(company=branch.company, code="CASH",
                                                       defaults={"title": "Cashier"})
    employee, _ = Employee.objects.get_or_create(company=branch.company, employee_code=code,
                                                 defaults={"first_name": code, "designation": designation})
    working = day_type == "working"
    day = datetime.date.fromisoformat(on)
    shift = {"shift1_start": datetime.datetime.combine(day, datetime.time(9), DUBAI_ZONE),
             "shift1_end": datetime.datetime.combine(day, datetime.time(17), DUBAI_ZONE)} if working else {}
    return DutyRoster.objects.create(employee=employee, date=day, day_type=day_type,
                                     role="cashier" if working else "", branch=branch if working else None,
                                     **shift)


def test_a_station_that_sold_nothing_is_not_listed_unless_rostered(client, world, manager, settled, dubai):
    flat = get(client, manager, BY_BRANCH, state_id=world["adc1"].location.state_id, **DAY)
    empty = get(client, manager, BY_BRANCH, state_id=dubai["state"].pk, **DAY)
    nowhere = get(client, manager, BY_BRANCH, from_date="2026-11-01", to_date="2026-11-01")

    assert [b["name"] for b in flat["branches"]] == ["Abu Dhabi Corniche 1"]
    assert (empty["branches"], empty["total"]["net_amount"]) == ([], "0.000")
    assert (nowhere["states"], nowhere["total"]["orders"]) == ([], 0)


def test_a_rostered_station_that_sold_nothing_is_listed_with_zeros(client, world, manager, settled, dubai):
    rostered(world, dubai["open"])
    sold = get(client, manager, BY_BRANCH, **DAY)                            # before: Abu Dhabi only

    flat = get(client, manager, BY_BRANCH, state_id=dubai["state"].pk, **DAY)
    grouped = get(client, manager, BY_BRANCH, **DAY)

    zero = {"branch_id": dubai["open"].pk, "code": "CPG1", "name": "Creek Park Gate 1", "orders": 0,
            "net_amount": "0.000", "credit_notes": "0.000", "card_payment": "0.000", "cash_payment": "0.000"}
    assert flat["branches"] == [zero]
    assert flat["total"]["orders"] == 0 and flat["total"]["net_amount"] == "0.000"
    by_state = {s["name"]: [b["name"] for b in s["branches"]] for s in grouped["states"]}
    assert by_state["Dubai"] == ["Creek Park Gate 1"]
    assert "Abu Dhabi Corniche 1" in [b["name"] for s in grouped["states"] for b in s["branches"]]
    assert grouped["total"] == sold["total"]                                 # a zero row adds nothing
    rows = [b for s in grouped["states"] for b in s["branches"]]
    assert sum(r["orders"] for r in rows) == grouped["total"]["orders"]


def test_off_days_leave_and_days_outside_the_range_do_not_list_a_station(client, world, manager, settled, dubai):
    rostered(world, dubai["open"], day_type="week_off", code="RST1")
    rostered(world, dubai["open"], day_type="sick_leave", code="RST2")
    rostered(world, dubai["open"], on="2026-10-03", code="RST3")             # the day after the range

    data = get(client, manager, BY_BRANCH, state_id=dubai["state"].pk, **DAY)
    week = get(client, manager, BY_BRANCH, state_id=dubai["state"].pk,
               from_date="2026-10-02", to_date="2026-10-03")

    assert data["branches"] == []
    assert [b["name"] for b in week["branches"]] == ["Creek Park Gate 1"]    # in range: listed


def test_another_companys_rostered_station_is_not_listed(client, world, manager, settled):
    adc1 = world["adc1"]
    theirs = Branch.objects.create(company=world["other"], location=adc1.location, short_code="OTH1",
                                   name="Their Station", branch_type=BranchType.STATION)
    rostered(world, theirs, code="OTH9")

    names = [b["name"] for s in get(client, manager, BY_BRANCH, **DAY)["states"] for b in s["branches"]]

    assert "Their Station" not in names


def test_a_free_order_or_a_credit_note_keeps_a_station_listed(client, world, manager, settled):
    Invoice.objects.update(net_amount="0.000")                        # a complimentary bill: still an order

    data = get(client, manager, BY_BRANCH, state_id=world["adc1"].location.state_id, **DAY)

    assert [(b["name"], b["orders"], b["net_amount"]) for b in data["branches"]] == [
        ("Abu Dhabi Corniche 1", 1, "0.000")]


def test_with_a_type_only_stations_that_rented_it_are_listed(client, world, manager, split):
    karts = VehicleType.objects.create(company=world["company"], category=split["karts"], brand=world["monaco"].brand,
                                       vehicle_type_name="Kart")

    berg = get(client, manager, BY_BRANCH, vehicle_type_id=world["berg"].pk, **DAY)
    kart = get(client, manager, BY_BRANCH, vehicle_type_id=karts.pk, **DAY)

    assert [b["name"] for s in berg["states"] for b in s["branches"]] == ["Abu Dhabi Corniche 1"]
    assert (kart["states"], kart["total"]["orders"]) == ([], 0)


def test_with_a_type_a_rostered_station_that_rented_none_is_not_listed(client, world, manager, split, dubai):
    rostered(world, dubai["open"])

    berg = get(client, manager, BY_BRANCH, vehicle_type_id=world["berg"].pk, **DAY)

    assert [b["name"] for s in berg["states"] for b in s["branches"]] == ["Abu Dhabi Corniche 1"]


def masters(client, manager, url, key, **request_data):
    return sorted(row["name"] for row in get(client, manager, url, **request_data)[key])


def test_categories_and_types_follow_where_the_vehicles_are_now(client, world, manager, shop, split, dubai):
    """A vehicle's station is its current branch (out on rent or not)."""
    Category.objects.filter(pk__in=[split["byky"].pk, split["karts"].pk]).update(approval_status=APPROVED)
    VehicleType.objects.filter(pk__in=[world["monaco"].pk, world["berg"].pk]).update(approval_status=APPROVED)
    Vehicle.objects.filter(pk=shop["dc02"].pk).update(current_branch=dubai["open"], approval_status=APPROVED)
    Vehicle.objects.exclude(pk=shop["dc02"].pk).update(approval_status=APPROVED)
    in_dubai, abu_dhabi = dubai["state"].pk, world["adc1"].location.state_id
    byky = split["byky"].category_name

    assert masters(client, manager, CATEGORIES, "categories") == sorted([byky, "Karts"])   # no filter: the master
    assert masters(client, manager, CATEGORIES, "categories", state_id=in_dubai) == [byky]
    assert masters(client, manager, TYPES, "vehicle_types") == ["Berg", "Monaco"]
    assert masters(client, manager, TYPES, "vehicle_types", state_id=in_dubai) == ["Berg"]
    assert masters(client, manager, TYPES, "vehicle_types", branch_id=dubai["open"].pk) == ["Berg"]
    assert masters(client, manager, TYPES, "vehicle_types", state_id=abu_dhabi) == ["Monaco"]
    assert masters(client, manager, TYPES, "vehicle_types", state_id=abu_dhabi, branch_id=dubai["open"].pk) == []
    assert masters(client, manager, TYPES, "vehicle_types", branch_id=dubai["closed"].pk) == []
    creek, corniche = dubai["open"].location_id, world["adc1"].location_id
    assert masters(client, manager, TYPES, "vehicle_types", location_id=creek) == ["Berg"]
    assert masters(client, manager, CATEGORIES, "categories", location_id=corniche) == [byky]
    assert masters(client, manager, TYPES, "vehicle_types", location_id=corniche, branch_id=dubai["open"].pk) == []
    assert masters(client, manager, TYPES, "vehicle_types", category_id=split["karts"].pk, state_id=in_dubai) == []

    Vehicle.objects.filter(pk=shop["dc02"].pk).update(is_active=False)          # an inactive vehicle is at none
    assert masters(client, manager, CATEGORIES, "categories", branch_id=dubai["open"].pk) == []


def test_locations_are_those_with_active_stations(client, world, manager, dubai):
    Branch.objects.create(company=world["other"], location=Location.objects.create(
        country=world["adc1"].location.country, state=dubai["state"], short_code="THR", name="Theirs"),
        short_code="OTH9", name="Their Gate", branch_type=BranchType.STATION)
    creek = dubai["open"].location

    rows = get(client, manager, LOCATIONS)["locations"]
    in_dubai = get(client, manager, LOCATIONS, state_id=dubai["state"].pk)["locations"]

    at_corniche = Branch.objects.filter(company=world["company"], location=world["adc1"].location,
                                        is_active=True).count()
    # Creek's closed station is not counted; the other company's location is not listed
    assert [(r["name"], r["branch_count"]) for r in rows] == [("Corniche", at_corniche), ("Creek", 1)]
    assert rows[1] == {"location_id": creek.pk, "code": "CRK", "name": "Creek", "state_id": dubai["state"].pk,
                       "state": "Dubai", "branch_count": 1}
    assert [r["location_id"] for r in in_dubai] == [creek.pk]
    assert shape(rows[0]) == shape(reports_sample("_LOCATIONS_SAMPLE")["locations"][0])


def test_branches_carry_their_location_and_filter_by_it(client, world, manager, dubai):
    creek = dubai["open"].location_id

    rows = get(client, manager, BRANCHES)["branches"]
    in_creek = get(client, manager, BRANCHES, location_id=creek)["branches"]

    assert {r["name"]: r["location_id"] for r in rows}["Creek Park Gate 1"] == creek
    assert [r["name"] for r in in_creek] == ["Creek Park Gate 1"]
