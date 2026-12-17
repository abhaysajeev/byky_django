"""The manager app's figures: station masters, collections by state and branch,
and a branch's orders (apps/rental/manager_api.py).

Rules agreed with the owner (9 Oct 2026):
- Collections are **settled** orders: the invoice's net, dated by when it was
  issued (the settle), company-local days, both dates included -- the same
  basis as the dashboard's Monthly Sales. Approved credit notes on those
  orders are returned beside the net, never subtracted. Every state / branch
  is listed, 0 when it sold nothing; an inactive branch only when it sold.
- Order details are the orders **booked** in the range -- running, settled and
  cancelled -- with a status summary. Optionally narrowed by state, station,
  vehicle type and vehicle (owner, 29 Oct 2026); the summary follows them.

Totals are worked out in the database (one grouped query each), so a long
range costs index reads, not rows in Python; the order list is paged and its
lines, payments and credit notes are fetched once per page.
"""

import datetime
from decimal import Decimal

from django.core.paginator import Paginator
from django.db.models import Count, Exists, Max, OuterRef, Q, Sum
from django.utils import timezone

from apps.company.models import Branch, Location, State
from apps.crew.models import DutyRoster, DutyRosterDayType
from apps.fleet.models import Category, Vehicle, VehicleType
from apps.rental import order_status
from apps.rental.counted import counted
from apps.rental.counted import counts as money_counts
from apps.rental.models import (
    CreditNote,
    CreditNoteStatus,
    Invoice,
    InvoiceItem,
    Order,
    OrderItem,
    OrderItemStatus,
    OrderStatus,
    Payment,
    PaymentKind,
)
from core import money
from core.enums import ApprovalStatus

TIME_FORMAT = "%Y-%m-%d %H:%M:%S"
PAGE_SIZE = 50
ZERO = Decimal("0.000")

# The order statuses the manager app shows: the shared display status
# (apps/rental/order_status.py, owner 3 Nov 2026).
ORDER_STATUSES = order_status.VALUES

# The lines that bill: out now, or back. Replaced and removed lines do not.
_BILLING = (OrderItemStatus.ACTIVE, OrderItemStatus.RETURNED)


def day_bounds(start, end, zone):
    """[from 00:00, the day after `end` 00:00) in the company's zone."""
    return (datetime.datetime.combine(start, datetime.time.min, tzinfo=zone),
            datetime.datetime.combine(end + datetime.timedelta(days=1), datetime.time.min, tzinfo=zone))


def _local(moment, zone):
    return moment.astimezone(zone).strftime(TIME_FORMAT) if moment else None


def _money(value):
    """Money as text with the company's decimals (core/money.py, CR1); none is 0."""
    return money.fmt(value if value is not None else ZERO)


# -- Masters ------------------------------------------------------------------------


def active_branches(company_ids):
    return (Branch.objects.filter(company_id__in=company_ids, is_active=True)
            .select_related("location__state"))


def states(company_ids):
    """The states the company has active branches in, with how many."""
    rows = (State.objects.filter(locations__branches__company_id__in=company_ids,
                                 locations__branches__is_active=True)
            .annotate(branch_count=Count("locations__branches", distinct=True)).order_by("name"))
    return [{"state_id": s.pk, "code": s.short_code, "name": s.name, "branch_count": s.branch_count}
            for s in rows]


def locations(company_ids, state_id=None):
    """The locations (areas under a state) the company has active branches in,
    with how many (owner, 15 Dec 2026)."""
    rows = (Location.objects.filter(branches__company_id__in=company_ids, branches__is_active=True)
            .select_related("state").annotate(branch_count=Count("branches", distinct=True)).order_by("name", "pk"))
    if state_id:
        rows = rows.filter(state_id=state_id)
    return [{"location_id": loc.pk, "code": loc.short_code, "name": loc.name, "state_id": loc.state_id,
             "state": loc.state.name, "branch_count": loc.branch_count} for loc in rows]


def branches(company_ids, state_id=None, location_id=None):
    rows = active_branches(company_ids).order_by("name")
    if state_id:
        rows = rows.filter(location__state_id=state_id)
    if location_id:
        rows = rows.filter(location_id=location_id)
    return [{"branch_id": b.pk, "code": b.short_code, "name": b.name, "state_id": b.location.state_id,
             "state": b.location.state.name, "location_id": b.location_id, "location": b.location.name}
            for b in rows]


