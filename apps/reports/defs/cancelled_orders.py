"""Cancelled Orders -- running orders cancelled before settle (owner, 14 Dec 2026).

A cancel before settle always comes from an approved cancel request
(requests.cancel_order): the operator asks on the tablet and a manager approves,
or the back office cancels on the web, recorded as asked and approved by the
same person (requests.cancel_directly). So each row shows who asked, why, who
approved and where. Legacy showed these as rows of Report_RequestApproval_Report.

A settled bill cancelled afterwards (it has an invoice, voided) is not here: it
is in Cancelled Invoices, so nothing is listed twice. By cancel time.

Any money taken before the cancel stays recorded (an advance), with any refund
given back: Collected - Refunded = Kept explains it in the cash count. These
orders count in no other report (apps/rental/counted.py).
"""

from collections import defaultdict

from django.db.models import Exists, OuterRef, Prefetch, Q, Sum

from apps.rental.models import (
    OrderItem,
    OrderItemStatus,
    OrderRequest,
    OrderRequestKind,
    OrderRequestStatus,
    OrderStatus,
    Payment,
    PaymentKind,
)
from apps.rental.scoping import orders_for
from apps.reports import common
from apps.reports.base import (
    COUNT,
    DATETIME,
    GRAND,
    MONEY,
    ZERO,
    Column,
    Kpi,
    Report,
    Row,
    local,
    paged,
    total_of,
)

# A cancelled order's lines: the ones running at the cancel, and any returned
# before it. Removed and replaced lines were never part of the ride.
SHOWN = (OrderItemStatus.CANCELLED, OrderItemStatus.RETURNED)


def _money(order_ids):
    """{order_id: (collected, refunded)} -- every payment as recorded."""
    out = defaultdict(lambda: [ZERO, ZERO])
    rows = (Payment.objects.filter(order_id__in=list(order_ids))
            .values("order_id", "kind").annotate(total=Sum("amount")).order_by())
    for row in rows:
        out[row["order_id"]][1 if row["kind"] == PaymentKind.REFUND else 0] += row["total"] or ZERO
    return out


def _vehicles(order):
    return ", ".join(i.vehicle.vehicle_code for i in sorted(order.items.all(), key=lambda i: i.start_time)
                     if i.status in SHOWN) or None


class CancelledOrders(Report):
    slug = "cancelled-orders"
    title = "Cancelled Orders"
    sheet_title = "Cancelled Orders Report"
    page_code = "reports.cancelled_orders"
    filters = ("state", "branch", "cashier", "customer", "phone", "order_no", "vehicle_no")
    unit = ("order", "orders")
    empty = "No order was cancelled in this range."
    description = "Running orders cancelled before settle: who asked, why, who approved, and any money taken."

    def build(self, ctx, page=None, per_page=None):
        f = ctx.f
        orders = orders_for(ctx.user).filter(status=OrderStatus.CANCELLED, invoice__isnull=True,
                                             cancelled_at__gte=f.since, cancelled_at__lt=f.until)
        orders = common.customer(common.place(orders, f), f, order="")
        if f.get("cashier"):
            asked = OrderRequest.objects.filter(
                Q(requested_by_id=f.get("cashier")) | Q(decided_by_id=f.get("cashier")),
                order=OuterRef("pk"), kind=OrderRequestKind.CANCEL, status=OrderRequestStatus.APPROVED)
            orders = orders.filter(Q(created_by_id=f.get("cashier")) | Exists(asked))
        if f.get("vehicle_no"):
            orders = orders.filter(Exists(OrderItem.objects.filter(common.vehicle_q(f), order=OuterRef("pk"))))
        orders = list(orders.select_related("branch")
                      .prefetch_related(Prefetch("items", queryset=OrderItem.objects.select_related("vehicle")))
                      .order_by("cancelled_at", "pk"))
        ids = [o.pk for o in orders]
        cancels = common.approved_requests(ids, OrderRequestKind.CANCEL)
        money = _money(ids)

        columns = [
            Column("cancelled", "Cancelled On", DATETIME, width=18),
            Column("order_no", "Order No", width=20),
            Column("branch", "Branch", width=22),
            Column("customer", "Customer Name", width=20),
            Column("phone", "Phone No", width=16),
            Column("booked", "Booked On", DATETIME, width=18),
            Column("vehicles", "Vehicle No", width=16),
            Column("asked_by", "Requested By", width=24),
            Column("reason", "Reason", width=32),
            Column("approved_by", "Approved By", width=24),
            Column("via", "Approved Via", width=13),
            Column("note", "Approver's Note", width=28),
            Column("collected", "Collected (AED)", MONEY),
            Column("refunded", "Refunded (AED)", MONEY),
            Column("kept", "Kept (AED)", MONEY),
        ]
        rows = []
        for order in orders:
            cancel = cancels.get(order.pk)
            collected, refunded = money[order.pk]
            rows.append(Row({
                "cancelled": local(order.cancelled_at, ctx.zone), "order_no": order.order_no,
                "branch": order.branch.name, "customer": order.customer_name, "phone": order.customer_mobile,
                "booked": local(order.booked_at, ctx.zone), "vehicles": _vehicles(order),
                "asked_by": common.person(cancel.requested_by) if cancel else None,
                "reason": cancel.reason if cancel else None,
                "approved_by": common.person(cancel.decided_by) if cancel else None,
                "via": common.channel(cancel), "note": cancel.decision_note if cancel else None,
                "collected": collected, "refunded": refunded, "kept": collected - refunded,
            }))
        total = total_of(rows, columns)
        shown = rows + ([Row(total, GRAND, label="TOTAL")] if rows else [])
        return paged(shown, page, per_page, columns=columns, total=total, count=len(rows),
                     kpis=[Kpi("Cancelled orders", len(rows), COUNT),
                           Kpi("Branches", len({o.branch_id for o in orders}), COUNT),
                           Kpi("Collected", total.get("collected", ZERO)),
                           Kpi("Kept", total.get("kept", ZERO))])
