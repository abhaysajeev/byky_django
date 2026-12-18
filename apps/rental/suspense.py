"""Suspense entries (owner, 26 Nov 2026): a branch's collection came in short
or in excess and the field team could not say against which order.

A web user with the page privilege records the branch, the business day, the
type, a positive amount and -- optionally -- the orders they suspect. The admin
team works it out by hand, outside this screen, and marks the entry Resolved:
a label only; no order or invoice is touched. An entry is edited while Open and
never deleted -- it is Cancelled, with a reason. Several entries per branch and
day are fine.

"Add as a bill" (owner, 18 Dec 2026): an Excess entry with no suspected order
can instead become a real bill -- create_bill. It is numbered SUS + the
branch's bill prefix + six digits, has one returned line on a vehicle of the
branch priced at the excess, is settled at once in one payment and invoiced
like any bill, and resolves the entry. It has no device, and it never creates
a customer: an existing customer's phone links the bill to them, a new phone
is kept only as the bill's name and number.

New: the legacy had no such record.
"""

import datetime
from decimal import Decimal, InvalidOperation
from types import SimpleNamespace

from django.db import transaction
from django.utils import timezone

from apps.company.models import PaymentMode
from apps.company.scoping import branches_for
from apps.fleet.models import Vehicle
from apps.rental import live, order_status
from apps.rental.models import (
    Customer,
    Order,
    OrderAction,
    OrderEvent,
    OrderItem,
    OrderItemStatus,
    OrderStatus,
    Payment,
    PaymentKind,
    SuspenseBillCounter,
    SuspenseEntry,
    SuspenseKind,
    SuspenseStatus,
    full_number,
)
from apps.rental.scoping import orders_for
from core import money
from core.ids import uuid7
from core.timezones import business_day_of, business_window, day_start_for, zone_for


class SuspenseInvalid(Exception):
    """Every problem with a posted entry at once, as {field, message} pairs."""

    def __init__(self, errors):
        super().__init__("; ".join(e["message"] for e in errors))
        self.errors = errors


def today_for(company):
    """Today's business day for the company (04:00 to 04:00 at BYKY)."""
    return business_day_of(company, timezone.now())


def orders_for_day(user, branch, day):
    """The branch's orders booked on business day `day`, newest first, with
    their display status -- the Suspected orders picker."""
    start, end = business_window(branch.company, day, day)
    orders = (orders_for(user).filter(branch=branch, booked_at__gte=start, booked_at__lt=end,
                                      is_suspense_bill=False)
              .order_by("-booked_at"))
    return order_status.with_display_status(orders)


def order_option(order, zone, places):
    """One picker option: "ORD-123 · 14:05 · AED 45.00 · Received"."""
    at = timezone.localtime(order.booked_at, zone).strftime("%H:%M")
    parts = [order.order_no, at]
    if order.net_amount is not None:
        parts.append(f"AED {money.fmt(order.net_amount, places)}")
    status = order_status.label(getattr(order, "display_status", ""))
    if status:
        parts.append(status)
    return {"id": str(order.pk), "name": " · ".join(parts)}


def _parse_date(text):
    """ISO, or "26 Nov 2026" as the drawer's date picker sends it."""
    text = str(text or "").strip()
    for parse in (datetime.date.fromisoformat, lambda t: datetime.datetime.strptime(t, "%d %b %Y").date()):
        try:
            return parse(text)
        except ValueError:
            continue
    return None


def _parse_amount(text):
    try:
        value = Decimal(str(text or "").strip())
    except (InvalidOperation, ValueError):
        return None
    return value if value.is_finite() else None