def _live(rows):
    """Masters the apps may pick from: active and approved."""
    return rows.filter(is_active=True, approval_status=ApprovalStatus.APPROVED)


def _vehicles_at(company_ids, state_id=None, location_id=None, branch_id=None):
    """The active vehicles now at an active station of that state / location /
    that station (owner, 15 Dec 2026): a vehicle's station is its current branch,
    out on rent or not; a vehicle with no station is at none."""
    rows = _live(Vehicle.objects.filter(company_id__in=company_ids, current_branch__is_active=True))
    if state_id:
        rows = rows.filter(current_branch__location__state_id=state_id)
    if location_id:
        rows = rows.filter(current_branch__location_id=location_id)
    if branch_id:
        rows = rows.filter(current_branch_id=branch_id)
    return rows


def categories(company_ids, state_id=None, location_id=None, branch_id=None):
    """The company's vehicle categories -- the master; with `state_id` /
    `location_id` / `branch_id`, only those with a vehicle there now."""
    rows = _live(Category.objects.filter(company_id__in=company_ids))
    if state_id or location_id or branch_id:
        rows = rows.filter(pk__in=_vehicles_at(company_ids, state_id, location_id, branch_id)
                           .values("vehicle_type__category_id"))
    return [{"category_id": c.pk, "code": c.category_code, "name": c.category_name}
            for c in rows.order_by("category_name", "pk")]


def vehicle_types(company_ids, category_id=None, state_id=None, location_id=None, branch_id=None):
    """The company's vehicle types -- the master, not tied to a station; with
    `state_id` / `location_id` / `branch_id`, only those with a vehicle there now."""
    rows = _live(VehicleType.objects.filter(company_id__in=company_ids)).select_related("category")
    if category_id:
        rows = rows.filter(category_id=category_id)
    if state_id or location_id or branch_id:
        rows = rows.filter(pk__in=_vehicles_at(company_ids, state_id, location_id, branch_id)
                           .values("vehicle_type_id"))
    return [{"vehicle_type_id": t.pk, "name": t.vehicle_type_name, "category_id": t.category_id,
             "category": t.category.category_name}
            for t in rows.order_by("vehicle_type_name", "pk")]


def vehicles(company_ids, vehicle_type_id=None, search="", page=1):
    """(rows, page) -- the company's vehicles, the master: no station, no rental
    state. `search` matches the name, code or identifier."""
    rows = _live(Vehicle.objects.filter(company_id__in=company_ids)).select_related("vehicle_type")
    if vehicle_type_id:
        rows = rows.filter(vehicle_type_id=vehicle_type_id)
    if search:
        rows = rows.filter(Q(vehicle_name__icontains=search) | Q(vehicle_code__icontains=search)
                           | Q(identifier__icontains=search))
    paged = Paginator(rows.order_by("vehicle_name", "identifier_no"), PAGE_SIZE).get_page(page)
    return [{"vehicle_id": v.pk, "vehicle_name": v.vehicle_name, "identifier": v.identifier,
             "vehicle_type_id": v.vehicle_type_id, "vehicle_type": v.vehicle_type.vehicle_type_name}
            for v in paged.object_list], paged


