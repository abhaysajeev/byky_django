"""orders/detail `has_device_requests` (owner, 4 Dec 2026): true while the order
has any tablet request that still counts -- order requests, credit-note requests,
card-discount requests -- pending or decided; false when there are none or every
one was rejected, withdrawn, closed or cancelled."""

import pytest
from django.utils import timezone

from apps.rental.api import has_device_requests
from apps.rental.models import CreditNote, OrderRequest, OrderRequestKind
from apps.rental.tests import test_credit_notes as notes
from apps.rental.tests import test_order_api as orders
from core.ids import uuid7

pytestmark = pytest.mark.django_db

call = orders.call
world, token, fresh_throttle, shop = orders.world, orders.token, orders.fresh_throttle, orders.shop
booked, returned, settled = notes.booked, notes.returned, notes.settled


def ask(order, status, kind=OrderRequestKind.REPRINT):
    """One order request in `status`, with the fields that status needs."""
    now = timezone.now()
    fields = {"pending": {}, "approved": {"decided_at": now}, "rejected": {"decided_at": now},
              "revoked": {"decided_at": now, "revoked_at": now}, "withdrawn": {"closed_at": now},
              "closed": {"closed_at": now}, "used": {"decided_at": now, "used_at": now}}[status]
    return OrderRequest.objects.create(id=uuid7(), kind=kind, company_id=order.company_id, branch_id=order.branch_id,
                                       order=order, status=status, requested_at=now, **fields)


def detail_flag(client, token, order):
    body = call(client, orders.DETAIL, {"sync_id": str(order.pk)}, token=token).json()
    assert body["code"] == "ok", body
    return body["data"]["has_device_requests"]


def test_no_requests_is_false_in_orders_detail(client, token, settled):
    assert detail_flag(client, token, settled) is False


def test_a_pending_request_is_true_in_orders_detail(client, token, settled):
    ask(settled, "pending")
    assert detail_flag(client, token, settled) is True


@pytest.mark.parametrize(("statuses", "expected"), [
    (["pending"], True),
    (["approved"], True),
    (["approved", "rejected"], True),
    (["revoked"], True),
    (["used"], True),
    (["rejected"], False),
    (["rejected", "rejected"], False),
    (["withdrawn"], False),
    (["closed"], False),
    (["rejected", "withdrawn", "closed"], False),
])
def test_order_requests(settled, statuses, expected):
    kinds = iter([OrderRequestKind.REPRINT, OrderRequestKind.ORDER_REPRINT, OrderRequestKind.DISCOUNT])
    for status in statuses:
        # a live (pending/approved) request is one per kind; closed ones may repeat
        kind = next(kinds) if status in ("pending", "approved", "used") else OrderRequestKind.REPRINT
        ask(settled, status, kind)
    assert has_device_requests(settled) is expected


@pytest.mark.parametrize(("status", "expected"), [
    ("pending", True), ("rejected", False), ("cancelled", False)])
def test_a_tablet_credit_note_request(settled, status, expected):
    decided = {} if status == "pending" else {"decided_at": timezone.now()}
    CreditNote.objects.create(id=uuid7(), company=settled.company, branch=settled.branch, order=settled,
                              invoice=settled.invoice, source="device", status=status, **decided)
    assert has_device_requests(settled) is expected


def test_a_credit_note_issued_on_the_web_does_not_count(settled):
    from apps.rental import credit_notes
    from core.models import User

    staff = User.objects.filter(company=settled.company).first()
    credit_notes.issue_directly(staff, settled.invoice.pk, [settled.company_id], "10.00")
    assert CreditNote.objects.filter(order=settled, source="web").exists()
    assert has_device_requests(settled) is False


@pytest.mark.parametrize(("status", "expected"), [
    ("pending", True), ("approved", True), ("redeemed", True), ("revoked", True),
    ("rejected", False), ("cancelled", False)])
def test_a_card_discount_request(settled, status, expected):
    from apps.discount.models import CardGrade, CardType
    from apps.discount.tests.conftest import make_claim, make_discount

    card_type = CardType.objects.create(company=settled.company, code="TX", name="Test Card")
    grade = CardGrade.objects.create(company=settled.company, card_type=card_type, code="GX", name="Test Gold")
    extra = {}
    if status == "revoked":
        from core.models import User

        extra = {"revoked_at": timezone.now(), "decided_at": timezone.now(),
                 "revoked_by": User.objects.filter(company=settled.company).first()}
    make_claim(make_discount(grade, requires_approval=True), settled.customer, status=status, order=settled, **extra)
    assert has_device_requests(settled) is expected


def test_the_flag_is_in_the_api_docs(client, db):
    schema = client.get("/api/schema/").content.decode()
    assert "has_device_requests" in schema