def _check(user, data):
    """(fields, orders) from a posted entry, or SuspenseInvalid listing every problem."""
    errors = []
    branch = branches_for(user).filter(pk=_int(data.get("branch")), is_active=True).select_related("company").first()
    if branch is None:
        errors.append({"field": "Branch", "message": "Choose one of your branches."})

    day = _parse_date(data.get("entry_date"))
    if day is None:
        errors.append({"field": "Date", "message": "Choose the collection's date."})
    elif branch is not None and day > today_for(branch.company):
        errors.append({"field": "Date", "message": "The date cannot be in the future."})

    kind = str(data.get("kind") or "")
    if kind not in SuspenseKind.values:
        errors.append({"field": "Type", "message": "Choose Excess or Short."})

    amount = _parse_amount(data.get("amount"))
    if amount is None:
        errors.append({"field": "Amount", "message": "Enter the amount."})
    elif amount <= 0:
        errors.append({"field": "Amount", "message": "Enter an amount greater than zero; choose Short or Excess for its direction."})
    elif branch is not None:
        places = money.places_for(branch.company, branch)
        if money.places_of(amount) > places:
            errors.append({"field": "Amount", "message": money.too_precise_message([("Amount", amount)], places)})

    ids = data.get("suspected_orders") or []
    if not isinstance(ids, list):
        ids = [ids]
    ids = {str(i) for i in ids if str(i).strip()}
    orders = []
    if ids and branch is not None and day is not None:
        orders = list(orders_for_day(user, branch, day).filter(pk__in=ids))
        if len(orders) != len(ids):
            errors.append({"field": "Suspected orders",
                           "message": "Pick only orders booked at this branch on this date."})

    bill = None
    if _ticked(data.get("add_bill")):
        if kind != SuspenseKind.EXCESS:
            errors.append({"field": "Add as a bill", "message": "Only an Excess entry can be added as a bill."})
        if ids:
            errors.append({"field": "Add as a bill",
                           "message": "An entry with suspected orders cannot be added as a bill."})
        if branch is not None and day is not None:
            bill = _check_bill(data, branch, day, errors)

    if errors:
        raise SuspenseInvalid(errors)
    fields = {"company": branch.company, "branch": branch, "entry_date": day, "kind": kind,
              "amount": amount, "remarks": str(data.get("remarks") or "").strip()}
    return fields, orders, bill


def _ticked(value):
    return str(value or "").strip().lower() in {"1", "true", "on", "yes"}


def _parse_local(text, zone):
    """A local time as the drawer's picker sends it (`18 Dec 2026, 10:30`) or in
    ISO (`2026-12-18T10:30`), as an aware datetime; None if neither."""
    text = str(text or "").strip()
    for shape in ("%d %b %Y, %H:%M", "%d %b %Y %H:%M"):
        try:
            return datetime.datetime.strptime(text, shape).replace(tzinfo=zone)
        except ValueError:
            pass
    try:
        moment = datetime.datetime.fromisoformat(text)
    except ValueError:
        return None
    return moment.replace(tzinfo=zone) if timezone.is_naive(moment) else moment


def bill_info(branch):
    """What the drawer's Bill section shows for `branch`: the next number, its
    vehicles, the company's payment modes and VAT."""
    company = branch.company
    default = default_payment_mode(company)
    return {
        "bill_no": next_bill_no(branch),
        "vehicles": [{"id": v.pk, "name": f"{v.identifier} · {v.vehicle_name}"} for v in branch_vehicles(branch)],
        "payment_modes": [{"id": m.pk, "name": m.name} for m in payment_modes(company)],
        "default_payment_mode": default.pk if default else None,
        "tax_percentage": str(company.tax_percentage or 0),
        "places": money.places_for(company, branch),
    }


def branch_vehicles(branch):
    """The vehicles a suspense bill may name: those mapped to the branch now."""
    return (Vehicle.objects.filter(current_branch=branch, is_active=True)
            .select_related("vehicle_type").order_by("identifier_no"))


def payment_modes(company):
    return PaymentMode.objects.filter(company=company, is_active=True).order_by("name")


def default_payment_mode(company):
    modes = payment_modes(company)
    return modes.filter(name__iexact="cash").first() or modes.first()


def customer_for_phone(company, number):
    """This company's customer with that full number, or None. Another company's
    customer with the same number is not looked at -- the bill treats it as new."""
    return Customer.objects.filter(company=company, mobile_full=number).first() if number else None


def _bill_moment(text, day, day_start, zone):
    """A bill time on the entry's business day `day` (user, 18 Dec 2026: the
    drawer takes the time only; the date is the entry's own). "HH:MM", as the
    time picker sends it; a time before the company's day start is the next
    calendar morning, still the same business day. The older "d M Y, H:M" / ISO
    shapes are still read (_parse_local). None if neither."""
    text = str(text or "").strip()
    for shape in ("%H:%M", "%H:%M:%S"):
        try:
            clock = datetime.datetime.strptime(text, shape).time()
        except ValueError:
            continue
        date = day + datetime.timedelta(days=1) if clock < day_start else day
        return datetime.datetime.combine(date, clock, tzinfo=zone)
    return _parse_local(text, zone)