def vehicle_master(company_ids, *, state_id=None, branch_id=None, vehicle_type_id=None, search="", page=1,
                   page_size=500):
    """(rows, page) -- every active, approved vehicle standing at an active
    station of the company, with its code, RFID tag, type, category and
    station: the manager app's vehicle master (owner, 18 Nov 2026). A vehicle
    with no station, or at a closed one, is left out. `on_rent` is whether it
    is out on an active order now (apps/rental/services.active_rentals)."""
    from apps.rental.services import active_rentals

    rows = (_live(Vehicle.objects.filter(company_id__in=company_ids, current_branch__is_active=True))
            .select_related("vehicle_type__category", "vehicle_type__brand", "current_branch__location__state"))
    if state_id:
        rows = rows.filter(current_branch__location__state_id=state_id)
    if branch_id:
        rows = rows.filter(current_branch_id=branch_id)
    if vehicle_type_id:
        rows = rows.filter(vehicle_type_id=vehicle_type_id)
    if search:
        rows = rows.filter(Q(vehicle_name__icontains=search) | Q(vehicle_code__icontains=search)
                           | Q(identifier__icontains=search) | Q(rfid_epc__icontains=search))
    paged = Paginator(rows.order_by("current_branch__name", "vehicle_name", "identifier_no"),
                      page_size).get_page(page)
    vehicles = list(paged.object_list)
    out_now = active_rentals([v.pk for v in vehicles])
    out = []
    for v in vehicles:
        vehicle_type, branch = v.vehicle_type, v.current_branch
        state = branch.location.state if branch.location_id else None
        out.append({
            "vehicle_id": v.pk, "vehicle_identifier": v.identifier, "vehicle_code": v.vehicle_code,
            "vehicle_name": v.vehicle_name, "rfid_epc": v.rfid_epc,
            "vehicle_type_id": vehicle_type.pk, "vehicle_type": vehicle_type.vehicle_type_name,
            "category_id": vehicle_type.category_id, "category": vehicle_type.category.category_name,
            "brand": vehicle_type.brand.brand_name if vehicle_type.brand_id else "",
            "is_direct_rent": vehicle_type.is_direct_rent, "is_available": v.is_available,
            "on_rent": v.pk in out_now,
            "branch": {"branch_id": branch.pk, "code": branch.short_code, "name": branch.name,
                       "state_id": state.pk if state else None, "state": state.name if state else ""},
        })
    return out, paged


# -- Collections ----------------------------------------------------------------------


def _collections_by_branch(company_ids, start, end, zone):
    """{branch_id: (orders, net, credit_notes)} for invoices issued in the range."""
    since, until = day_bounds(start, end, zone)
    # a cancelled order's (voided) bill and its credit notes count nowhere (counted.py)
    invoices = counted(Invoice.objects.filter(company_id__in=company_ids, issued_at__gte=since, issued_at__lt=until))
    sold = {row["branch_id"]: row for row in invoices.values("branch_id").annotate(
        orders=Count("id"), net=Sum("net_amount")).order_by()}
    credited = dict(
        counted(CreditNote.objects.filter(status=CreditNoteStatus.APPROVED, invoice__in=invoices))
        .values("branch_id").annotate(total=Sum("net_amount")).order_by().values_list("branch_id", "total")
    )
    return {branch_id: (row["orders"], row["net"] or ZERO, credited.get(branch_id) or ZERO)
            for branch_id, row in sold.items()} | {
        branch_id: (0, ZERO, total) for branch_id, total in credited.items() if branch_id not in sold}


def _listed_branches(company_ids, figures):
    """Active branches, and inactive ones only when they have figures."""
    return (Branch.objects.filter(company_id__in=company_ids)
            .filter(Q(is_active=True) | Q(pk__in=list(figures)))
            .select_related("location__state"))


def _row(orders, net, credit_notes):
    return {"orders": orders, "net_amount": _money(net), "credit_notes": _money(credit_notes)}


def _sorted(rows):
    return sorted(rows, key=lambda r: (-Decimal(r["net_amount"]), r["name"]))


def _total(rows):
    return _row(sum(r["orders"] for r in rows), sum((Decimal(r["net_amount"]) for r in rows), ZERO),
                sum((Decimal(r["credit_notes"]) for r in rows), ZERO))


def collections_by_state(company_ids, start, end, zone):
    figures = _collections_by_branch(company_ids, start, end, zone)
    per_state = {}
    for branch in _listed_branches(company_ids, figures):
        state = branch.location.state
        orders, net, credit = figures.get(branch.pk, (0, ZERO, ZERO))
        entry = per_state.setdefault(state.pk, {"state_id": state.pk, "code": state.short_code,
                                                "name": state.name, "orders": 0, "net": ZERO, "credit": ZERO})
        entry["orders"] += orders
        entry["net"] += net
        entry["credit"] += credit
    rows = _sorted([{"state_id": e["state_id"], "code": e["code"], "name": e["name"],
                     **_row(e["orders"], e["net"], e["credit"])} for e in per_state.values()])
    return rows, _total(rows)


