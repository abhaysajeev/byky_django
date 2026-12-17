"""Package fixes from QA testing (owner's decisions, 7 Dec 2026).

- Time slabs say *when* like a fare special price: every day, selected days or
  one date -- and never overlap one another.
- Package calendars start today; a date already saved may stay.
- A promotion row never costs more than a normal ride, and a package price is
  never 0.
- A Quantity promotion gives something free: a free row or a selectable list.
- The tablet gets each slab's kind and days (additive; `weekday` deprecated).
"""

import datetime

import pytest

from apps.fare import package_device, package_payload, package_services
from apps.fare.models import PackageTimeSlab
from apps.fare.package_services import PAST_DATE, Invalid
from apps.fare.tests.conftest import D, make_fare
from apps.fare.tests.test_package_services import (  # noqa: F401 -- fares_to_pick is an autouse fixture
    data,
    fares_to_pick,
    fields,
    item,
    pick,
    quantity,
    reload,
    slab,
)
from core.enums import ApprovalStatus

FRIDAY, SATURDAY, SUNDAY = 4, 5, 6


def messages(error):
    return [e["message"] for e in error.value.errors]


def with_slabs(world, *rows):
    return data(world, time_slab_applicable=True, time_slabs=list(rows))


# -- Time slabs: kinds -------------------------------------------------------------------


def test_each_kind_saves_and_comes_back(world, user):
    package = package_services.save_package(user, with_slabs(
        world,
        slab("t1", **{"from": "08:00", "to": "09:00"}),
        slab("t2", kind="selected_days", weekdays=[SUNDAY, FRIDAY]),
        slab("t3", kind="single_date", on_date="2026-03-04", **{"from": "13:00", "to": "14:00"}),
    ))
    sent = package_payload.serialise(reload(package))["time_slabs"]
    assert [(r["kind"], r["weekdays"], r["on_date"], r["from"], r["to"]) for r in sent] == [
        ("every_day", [], "", "08:00", "09:00"),
        ("selected_days", [FRIDAY, SUNDAY], "", "10:00", "12:00"),
        ("single_date", [], "2026-03-04", "13:00", "14:00"),
    ]


@pytest.mark.parametrize("row, message", [
    (slab("t1", kind=""), "Choose when this applies."),
    (slab("t1", kind="selected_days", weekdays=[]), "Choose at least one day."),
    (slab("t1", kind="selected_days", weekdays=[9]), "A day could not be read."),
    (slab("t1", kind="single_date", on_date="2027-02-01"), "Must be inside the package's dates."),
])
def test_a_slab_that_cannot_say_when_is_refused(world, user, row, message):
    with pytest.raises(Invalid) as error:
        package_services.save_package(user, with_slabs(world, row))
    assert message in messages(error)


def test_a_single_date_needs_its_date(world, user):
    with pytest.raises(Invalid) as error:
        package_services.save_package(user, with_slabs(world, slab("t1", kind="single_date", on_date="")))
    assert any(f.endswith("Date") for f in fields(error))


# -- Time slabs: overlap (#4) -------------------------------------------------------------


@pytest.mark.parametrize("first, second", [
    (slab("a"), slab("b", kind="selected_days", weekdays=[FRIDAY], **{"from": "11:00", "to": "13:00"})),
    (slab("a", kind="selected_days", weekdays=[FRIDAY, SATURDAY]),
     slab("b", kind="selected_days", weekdays=[SATURDAY, SUNDAY])),
    (slab("a", kind="selected_days", weekdays=[FRIDAY]),            # 6 Mar 2026 is a Friday
     slab("b", kind="single_date", on_date="2026-03-06")),
    (slab("a", kind="single_date", on_date="2026-03-06"), slab("b", kind="single_date", on_date="2026-03-06")),
    (slab("a"), slab("b")),                                         # the same day added twice
])
def test_slabs_that_can_meet_are_refused(world, user, first, second):
    with pytest.raises(Invalid) as error:
        package_services.save_package(user, with_slabs(world, first, second))
    assert any(m.startswith("Overlaps row 1 (") for m in messages(error))


@pytest.mark.parametrize("first, second", [
    (slab("a"), slab("b", **{"from": "12:00", "to": "14:00"})),     # touching, not overlapping
    (slab("a", kind="selected_days", weekdays=[FRIDAY]), slab("b", kind="selected_days", weekdays=[SATURDAY])),
    (slab("a", kind="selected_days", weekdays=[SATURDAY]),
     slab("b", kind="single_date", on_date="2026-03-06")),          # a Friday
    (slab("a", kind="single_date", on_date="2026-03-06"), slab("b", kind="single_date", on_date="2026-03-07")),
])
def test_slabs_that_never_meet_are_allowed(world, user, first, second):
    package = package_services.save_package(user, with_slabs(world, first, second))
    assert package.time_slabs.count() == 2


# -- Dates from today (#7) ----------------------------------------------------------------


def test_a_new_package_cannot_start_in_the_past(world, user, monkeypatch):
    monkeypatch.setattr(package_services, "_today", lambda company: D(2026, 6, 1))
    with pytest.raises(Invalid) as error:
        package_services.save_package(user, data(world, valid_from="2026-05-31"))
    assert ("Valid From", PAST_DATE) in [(e["field"], e["message"]) for e in error.value.errors]


