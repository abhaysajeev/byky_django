"""Pieces several reports share: the request context, the company-scoped
starting querysets, the filters every order report applies the same way, the
payment-mode columns and how a person is named."""

import datetime
from collections import defaultdict
from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal

from django.db.models import BooleanField, Case, Exists, OuterRef, Q, Sum, Value, When
from django.db.models.functions import ExtractHour, ExtractMinute

from apps.rental import order_status as display
from apps.rental.counted import counted
from apps.rental.models import (
    CreditNote,
    CreditNoteStatus,
    OrderAction,
    OrderEvent,
    OrderItem,
    OrderItemStatus,
    OrderRequest,
    OrderRequestStatus,
    OrderStatus,
    Payment,
    PaymentKind,
)
from apps.reports.base import MONEY, ZERO, Column

# The lines that bill: out now, or back. Replaced, removed and cancelled lines do not.
BILLING = (OrderItemStatus.ACTIVE, OrderItemStatus.RETURNED)

# A replacement done as a remove and an add (owner, 14 Dec 2026): on live 275 of
# 276 swaps were a remove plus an add on the same order, every pair within 2
# minutes. A remove and an add this close, either way round, are one swap.
PAIR_WINDOW = datetime.timedelta(minutes=5)


def pair_remove_add(events):
    """[(remove, add)] from one order's remove and add events, one to one:
    removes in time order, each taking the nearest unused add within
    PAIR_WINDOW before or after it -- the earlier add on a tie. A leftover add
    is an extra vehicle, a leftover remove a plain removal; neither is a swap."""
    key = lambda e: (e.happened_at, str(e.pk))  # noqa: E731
    removes = sorted((e for e in events if e.action == OrderAction.REMOVE), key=key)
    adds = sorted((e for e in events if e.action == OrderAction.ADD), key=key)
    pairs = []
    for remove in removes:
        near = [a for a in adds if abs(a.happened_at - remove.happened_at) <= PAIR_WINDOW]
        if near:
            add = min(near, key=lambda a: abs(a.happened_at - remove.happened_at))   # stable: earlier wins
            adds.remove(add)
            pairs.append((remove, add))
    return pairs


def swap_pairs(order_ids):
    """{order id: [(remove, add)]} -- every remove-and-add swap on these
    orders. Reads all their remove and add events, so a pair is always made
    from the whole order, never from a slice cut by a date range."""
    events = defaultdict(list)
    for e in (OrderEvent.objects.filter(order_id__in=list(order_ids),
                                        action__in=[OrderAction.REMOVE, OrderAction.ADD])
              .select_related("user__employee", "item__vehicle", "new_item__vehicle")):
        events[e.order_id].append(e)
    return {order_id: pairs for order_id, evs in events.items() if (pairs := pair_remove_add(evs))}


@dataclass
class Ctx:
    user: object
    zone: object
    f: object            # apps.reports.filters.Filters
    now: object
    places: int = 3      # money decimals (core/money.py)
    defaults: dict | None = None   # the bar's values with nothing chosen -- what Clear restores


# -- Filters every order-shaped report applies the same way ---------------------------


def time_window(qs, f, field):
    """Keep only rows whose `field` (a booking time) falls in the daily time
    window, on every day of the range (owner, 10 Dec 2026). Company time; To
    includes its whole minute; To before From runs past midnight
    (22:00-02:00 = 22:00-23:59 and 00:00-02:00). No window: qs unchanged."""
    if not f.window:
        return qs
    start, end = f.window
    low, high = start.hour * 60 + start.minute, end.hour * 60 + end.minute
    qs = qs.alias(_window_minute=ExtractHour(field, tzinfo=f.zone) * 60 + ExtractMinute(field, tzinfo=f.zone))
    if low <= high:
        return qs.filter(_window_minute__gte=low, _window_minute__lte=high)
    return qs.filter(Q(_window_minute__gte=low) | Q(_window_minute__lte=high))


def place(qs, f, branch="branch"):
    """State and station, on whichever branch the rows belong to."""
    if f.get("state"):
        qs = qs.filter(**{f"{branch}__location__state_id": f.get("state")})
    if f.get("branch"):
        qs = qs.filter(**{f"{branch}_id": f.get("branch")})
    return qs


def cashier(qs, f, order="order__"):
    """The cashier: the user who opened (booked) or closed (settled) the order."""
    if not f.get("cashier"):
        return qs
    return qs.filter(Q(**{f"{order}created_by_id": f.get("cashier")})
                     | Q(**{f"{order}invoice__issued_by_id": f.get("cashier")}))