def _payments_by_branch(company_ids, start, end, zone):
    """{branch_id: (card, cash)} -- what the orders settled in the range were
    paid by card and by cash (advance and settlement, less refunds). A payment
    mode is a name per company (company.PaymentMode), so card and cash are the
    modes whose name contains "card" / "cash" (owner, 29 Oct 2026)."""
    since, until = day_bounds(start, end, zone)
    payments = (counted(Payment.objects                                   # cancelled: counts nowhere
                .filter(order__invoice__company_id__in=company_ids, order__invoice__issued_at__gte=since,
                        order__invoice__issued_at__lt=until))
                .values("order__invoice__branch_id", "mode__name", "kind").annotate(total=Sum("amount")).order_by())
    figures = {}
    for row in payments:
        name = row["mode__name"].lower()
        slot = 0 if "card" in name else 1 if "cash" in name else None
        if slot is None:
            continue
        sign = -1 if row["kind"] == PaymentKind.REFUND else 1
        entry = figures.setdefault(row["order__invoice__branch_id"], [ZERO, ZERO])
        entry[slot] += sign * (row["total"] or ZERO)
    return {branch_id: tuple(entry) for branch_id, entry in figures.items()}


def _share_by_branch(company_ids, start, end, zone, category_id, vehicle_type_id):
    """{branch_id: (orders, net)} -- one category's / vehicle type's share of
    the orders settled in the range (owner, 29 Oct 2026): the billed lines on
    its vehicles (InvoiceItem.total_amount -- base fare + overtime, before the
    bill's discount, VAT and rounding), and how many bills had one. Only
    billed lines: replaced and removed vehicles are not on the bill. The type
    is the vehicle's current one -- the bill line keeps only its name."""
    since, until = day_bounds(start, end, zone)
    lines = counted(InvoiceItem.objects.filter(invoice__company_id__in=company_ids, invoice__issued_at__gte=since,
                                               invoice__issued_at__lt=until), "invoice__order")
    if category_id:
        lines = lines.filter(order_item__vehicle__vehicle_type__category_id=category_id)
    if vehicle_type_id:
        lines = lines.filter(order_item__vehicle__vehicle_type_id=vehicle_type_id)
    rows = (lines.values("invoice__branch_id")
            .annotate(orders=Count("invoice", distinct=True), net=Sum("total_amount")).order_by())
    return {row["invoice__branch_id"]: (row["orders"], row["net"] or ZERO) for row in rows}


def _rostered_branch_ids(company_ids, start, end):
    """Stations with someone rostered Working (Cashier or Labour) on a day from
    `start` to `end` (owner, 17 Dec 2026). Week Off and leave days do not count."""
    return set(DutyRoster.objects.filter(
        branch__company_id__in=company_ids, date__gte=start, date__lte=end,
        day_type=DutyRosterDayType.WORKING, branch__isnull=False,
    ).values_list("branch_id", flat=True).distinct())


def _station_rows(company_ids, start, end, zone, *, state_id=None, branch_id=None, category_id=None,
                  vehicle_type_id=None):
    """[(branch, row)] -- each listed station with its figures, narrowed to
    one state / one station when given. Listed: every station with duty
    rostered in the range, and any with orders or credit notes in it (owner,
    17 Dec 2026); a rostered station that sold nothing gets zeros. Without a category / type: the whole
    orders, with credit notes and card and cash payments. With one: that
    category's / type's share -- credit notes, card and cash belong to the
    whole bill, so they are None."""
    share = bool(category_id or vehicle_type_id)
    if share:
        figures = _share_by_branch(company_ids, start, end, zone, category_id, vehicle_type_id)
    else:
        figures = _collections_by_branch(company_ids, start, end, zone)
        paid = _payments_by_branch(company_ids, start, end, zone)
    # Which stations (owner, 17 Dec 2026): every one with someone rostered
    # Working on a day in the range -- with 0 when it sold nothing -- and any with
    # an order or credit note (a free order counts), so the rows always add up to
    # the total. With a category / type: only stations where that share was
    # rented. A state is shown when it has a listed station.
    listed = set(figures) if share else set(figures) | _rostered_branch_ids(company_ids, start, end)
    branches = Branch.objects.filter(company_id__in=company_ids, pk__in=listed).select_related(
        "location__state")
    if state_id:
        branches = branches.filter(location__state_id=state_id)
    if branch_id:
        branches = branches.filter(pk=branch_id)
    rows = []
    for b in branches:
        row = {"branch_id": b.pk, "code": b.short_code, "name": b.name}
        if share:
            orders, net = figures.get(b.pk, (0, ZERO))
            row |= {"orders": orders, "net_amount": _money(net), "credit_notes": None,
                    "card_payment": None, "cash_payment": None}
        else:
            card, cash = paid.get(b.pk, (ZERO, ZERO))
            row |= {**_row(*figures.get(b.pk, (0, ZERO, ZERO))),
                    "card_payment": _money(card), "cash_payment": _money(cash)}
        rows.append((b, row))
    return rows