def _check_bill(data, branch, day, errors):
    """The bill's own fields (owner, 18 Dec 2026), checked; their values, or None."""
    company = branch.company
    zone = zone_for(company)
    vehicle = branch_vehicles(branch).filter(pk=_int(data.get("bill_vehicle"))).first()
    if vehicle is None:
        errors.append({"field": "Vehicle", "message": "Choose a vehicle mapped to this branch."})

    dial = "".join(ch for ch in str(data.get("bill_dial_code") or "") if ch.isdigit())
    phone = "".join(ch for ch in str(data.get("bill_phone") or "") if ch.isdigit())
    if not dial:
        errors.append({"field": "Country code", "message": "Choose the country code."})
    if not phone:
        errors.append({"field": "Phone", "message": "Enter the customer's phone number."})
    number = full_number(dial, phone) if dial and phone else ""
    if len(number) > 20:
        errors.append({"field": "Phone", "message": "The phone number is too long."})
    customer = customer_for_phone(company, number)

    name = customer.full_name if customer is not None else str(data.get("bill_customer_name") or "").strip()
    if not name:
        errors.append({"field": "Customer name", "message": "Enter the customer's name."})
    elif len(name) > 200:
        errors.append({"field": "Customer name", "message": "The name is at most 200 characters."})

    mode = payment_modes(company).filter(pk=_int(data.get("bill_payment_mode"))).first()
    if mode is None:
        errors.append({"field": "Payment mode", "message": "Choose the payment mode."})

    day_start = day_start_for(company)
    start = _bill_moment(data.get("bill_start"), day, day_start, zone)
    end = _bill_moment(data.get("bill_end"), day, day_start, zone)
    since, until = business_window(company, day, day, day_start)
    if start is None:
        errors.append({"field": "Start time", "message": "Enter the start time."})
    if end is None:
        errors.append({"field": "Return time", "message": "Enter the return time."})
    if start is not None and end is not None:
        if not (since <= start < until and since <= end < until):
            first, last = since.astimezone(zone), (until - datetime.timedelta(minutes=1)).astimezone(zone)
            errors.append({"field": "Start time", "message":
                           f"Both times must fall in this business day: {first:%d %b %H:%M} to {last:%d %b %H:%M}."})
        elif end < start:
            errors.append({"field": "Return time", "message": "The return time cannot be before the start time."})
    if vehicle is None or not number or not name or mode is None or start is None or end is None:
        return None
    return {"vehicle": vehicle, "customer": customer, "name": name, "number": number, "mode": mode,
            "start": start, "end": end}


def bill_head(branch):
    """SUS + the branch's bill prefix -- the prefix its tablets number from."""
    from apps.devices.services import bill_prefix_for

    return "SUS" + bill_prefix_for(branch)


def next_bill_no(branch):
    """The number the next suspense bill at `branch` will take -- a preview only."""
    from apps.devices.services import BILL_NUMBER_WIDTH

    last = SuspenseBillCounter.objects.filter(branch=branch).values_list("last_number", flat=True).first() or 0
    return f"{bill_head(branch)}{last + 1:0{BILL_NUMBER_WIDTH}d}"


def _take_bill_no(branch):
    from apps.devices.services import BILL_NUMBER_WIDTH

    SuspenseBillCounter.objects.get_or_create(branch=branch)
    counter = SuspenseBillCounter.objects.select_for_update().get(branch=branch)
    counter.last_number += 1
    counter.save(update_fields=["last_number"])
    return f"{bill_head(branch)}{counter.last_number:0{BILL_NUMBER_WIDTH}d}"


def reopen_for_cancelled_bill(order, user, reason, now, zone):
    """Cancel Invoice on a suspense bill (apps/rental/requests.py::cancel_settled)
    puts its entry back to Open (user, 18 Dec 2026), so it can be corrected and
    billed again under a new number, or resolved / cancelled as usual. The
    cancelled SUS order and invoice stay as records; the entry only loses its
    link, and its remarks say what happened. Runs inside the caller's
    transaction."""
    entry = SuspenseEntry.objects.select_for_update().filter(bill=order).first()
    if entry is None:
        return None
    note = (f"Bill {order.order_no} cancelled on {timezone.localtime(now, zone):%d %b %Y %H:%M} "
            f"by {user.display_name}: {reason}")
    entry.remarks = f"{entry.remarks}\n{note}".strip()
    entry.status, entry.bill = SuspenseStatus.OPEN, None
    entry.resolved_by, entry.resolved_at, entry.resolution_remarks = None, None, ""
    entry.modified_by = user
    entry.save()
    return entry


