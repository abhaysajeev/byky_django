"""Card Discount time windows on the device side (owner, 15 Dec 2026): the
card-discounts list and the window an approval request records. Settle is in
apps/rental/tests/test_order_settle.py."""

import datetime
from decimal import Decimal

from apps.discount import api
from apps.discount.models import CardDiscountClaim, CardDiscountWindow, ClaimStatus
from apps.discount.tests import test_api as discount_api
from apps.discount.tests.conftest import make_claim

approval_data, call, fetch, request_approval, shape = (
    discount_api.approval_data, discount_api.call, discount_api.fetch, discount_api.request_approval,
    discount_api.shape)
# Fixtures, shared with test_api (the operator world, its token, its cards).
world, token, fresh_throttle = discount_api.world, discount_api.token, discount_api.fresh_throttle
usage_world, approval_world = discount_api.usage_world, discount_api.approval_world


def _window_of(discount, start=18, end=20, weekdays=None):
    return CardDiscountWindow.objects.create(card_discount=discount, weekdays=weekdays or list(range(7)),
                                             from_time=datetime.time(start), to_time=datetime.time(end),
                                             discount_percent=Decimal("15"))


def test_the_device_gets_time_windows_beside_days(client, world, token, usage_world):
    discount = usage_world["current"]
    late = CardDiscountWindow.objects.create(card_discount=discount, weekdays=[0, 1], from_time=datetime.time(20),
                                             to_time=datetime.time(22), discount_percent=Decimal("25"))
    early = CardDiscountWindow.objects.create(card_discount=discount, weekdays=[6], from_time=datetime.time(7),
                                              to_time=datetime.time(9, 30), discount_percent=Decimal("10"))
    entries = [d for t in fetch(client, token)["data"]["card_types"] for g in t["grades"] for d in g["discounts"]]
    entry = next(d for d in entries if d["card_discount_id"] == discount.pk)
    assert len(entry["days"]) == 7
    assert entry["time_windows"] == [
        {"card_discount_window_id": early.pk, "weekdays": [6], "day_names": ["Sunday"],
         "from_time": "07:00", "to_time": "09:30", "discount_percent": "10.00"},
        {"card_discount_window_id": late.pk, "weekdays": [0, 1], "day_names": ["Monday", "Tuesday"],
         "from_time": "20:00", "to_time": "22:00", "discount_percent": "25.00"},
    ]
    assert all(d["time_windows"] == [] for d in entries if d["card_discount_id"] != discount.pk)
    sample = api._CARD_DISCOUNTS_SAMPLE["card_types"][0]["grades"][0]["discounts"][0]
    assert shape(entry) == shape(sample)


def test_a_request_keeps_its_window_and_its_times(client, world, token, approval_world):
    win = _window_of(approval_world["current"])
    data = approval_data(approval_world, card_discount_window_id=win.pk)
    assert request_approval(client, token, data).json()["code"] == "ok"
    claim = CardDiscountClaim.objects.get(pk=data["sync_id"])
    assert (claim.card_discount_window, claim.window_label) == (win, "18:00–20:00")

    # Edited or deleted later, the claim keeps what it was given.
    win.delete()
    claim.refresh_from_db()
    assert (claim.card_discount_window, claim.window_label) == (None, "18:00–20:00")


def test_a_window_of_another_discount_is_ignored_not_refused(client, world, token, approval_world):
    foreign = _window_of(approval_world["once"])
    for window_id in (foreign.pk, 999999):
        CardDiscountClaim.objects.filter(order=approval_world["order"]).delete()
        data = approval_data(approval_world, card_discount_window_id=window_id)
        assert request_approval(client, token, data).json()["code"] == "ok"
        claim = CardDiscountClaim.objects.get(pk=data["sync_id"])
        assert (claim.card_discount_window, claim.window_from_time, claim.window_label) == (None, None, "")


def test_a_window_claim_counts_with_a_day_claim(client, world, token, usage_world):
    """The usage API counts redeemed claims per discount -- a window's claim
    is one of them (owner: one count per discount)."""
    discount, customer = usage_world["current"], usage_world["customer"]
    win = _window_of(discount)
    when = datetime.datetime.combine(usage_world["today"], datetime.time(9), tzinfo=datetime.UTC)
    make_claim(discount, customer, status=ClaimStatus.REDEEMED, when=when)
    make_claim(discount, customer, status=ClaimStatus.REDEEMED, when=when, card_discount_window=win,
               window_from_time=win.from_time, window_to_time=win.to_time)
    body = call(client, discount_api.USAGE, {"full_number": "971501234567"}, token=token).json()
    grade = next(g for g in body["data"]["grades"] if g["card_discount_id"] == discount.pk)
    assert grade["used"] == 2