def _station_total(rows, share):
    """The stations' totals, card and cash included -- a state's `summary` and
    the `total` have the same keys. A share has no credit notes, card or cash."""
    orders, net = sum(r["orders"] for r in rows), sum((Decimal(r["net_amount"]) for r in rows), ZERO)
    if share:
        return {"orders": orders, "net_amount": _money(net), "credit_notes": None,
                "total_card_payment": None, "total_cash_payment": None}
    return {**_total(rows),
            "total_card_payment": _money(sum((Decimal(r["card_payment"]) for r in rows), ZERO)),
            "total_cash_payment": _money(sum((Decimal(r["cash_payment"]) for r in rows), ZERO))}


def collections_by_branch(company_ids, start, end, zone, **filters):
    """Per station -- of one state, or (no `state_id`) every station; one
    station with `branch_id` -- with the card and cash payments of its settled
    orders, and the totals. `category_id` / `vehicle_type_id`: that share."""
    rows = _sorted([row for _, row in _station_rows(company_ids, start, end, zone, **filters)])
    return rows, _station_total(rows, _is_share(filters))


def collections_by_state_and_branch(company_ids, start, end, zone, **filters):
    """(states, total) -- every station, grouped under its state (owner, 29 Oct
    2026): each state with its stations (highest first) and its `summary`,
    states highest first, and the grand `total`. The same stations and figures
    as collections_by_branch without a state; `branch_id`, `category_id` and
    `vehicle_type_id` narrow it the same way."""
    share = _is_share(filters)
    grouped = {}
    for branch, row in _station_rows(company_ids, start, end, zone, **filters):
        state = branch.location.state
        grouped.setdefault(state.pk, (state, []))[1].append(row)
    states = []
    for state, rows in grouped.values():
        rows = _sorted(rows)
        states.append({"state_id": state.pk, "code": state.short_code, "name": state.name,
                       "branches": rows, "summary": _station_total(rows, share)})
    states.sort(key=lambda s: (-Decimal(s["summary"]["net_amount"]), s["name"]))
    return states, _station_total([row for s in states for row in s["branches"]], share)


def _is_share(filters):
    return bool(filters.get("category_id") or filters.get("vehicle_type_id"))


# -- Order details ------------------------------------------------------------------------


def _with_status(orders):
    """Each order with its display status as `app_status`, in SQL, so it can be
    grouped on for the summary (apps/rental/order_status.py)."""
    return order_status.with_display_status(orders, name="app_status")


def orders_report(company_ids, start, end, zone, *, state_id=None, branch_id=None, vehicle_type_id=None,
                  vehicle_id=None, status="all", page=1):
    """(branch or None, summary, rows, page) -- the orders booked in the range,
    narrowed by whichever of state, station, vehicle type and vehicle are sent.
    None when `branch_id` is not a station of the user's company. A pair that
    does not match (a station outside the state, a vehicle of another type)
    simply finds nothing. A vehicle filter matches an order with any line on
    it -- replaced, removed and cancelled lines too: it was on that order."""
    branch = None
    if branch_id:
        branch = Branch.objects.filter(pk=branch_id, company_id__in=company_ids).first()
        if branch is None:
            return None
    since, until = day_bounds(start, end, zone)
    orders = Order.objects.filter(company_id__in=company_ids, booked_at__gte=since, booked_at__lt=until)
    if state_id:
        orders = orders.filter(branch__location__state_id=state_id)
    if branch:
        orders = orders.filter(branch=branch)
    # One EXISTS over one line, not a join: an order with two matching lines is
    # still one order, and type and vehicle must hold for the *same* line -- a
    # Monaco elsewhere on the order does not make DC 02 a Monaco.
    line = {key: value for key, value in (("vehicle__vehicle_type_id", vehicle_type_id),
                                          ("vehicle_id", vehicle_id)) if value}
    if line:
        orders = orders.filter(Exists(OrderItem.objects.filter(order=OuterRef("pk"), **line)))
    orders = _with_status(orders)

    counts = dict(orders.values("app_status").annotate(n=Count("id")).order_by().values_list("app_status", "n"))
    summary = {"all": sum(counts.values()), **{s: counts.get(s, 0) for s in ORDER_STATUSES}}

    if status != "all":
        orders = orders.filter(app_status=status)
    listed = (orders.select_related("invoice", "branch").annotate(last_expected=Max("items__expected_end_time"))
              .prefetch_related("items__vehicle__vehicle_type", "payments__mode", "credit_notes")
              .order_by("-booked_at", "-id"))
    paged = Paginator(listed, PAGE_SIZE).get_page(page)
    now = timezone.now()
    return branch, summary, [_order_json(order, zone, now) for order in paged.object_list], paged