def create_bill(user, entry, bill):
    """The bill for an Excess entry (owner, 18 Dec 2026), inside the caller's
    transaction: a settled order of one returned line priced at the excess, its
    one payment, the invoice (services.issue_invoice, as at settle) and its book
    and settle events. VAT is inside the amount, at the company's rate; no
    discount, no rounding -- the amount is what was collected."""
    from apps.rental.services import issue_invoice, request_hash

    company, branch, amount = entry.company, entry.branch, entry.amount
    places = money.places_for(company, branch)
    pct = company.tax_percentage or Decimal(0)
    tax = money.quantize(amount * pct / (100 + pct), places) if pct else money.quantize(0, places)
    start, end = bill["start"], bill["end"]
    order = Order.objects.create(
        id=uuid7(), company=company, branch=branch, device=None, customer=bill["customer"],
        customer_name=bill["name"], customer_mobile=bill["number"], order_no=_take_bill_no(branch),
        status=OrderStatus.COMPLETED, is_suspense_bill=True,
        booked_at=start, start_time=start, completed_at=end,
        subtotal=amount, discount_amount=0, tax_percentage=pct, tax_amount=tax, rounding_adjustment=0,
        net_amount=amount, created_by=user, modified_by=user,
    )
    item = OrderItem.objects.create(
        id=uuid7(), order=order, vehicle=bill["vehicle"], status=OrderItemStatus.RETURNED, package_minutes=0,
        start_time=start, expected_end_time=end, end_time=end,
        run_minutes=int((end - start).total_seconds() // 60), base_fare=amount, overtime_amount=0,
        total_amount=amount, created_by=user, modified_by=user,
    )
    Payment.objects.create(
        id=uuid7(), order=order, kind=PaymentKind.SETTLEMENT, mode=bill["mode"], amount=amount, paid_at=end,
        device=None, collected_by=user, remarks="Suspense entry bill", created_by=user, modified_by=user,
    )
    Order.objects.filter(pk=order.pk).update(amount_received=amount)
    order.refresh_from_db()
    issue_invoice(order, [item], SimpleNamespace(device=None, user=user), at=end)
    detail = {"suspense_entry": str(entry.pk)}
    for action, at in ((OrderAction.BOOK, start), (OrderAction.SETTLE, end)):
        OrderEvent.objects.create(
            id=uuid7(), order=order, action=action, item=item if action == OrderAction.BOOK else None,
            detail=detail, request_hash=request_hash({"suspense_entry": str(entry.pk), "action": action}),
            response={}, happened_at=at, device=None, user=user,
        )
    live.order_changed(order)
    return order


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def save(user, data, entry=None):
    """Create an entry, or edit one that is still Open."""
    if entry is not None and entry.status != SuspenseStatus.OPEN:
        raise SuspenseInvalid([{"field": "Status", "message": "Only an open entry can be edited."}])
    fields, orders, bill = _check(user, data)
    with transaction.atomic():
        if entry is None:
            entry = SuspenseEntry(id=uuid7(), created_by=user, **fields)
        else:
            for name, value in fields.items():
                setattr(entry, name, value)
            entry.modified_by = user
        if bill is not None:
            # made a bill = resolved by it, in the same transaction
            entry.status = SuspenseStatus.RESOLVED
            entry.resolved_by, entry.resolved_at = user, timezone.now()
            entry.resolution_remarks = "Added as a bill."
        entry.save()
        entry.suspected_orders.set(orders)
        if bill is not None:
            entry.bill = create_bill(user, entry, bill)
            entry.save(update_fields=["bill"])
    return entry


def resolve(user, entry, remarks=""):
    """A label only: the fix was made by hand, outside this screen."""
    if entry.status != SuspenseStatus.OPEN:
        raise SuspenseInvalid([{"field": "Status", "message": "Only an open entry can be resolved."}])
    entry.status = SuspenseStatus.RESOLVED
    entry.resolved_by, entry.resolved_at = user, timezone.now()
    entry.resolution_remarks = str(remarks or "").strip()
    entry.modified_by = user
    entry.save()
    return entry


def cancel(user, entry, reason):
    """Entries are never deleted: cancelled, with a reason."""
    reason = str(reason or "").strip()
    if entry.status != SuspenseStatus.OPEN:
        raise SuspenseInvalid([{"field": "Status", "message": "Only an open entry can be cancelled."}])
    if not reason:
        raise SuspenseInvalid([{"field": "Reason", "message": "Say why the entry is cancelled."}])
    entry.status = SuspenseStatus.CANCELLED
    entry.cancelled_by, entry.cancelled_at = user, timezone.now()
    entry.cancel_reason = reason
    entry.modified_by = user
    entry.save()
    return entry


def zone_and_places(company, branch=None):
    return zone_for(company), money.places_for(company, branch)