def test_a_new_past_slab_date_is_refused(world, user, monkeypatch):
    package = package_services.save_package(user, data(world))       # runs over 2026
    monkeypatch.setattr(package_services, "_today", lambda company: D(2026, 6, 1))
    sent = package_payload.serialise(reload(package))
    sent.update(time_slab_applicable=True, time_slabs=[slab("t1", kind="single_date", on_date="2026-05-31")])
    with pytest.raises(Invalid) as error:
        package_services.save_package(user, sent)
    assert PAST_DATE in messages(error)


def test_saved_past_dates_may_stay_on_edit(world, user, monkeypatch):
    package = package_services.save_package(user, with_slabs(
        world, slab("t1", kind="single_date", on_date="2026-03-06")))
    monkeypatch.setattr(package_services, "_today", lambda company: D(2026, 6, 1))
    sent = package_payload.serialise(reload(package))
    sent["package_name"] = "Renamed"
    assert package_services.save_package(user, sent).package_name == "Renamed"

    sent = package_payload.serialise(reload(package))
    sent["time_slabs"][0]["on_date"] = "2026-03-13"                 # moved, still past: refused
    with pytest.raises(Invalid) as error:
        package_services.save_package(user, sent)
    assert PAST_DATE in messages(error)


# -- Prices against the normal fare (#8, #9) ---------------------------------------------
# The fixtures' fare: AED 50.00 for 30 minutes.


@pytest.mark.parametrize("promotion_type, value, message", [
    ("package_price", "50.01", "Higher than the normal fare (AED 50.00). A package price must not cost more "
                               "than a normal ride."),
    ("package_price", "0", package_payload.ZERO_PRICE),
    ("amount", "50.01", "The discount is more than the normal fare (AED 50.00)."),
    ("percentage", "100.01", "A discount cannot be more than 100%."),
])
def test_a_row_dearer_than_a_normal_ride_is_refused(world, user, promotion_type, value, message):
    with pytest.raises(Invalid) as error:
        package_services.save_package(user, data(
            world, promotion_type=promotion_type, items=[item("n1", world["monaco"].pk, value=value)]))
    assert message in messages(error)


@pytest.mark.parametrize("promotion_type, value", [
    ("package_price", "50.00"), ("amount", "50.00"), ("percentage", "100"),
])
def test_up_to_the_normal_fare_is_allowed(world, user, promotion_type, value):
    package = package_services.save_package(user, data(
        world, promotion_type=promotion_type, items=[item("n1", world["monaco"].pk, value=value)]))
    assert package.items.count() == 1


def test_the_lowest_fitting_fare_is_the_limit(world, user):
    make_fare(world, branches=[world["adc1"]], base_fare="40.00",
              approval_status=ApprovalStatus.APPROVED, is_active=True)
    with pytest.raises(Invalid) as error:
        package_services.save_package(user, data(
            world, promotion_type="package_price", items=[item("n1", world["monaco"].pk, value="45.00")]))
    assert any("(AED 40.00)" in m for m in messages(error))


# -- Quantity gives something free (#10) -------------------------------------------------


def test_a_quantity_promotion_with_nothing_free_is_refused(world, user):
    with pytest.raises(Invalid) as error:
        package_services.save_package(user, quantity(world))
    assert package_payload.NEEDS_FREE in messages(error)


def test_a_free_row_or_a_selectable_list_is_enough(world, user):
    free_row = package_services.save_package(user, quantity(world, items=[
        item("n1", world["monaco"].pk, value=None), item("f1", world["monaco"].pk, value="1", is_free=True)]))
    assert free_row.items.filter(is_free=True).exists()
    selectable = package_services.save_package(user, quantity(
        world, package_code="PROMO2", free_item_selectable=True, free_items_selectable_count=1,
        selectable_items=[pick("s1", world["berg"].pk)]))
    assert selectable.selectable_items.count() == 1


# -- The normal fare reaches the form (#5) -----------------------------------------------


def test_fare_choices_carry_the_normal_price(world, user):
    [choice] = [c for c in package_services.fare_choices(user) if c["vehicle_type"] == world["monaco"].pk]
    assert {k: choice[k] for k in ("base_fare", "grace_minutes", "concurrent_interval_minutes",
                                   "concurrent_fare", "concurrent_grace_minutes")} == {
        "base_fare": "50.000", "grace_minutes": 5, "concurrent_interval_minutes": 10,
        "concurrent_fare": "10.000", "concurrent_grace_minutes": 0,
    }


# -- Tablet JSON (additive) --------------------------------------------------------------


@pytest.mark.parametrize("fields_, expected", [
    ({"kind": "every_day"}, {"kind": "every_day", "weekdays": [], "on_date": None, "weekday": None}),
    ({"kind": "selected_days", "weekdays": [SUNDAY]},
     {"kind": "selected_days", "weekdays": [SUNDAY], "on_date": None, "weekday": SUNDAY}),
    ({"kind": "selected_days", "weekdays": [SUNDAY, FRIDAY]},          # several days: weekday is null
     {"kind": "selected_days", "weekdays": [FRIDAY, SUNDAY], "on_date": None, "weekday": None}),
    ({"kind": "single_date", "on_date": datetime.date(2026, 12, 18)},
     {"kind": "single_date", "weekdays": [], "on_date": "2026-12-18", "weekday": None}),
])
def test_the_tablet_gets_kind_and_days(fields_, expected):
    slab_row = PackageTimeSlab(pk=7, from_time=datetime.time(10), to_time=datetime.time(12), **fields_)
    assert package_device._slab_json(slab_row) == {"slab_id": 7, **expected, "start": "10:00", "end": "12:00"}