def _minutes(item, now):
    """Run minutes: as billed once back, so far while out."""
    if item.run_minutes is not None:
        return item.run_minutes
    return max(int(((item.end_time or now) - item.start_time).total_seconds() // 60), 0)


def _order_json(order, zone, now):
    lines = sorted((i for i in order.items.all() if i.status in _BILLING), key=lambda i: i.start_time)
    settled = order.status == OrderStatus.COMPLETED
    ends = [i.end_time for i in lines if i.end_time]
    end = (max(ends) if settled and ends else order.last_expected) if lines else None
    if settled:
        amount = order.net_amount
    else:   # what the lines come to so far: back at their total, out at their package price
        amount = sum((i.total_amount if i.status == OrderItemStatus.RETURNED and i.total_amount is not None
                      else i.base_fare for i in lines), ZERO)
    note = next((n for n in order.credit_notes.all() if n.status in (CreditNoteStatus.PENDING,
                                                                       CreditNoteStatus.APPROVED)), None)
    invoice = getattr(order, "invoice", None)
    # A cancelled order's money counts nowhere (owner, 6 Nov 2026; counted.py):
    # 0, not null, so the app's number fields keep working; no payments, no credit note.
    live = money_counts(order)
    if not live:
        amount, note = ZERO, None
    return {
        "order_id": str(order.pk),
        "order_no": order.order_no,
        "station_name": order.branch.name,
        "customer_name": order.customer_name,
        "customer_mobile": order.customer_mobile,
        "booked_at": _local(order.booked_at, zone),
        "start_time": _local(order.start_time, zone),
        "end_time": _local(end, zone),
        "duration_minutes": max(int((end - order.start_time).total_seconds() // 60), 0) if end else None,
        "order_status": order.app_status, "order_status_label": order_status.label(order.app_status),
        "amount": _money(amount),
        "advance_paid": _money(order.paid_amount if live else ZERO),
        "invoice_no": invoice.invoice_no if invoice else None,
        "invoice_void": invoice is not None and not live,      # a settled order whose invoice was cancelled
        "credit_note": {"credit_note_no": note.credit_note_no or None, "status": note.status,
                        "net_amount": money.fmt(note.net_amount)}
        if note else None,
        "vehicles": [
            {"vehicle_id": i.vehicle_id, "vehicle_name": i.vehicle.vehicle_name,
             "vehicle_type_id": i.vehicle.vehicle_type_id,
             "vehicle_type": i.vehicle.vehicle_type.vehicle_type_name,
             "vehicle_status": "running" if i.status == OrderItemStatus.ACTIVE else i.status,
             "start_time": _local(i.start_time, zone), "end_time": _local(i.end_time, zone),
             "minutes": _minutes(i, now)}
            for i in sorted(order.items.all(), key=lambda i: i.start_time)
        ],
        "payments": [
            {"mode": p.mode.name, "kind": p.kind, "amount": money.fmt(p.amount), "reference_no": p.reference_no,
             "paid_at": _local(p.paid_at, zone)}
            for p in sorted(order.payments.all(), key=lambda p: (p.paid_at, p.created_on)) if live
        ],
    }

