"""Discount Details -- settled bills with a regular discount: the manager-
approved one, not the discount card (owner, 14 Dec 2026). Card Discount Details
keeps the card's. By settle time.

The operator asks on the tablet; a manager approves a rule -- a percentage or
a fixed AED amount, since the bill is not made yet -- and the settle applies it
(OrderRequest kind discount). On a bill with a card discount too
(discount_source card_manager) both parts are shown, so Bill - Discount - Card
Discount + rounding = Net. A voided bill counts nowhere (apps/rental/counted.py).
"""

from apps.rental.models import DiscountSource, DiscountType, OrderRequestKind
from apps.reports.base import COUNT, GRAND, MONEY, ZERO, Column, Kpi, Row, paged, total_of
from apps.reports.defs.complimentary import ApprovedBillReport


def rule(request):
    """The approved rule as the manager set it: '10 %' or 'AED 20.000'."""
    if request is None or request.discount_value is None:
        return None
    if request.discount_type == DiscountType.PERCENT:
        return f"{request.discount_value.normalize():f} %"
    return f"AED {request.discount_value:.3f}"


class DiscountDetails(ApprovedBillReport):
    slug = "discount-details"
    title = "Discount Details"
    sheet_title = "Discount Details Report"
    page_code = "reports.discount_details"
    empty = "No bill took an approved discount in this range."
    description = "Settled bills with a manager-approved discount: the rule, the amount and who approved it."
    sources = (DiscountSource.MANAGER, DiscountSource.CARD_MANAGER)
    request_kind = OrderRequestKind.DISCOUNT

    def build(self, ctx, page=None, per_page=None):
        invoices, requests = self.bills(ctx)
        columns = [
            *self.bill_columns(),
            Column("rule", "Discount Rule", width=14),
            Column("subtotal", "Bill Before Discount (AED)", MONEY),
            Column("discount", "Discount (AED)", MONEY),
            Column("card", "Card Discount (AED)", MONEY),
            Column("rounding", "Rounded Diff", MONEY),
            Column("net", "Net Bill (AED)", MONEY),
        ]
        rows = []
        for invoice in invoices:
            request = requests.get(invoice.order_id)
            rows.append(Row({
                **self.bill_cells(invoice, request, ctx), "rule": rule(request), "subtotal": invoice.subtotal,
                "discount": invoice.manager_part or ZERO, "card": invoice.card_part or ZERO,
                "rounding": invoice.rounding_adjustment, "net": invoice.net_amount,
            }))
        total = total_of(rows, columns)
        shown = rows + ([Row(total, GRAND, label="TOTAL")] if rows else [])
        return paged(shown, page, per_page, columns=columns, total=total, count=len(rows),
                     kpis=[Kpi("Discounted orders", len(rows), COUNT),
                           Kpi("Discount given", total.get("discount", ZERO)),
                           Kpi("Net billed", total.get("net", ZERO))])
