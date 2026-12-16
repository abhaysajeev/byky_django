"""Card Discount time windows (owner, 15 Dec 2026): the page's save, its
lists and the window a claim shows. The device side is test_time_windows_api."""

import datetime
from decimal import Decimal

import pytest
from django.db import IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext

from apps.discount import api, services
from apps.discount.models import CardDiscount, CardDiscountWindow, ClaimStatus
from apps.discount.tests.conftest import make_claim, make_discount, make_order, post
from apps.discount.tests.test_card_discount import SAVE, errors, payload

WEEKDAYS = [0, 1, 2, 3, 4]


def window(weekdays=WEEKDAYS, start="18:00", end="20:00", percent="30", **extra):
    return {"weekdays": weekdays, "from_time": start, "to_time": end, "percent": percent, **extra}


def saved(client_in, world, **overrides):
    body = post(client_in, SAVE, payload(world, **overrides)).json()
    assert body["ok"] is True, body
    return CardDiscount.objects.get(pk=body["pk"])


def rows(discount):
    return [(w.weekdays, f"{w.from_time:%H:%M}", f"{w.to_time:%H:%M}", str(w.discount_percent))
            for w in discount.windows.all()]


# -- Save ---------------------------------------------------------------------------


def test_days_and_a_window_save_together(client_in, world):
    discount = saved(client_in, world, windows=[window()])
    assert discount.days.count() == 7
    assert rows(discount) == [(WEEKDAYS, "18:00", "20:00", "30.00")]


def test_windows_only_saves_with_no_days(client_in, world):
    discount = saved(client_in, world, day_mode="none", all_days=False,
                     windows=[window(list(range(7)), "07:00", "09:00", "10")])
    assert not discount.days.exists()
    assert rows(discount) == [(list(range(7)), "07:00", "09:00", "10.00")]


def test_no_day_and_no_window_is_refused(client_in, world):
    response = post(client_in, SAVE, payload(world, day_mode="none", windows=[]))
    assert response.status_code == 400
    assert ("Time windows", "Add at least one time window.") in errors(response)
    assert not CardDiscount.objects.exists()


@pytest.mark.parametrize("bad, message", [
    (window(start="20:00", end="18:00"), "Window 1: To must be after From (no window runs past midnight)."),
    (window(start="18:00", end="18:00"), "Window 1: To must be after From (no window runs past midnight)."),
    (window(start="6pm"), "Window 1: enter From and To as HH:MM."),
    (window(weekdays=[]), "Window 1: choose at least one day."),
    (window(weekdays=[7]), "Window 1: choose at least one day."),
    (window(weekdays=[1, 1]), "Window 1: choose at least one day."),
    (window(percent="0"), "Window 1: enter a discount between 0.01 and 100."),
    (window(percent="100.5"), "Window 1: enter a discount between 0.01 and 100."),
])
def test_a_bad_window_is_refused(client_in, world, bad, message):
    response = post(client_in, SAVE, payload(world, windows=[bad]))
    assert response.status_code == 400
    assert ("Time windows", message) in errors(response)
    assert not CardDiscount.objects.exists()


def test_windows_overlapping_on_a_shared_day_are_refused(client_in, world):
    response = post(client_in, SAVE, payload(world, windows=[
        window(WEEKDAYS, "18:00", "20:00"), window([0], "19:00", "21:00", "35")]))
    assert response.status_code == 400
    assert ("Time windows", "Mon 18:00–20:00 overlaps 19:00–21:00.") in errors(response)


def test_back_to_back_and_other_days_are_not_overlaps(client_in, world):
    discount = saved(client_in, world, windows=[
        window(WEEKDAYS, "18:00", "20:00"), window(WEEKDAYS, "20:00", "22:00", "20"),
        window([5, 6], "18:00", "20:00", "40")])
    assert len(rows(discount)) == 3


def test_an_edit_keeps_unchanged_window_ids_and_drops_the_rest(client_in, world):
    discount = saved(client_in, world, windows=[window(), window([5, 6], "10:00", "12:00", "15")])
    evening, morning = discount.windows.order_by("-from_time")
    post(client_in, SAVE, payload(world, pk=discount.pk, windows=[
        window(id=evening.pk, percent="32"), window([6], "07:00", "08:00", "5")]))
    ids = set(discount.windows.values_list("pk", flat=True))
    assert evening.pk in ids and morning.pk not in ids and len(ids) == 2
    evening.refresh_from_db()
    assert evening.discount_percent == Decimal("32.00")