def customer(qs, f, order="order__"):
    if f.get("customer"):
        qs = qs.filter(**{f"{order}customer_name__icontains": f.get("customer")})
    if f.get("phone"):
        digits = "".join(ch for ch in f.get("phone") if ch.isdigit())
        qs = qs.filter(**{f"{order}customer_mobile__icontains": digits}) if digits else qs.none()
    if f.get("order_no"):
        qs = qs.filter(**{f"{order}order_no__icontains": f.get("order_no")})
    return qs


def payment_mode(qs, f, order="order__"):
    """Orders with a payment in that mode (advance, settlement or refund)."""
    if not f.get("payment_mode"):
        return qs
    pk = f"{order}pk" if order else "pk"
    return qs.filter(Exists(Payment.objects.filter(order=OuterRef(pk), mode_id=f.get("payment_mode"))))


def discount(qs, f, invoice="invoice__"):
    """The bill's discount: the invoice's discount_source, or none at all."""
    value = f.get("discount")
    if not value:
        return qs
    if value == "none":
        return qs.filter(**{f"{invoice}discount_source": ""}) if invoice else qs.filter(discount_source="")
    return qs.filter(**{f"{invoice}discount_source" if invoice else "discount_source": value})


def vehicle_q(f, prefix=""):
    """The line filter: category, vehicle type, the picked vehicle, vehicle
    number -- on one line."""
    q = Q()
    if f.get("category"):
        q &= Q(**{f"{prefix}vehicle__vehicle_type__category_id": f.get("category")})
    if f.get("vehicle_type"):
        q &= Q(**{f"{prefix}vehicle__vehicle_type_id": f.get("vehicle_type")})
    if f.get("vehicle"):
        q &= Q(**{f"{prefix}vehicle_id": f.get("vehicle")})
    if f.get("vehicle_no"):
        text = f.get("vehicle_no")
        q &= (Q(**{f"{prefix}vehicle__vehicle_code__icontains": text})
              | Q(**{f"{prefix}vehicle__vehicle_name__icontains": text})
              | Q(**{f"{prefix}vehicle__identifier__icontains": text}))
    return q


# -- A vehicle filter's share of each bill (owner, 17 Dec 2026) ---------------------------
#
# With a category, vehicle type or vehicle number filter, a collection report
# shows the matching vehicles' share of each bill, not the whole bill. Only the
# fare is stored per vehicle; the discount, VAT, rounding, credit notes and what
# was paid belong to the whole bill, so each is split over the bill's billed
# lines by fare -- payments by mode too (client, 29 Dec 2026; N.A before).


class Share:
    """One order's matching vehicles' part of any of its amounts. Each amount is
    split over every billed line by weight, rounded to the company's decimals
    by largest remainder -- so a bill's lines always add up to the bill, and
    the category filters add up to the unfiltered report -- then the matching
    lines are summed."""

    def __init__(self, weights, matching, places):
        self.weights = list(weights)
        self.matching = list(matching)
        self.unit = Decimal(1).scaleb(-places)

    def of(self, amount):
        if amount is None:
            return None
        if not any(self.matching):
            return ZERO
        weights = self.weights if sum(self.weights) > 0 else [Decimal(1)] * len(self.weights)
        total = sum(weights)
        sign = -1 if amount < 0 else 1
        whole = abs(Decimal(amount))
        exact = [whole * w / total for w in weights]
        parts = [e.quantize(self.unit, rounding=ROUND_DOWN) for e in exact]
        left = int((whole.quantize(self.unit) - sum(parts)) / self.unit)
        for i in sorted(range(len(parts)), key=lambda i: (-(exact[i] - parts[i]), i))[:max(left, 0)]:
            parts[i] += self.unit
        return sign * sum((p for p, m in zip(parts, self.matching, strict=True) if m), ZERO)

    def of_modes(self, paid):
        """{bucket: amount} split the same way. Each mode is rounded on its own,
        so the largest takes what is left of the split total: the modes always
        add up to the vehicles' share of what was collected."""
        parts = {key: self.of(amount) for key, amount in paid.items()}
        largest = max(paid, key=lambda key: abs(paid[key]))
        parts[largest] += self.of(sum(paid.values(), ZERO)) - sum(parts.values(), ZERO)
        return parts


