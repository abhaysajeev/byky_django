"""Complimentary Orders -- settled bills given free under an approved
complimentary request (owner, 14 Dec 2026). By settle time, like Rent Summary
and Rent Details.

The operator asks on the tablet, a manager approves, and the settle bills the
whole subtotal as the discount (Invoice.discount_source = complimentary). Value
Given is that subtotal: what the ride would have cost. A complimentary bill
cancelled afterwards (voided) counts nowhere (apps/rental/counted.py), so it is
not listed. Legacy showed these as rows of Report_RequestApproval_Report.

ApprovedBillReport is shared with Discount Details: a settled bill, the approved
request behind its discount, and the ride.
"""

from django.db.models import Exists, OuterRef, Prefetch

from apps.rental.counted import counted
from apps.rental.models import DiscountSource, OrderItem, OrderRequestKind
from apps.rental.scoping import invoices_for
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


class ApprovedBillReport(Report):
    """Settled, not voided bills with one of `sources`, and the approved
    `request_kind` request behind each."""

    filters = ("state", "branch", "cashier", "customer", "phone", "order_no", "vehicle_no")
    unit = ("order", "orders")
    sources = ()
    request_kind = None

    def bills(self, ctx):
        f = ctx.f
        # counted(): a bill cancelled afterwards (voided, its order cancelled) counts nowhere.
        invoices = counted(invoices_for(ctx.user).filter(discount_source__in=self.sources,
                                                         issued_at__gte=f.since, issued_at__lt=f.until))
        invoices = common.customer(common.cashier(common.place(invoices, f), f), f)
        if f.get("vehicle_no"):
            invoices = invoices.filter(Exists(OrderItem.objects.filter(common.vehicle_q(f),
                                                                       order=OuterRef("order_id"))))
        invoices = list(invoices.select_related("order", "branch", "issued_by__employee")
                        .prefetch_related(Prefetch("order__items",
                                                   queryset=OrderItem.objects.select_related("vehicle")))
                        .order_by("issued_at", "pk"))
        return invoices, common.approved_requests([i.order_id for i in invoices], self.request_kind)

    def bill_cells(self, invoice, request, ctx):
        """The columns every approved-bill report starts with."""
        order = invoice.order
        ends = [i.end_time for i in order.items.all() if i.status in common.BILLING and i.end_time]
        return {
            "settled": local(invoice.issued_at, ctx.zone), "invoice_no": invoice.invoice_no,
            "branch": invoice.branch.name, "customer": invoice.customer_name or order.customer_name,
            "phone": invoice.customer_mobile or order.customer_mobile, "vehicles": common.vehicles_of(order),
            "start": local(order.start_time, ctx.zone), "exit": local(max(ends), ctx.zone) if ends else None,
            "asked_by": common.person(request.requested_by) if request else None,
            "reason": request.reason if request else None,
            "approved_by": common.person(request.decided_by) if request else None,
            "approved": local(request.decided_at, ctx.zone) if request else None,
            "via": common.channel(request), "settled_by": common.person(invoice.issued_by),
        }

    @staticmethod
    def bill_columns():
        return [
            Column("settled", "Settled On", DATETIME, width=18),
            Column("invoice_no", "Invoice No", width=20),
            Column("branch", "Branch", width=22),
            Column("customer", "Customer Name", width=20),
            Column("phone", "Phone No", width=16),
            Column("vehicles", "Vehicle No", width=16),
            Column("start", "Start Date And Time", DATETIME, width=18),
            Column("exit", "Exit Date Time", DATETIME, width=18),
            Column("asked_by", "Requested By", width=24),
            Column("reason", "Reason", width=30),
            Column("approved_by", "Approved By", width=24),
            Column("approved", "Approved On", DATETIME, width=18),
            Column("via", "Approved Via", width=13),
            Column("settled_by", "Settled By", width=24),
        ]


class ComplimentaryOrders(ApprovedBillReport):
    slug = "complimentary-orders"
    title = "Complimentary Orders"
    sheet_title = "Complimentary Orders Report"
    page_code = "reports.complimentary_orders"
    empty = "No ride was given complimentary in this range."
    description = "Settled rides given free under an approved complimentary request, and their value."
    sources = (DiscountSource.COMPLIMENTARY,)
    request_kind = OrderRequestKind.COMPLIMENTARY

    def build(self, ctx, page=None, per_page=None):
        invoices, requests = self.bills(ctx)
        columns = [
            *self.bill_columns(),
            Column("value", "Value Given (AED)", MONEY),
        ]
        rows = []
        for invoice in invoices:
            rows.append(Row({**self.bill_cells(invoice, requests.get(invoice.order_id), ctx),
                             "value": invoice.subtotal}))
        total = total_of(rows, columns)
        shown = rows + ([Row(total, GRAND, label="TOTAL")] if rows else [])
        return paged(shown, page, per_page, columns=columns, total=total, count=len(rows),
                     kpis=[Kpi("Complimentary orders", len(rows), COUNT),
                           Kpi("Value given", total.get("value", ZERO)),
                           Kpi("Branches", len({i.branch_id for i in invoices}), COUNT)])