def test_an_id_of_another_discount_creates_a_new_window(client_in, world):
    first = saved(client_in, world, windows=[window()])
    theirs = first.windows.get()
    other = make_discount(world["our"]["grade"], start=datetime.date(2027, 1, 1), end=datetime.date(2027, 1, 31))
    post(client_in, SAVE, payload(world, pk=other.pk, valid_from="2027-01-01", valid_to="2027-01-31",
                                  windows=[window(id=theirs.pk)]))
    assert first.windows.get().pk == theirs.pk
    assert other.windows.get().pk != theirs.pk


def test_the_database_refuses_a_window_ending_before_it_starts(world):
    discount = make_discount(world["our"]["grade"])
    with pytest.raises(IntegrityError), transaction.atomic():
        CardDiscountWindow.objects.create(card_discount=discount, weekdays=[0], from_time=datetime.time(20),
                                          to_time=datetime.time(18), discount_percent=Decimal("10"))
    with pytest.raises(IntegrityError), transaction.atomic():
        CardDiscountWindow.objects.create(card_discount=discount, weekdays=[], from_time=datetime.time(8),
                                          to_time=datetime.time(9), discount_percent=Decimal("10"))


def test_the_list_says_windows(client_in, world):
    saved(client_in, world, windows=[window(), window([5, 6], "10:00", "12:00")])
    saved(client_in, world, card_grade=world["our"]["grade"].pk, valid_from="2027-01-01", valid_to="2027-01-31",
          day_mode="none", windows=[window()])
    html = client_in.get("/discount/card-discount/list/").content.decode()
    assert "All days · 15% · +2 time windows" in html
    assert "Time windows only · 1" in html


def test_the_edit_page_carries_the_windows(client_in, world):
    discount = saved(client_in, world, day_mode="none", windows=[window()])
    html = client_in.get(f"/discount/card-discount/{discount.pk}/edit/").content.decode()
    assert '"windows_only": true' in html
    assert f'"id": {discount.windows.get().pk}' in html and '"from_time": "18:00"' in html
    assert 'data-scr-modal="cd-window"' in html


def test_window_days_label():
    assert services.window_days_label(list(range(7))) == "Every day"
    assert services.window_days_label([0, 1, 2, 3, 4]) == "Mon–Fri"
    assert services.window_days_label([0, 2, 5]) == "Mon · Wed · Sat"


def test_the_list_query_count_does_not_grow_with_windows(world):
    first = make_discount(world["our"]["grade"])
    with CaptureQueriesContext(connection) as before:
        api.card_types_json(world["ours"])
    for n in range(3):
        CardDiscountWindow.objects.create(card_discount=first, weekdays=[n], from_time=datetime.time(8),
                                          to_time=datetime.time(9), discount_percent=Decimal("5"))
    with CaptureQueriesContext(connection) as after:
        api.card_types_json(world["ours"])
    assert len(after) == len(before)


def test_the_claim_screens_show_the_window(client_in, world):
    discount = make_discount(world["our"]["grade"])
    win = CardDiscountWindow.objects.create(card_discount=discount, weekdays=list(range(7)),
                                            from_time=datetime.time(18), to_time=datetime.time(20),
                                            discount_percent=Decimal("15"))
    customer = world["our"]["customer"]
    claim = make_claim(discount, customer, status=ClaimStatus.REDEEMED, branch=world["our"]["branch"],
                       order=make_order(customer, order_no="ORD-W1"), card_discount_window=win,
                       window_from_time=win.from_time, window_to_time=win.to_time)
    assert "18:00–20:00" in client_in.get(f"/discount/approval/{claim.pk}/").content.decode()
    assert "18:00–20:00" in client_in.get("/discount/redemption/list/").content.decode()
    export = b"".join(client_in.get("/discount/redemption/export/").streaming_content).decode()
    header, row = export.lstrip("\ufeff").splitlines()[:2]
    assert header.endswith(",Time Window") and row.endswith(",18:00–20:00")