def fare_shares(order_ids, f, places):
    """{order_id: Share} for the vehicle filter in `f`. The weights are the
    billed lines' fare: total_amount (base + overtime, what the bill was made
    from) on a settled order, base_fare on one still running. An order with
    no billed line gets a share of 0."""
    rows = (OrderItem.objects.filter(order_id__in=list(order_ids), status__in=BILLING)
            .annotate(matching=Case(When(vehicle_q(f), then=Value(True)), default=Value(False),
                                    output_field=BooleanField()))
            .values("order_id", "order__status", "total_amount", "base_fare", "matching")
            .order_by("order_id", "start_time", "pk"))
    lines = defaultdict(list)
    for row in rows:
        fare = row["total_amount"] if row["order__status"] == OrderStatus.COMPLETED else row["base_fare"]
        lines[row["order_id"]].append((fare or ZERO, row["matching"]))
    shares = defaultdict(lambda: Share([], [], places))
    for order_id, items in lines.items():
        shares[order_id] = Share([w for w, _ in items], [m for _, m in items], places)
    return shares


# -- Payments by mode ----------------------------------------------------------------

PAY_KEYS = ("cash", "card", "tap", "upi", "other")


def bucket(mode_name):
    """A payment mode is a name per company: Cash, Card, Tap & Pay and UPI are
    told apart by their names; anything else is Other."""
    name = (mode_name or "").lower()
    for key in ("tap", "upi", "card", "cash"):
        if key in name:
            return key
    return "other"


def payments_by_order(order_ids):
    """{order_id: {bucket: amount}} -- advance and settlement, less refunds.
    A cancelled order's payments count nowhere (apps/rental/counted.py)."""
    out = defaultdict(lambda: dict.fromkeys(PAY_KEYS, ZERO))
    rows = (counted(Payment.objects.filter(order_id__in=list(order_ids)))
            .values("order_id", "mode__name", "kind").annotate(total=Sum("amount")).order_by())
    for row in rows:
        sign = -1 if row["kind"] == PaymentKind.REFUND else 1
        out[row["order_id"]][bucket(row["mode__name"])] += sign * (row["total"] or ZERO)
    return out


def references_by_order(order_ids):
    """{order_id: "ref1, ref2"} -- the payments' reference numbers."""
    out = defaultdict(list)
    for order_id, ref in (counted(Payment.objects.filter(order_id__in=list(order_ids))).exclude(reference_no="")
                          .order_by("paid_at").values_list("order_id", "reference_no")):
        if ref not in out[order_id]:
            out[order_id].append(ref)
    return {k: ", ".join(v) for k, v in out.items()}


def pay_columns(labels, with_other, part="row"):
    """The payment columns: `labels` maps cash / card / tap / upi to the
    report's own column names; Other only when some payment is in it."""
    cols = [Column(f"pay_{key}", labels[key], MONEY, part=part) for key in ("cash", "card", "tap", "upi")]
    if with_other:
        cols.append(Column("pay_other", labels.get("other", "Paid By Other (AED)"), MONEY, part=part))
    return cols


def pay_cells(paid):
    return {f"pay_{key}": paid.get(key, ZERO) for key in PAY_KEYS}


def credit_notes_by_order(order_ids):
    """{order_id: approved credit notes' total} -- none for a cancelled order."""
    return dict(counted(CreditNote.objects.filter(order_id__in=list(order_ids), status=CreditNoteStatus.APPROVED))
                .values("order_id").annotate(total=Sum("net_amount")).order_by().values_list("order_id", "total"))


def approved_requests(order_ids, kind):
    """{order_id: the order's approved request of that kind} -- who asked, why,
    who approved and where. One live request per order and kind
    (uniq_live_request_per_order_kind), so at most one approved; the newest wins
    if history ever holds more."""
    rows = (OrderRequest.objects.filter(order_id__in=list(order_ids), kind=kind,
                                        status=OrderRequestStatus.APPROVED)
            .select_related("requested_by__employee", "decided_by__employee").order_by("decided_at"))
    return {r.order_id: r for r in rows}


def channel(request):
    """Where a request was decided: Web / Manager app."""
    return request.get_decided_channel_display() if request and request.decided_channel else None


def order_status(order):
    """The order's display status label (apps/rental/order_status.py). Reads
    `order.items` (prefetch it)."""
    return display.label(display.display_status(order))


def vehicles_of(order):
    """The billed vehicles' numbers, comma-joined. Reads `order.items`."""
    return ", ".join(i.vehicle.vehicle_code for i in sorted(order.items.all(), key=lambda i: i.start_time)
                     if i.status in BILLING) or None


# -- People -------------------------------------------------------------------------


def person(user):
    """'Name ( code )' -- the employee code when the user is staff."""
    if user is None:
        return None
    name = user.display_name or user.username
    code = getattr(getattr(user, "employee", None), "employee_code", "") if user.employee_id else ""
    return f"{name} ( {code} )" if code else name


def employee_name(employee):
    return f"{employee.full_name} ( {employee.employee_code} )" if employee else None
