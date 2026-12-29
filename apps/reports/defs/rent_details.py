"""Rent Details -- the client's sheet "Rent Details Report".

Orders **booked** in the range, newest last, one block per order: the order's
columns once (merged down its vehicle rows in Excel), then one row per
vehicle line. Paged by order in SQL; the TOTAL is worked out in SQL over every
order the filters find, never from one page.

Rules agreed with the owner (29 Oct 2026):
- The discount is on the whole bill, so Supervisor Discount (a manager's
  discount, or a complimentary bill), Discount Card, Card Type and Card Grade
  are order columns, not vehicle ones.
- With a category, vehicle type or vehicle number filter, an order is listed
  when any of its lines matches and only the matching lines are shown. Its
  amounts are the matching vehicles' share of the bill, by fare (owner, 17 Dec
  2026), its payments by mode too (client, 29 Dec 2026; common.fare_shares).
- A line's Initial and Total Fare are shown for billed lines only (out now, or
  back); a replaced, removed or cancelled line is not billed and shows a dash,
  so the fares add up to the order's Initial Order Amount.
- Status filter: Running, Partially Received (an order with every vehicle back
  but not yet settled counts here too), Received (settled), Replaced (has a
  replaced line), Cancelled, Complimentary, Direct Rent, Discounted (a card or
  manager discount on the bill).
"""

from django.db.models import (
    Case,
    Count,
    DecimalField,
    Exists,
    F,
    OuterRef,
    Prefetch,
    Q,
    Subquery,
    Sum,
    When,
)
from django.db.models.functions import Coalesce

from apps.rental import order_status
from apps.rental.counted import counted, counted_q, counts
from apps.rental.models import (
    CreditNote,
    CreditNoteStatus,
    DiscountSource,
    OrderItem,
    OrderItemStatus,
    OrderStatus,
    Payment,
    PaymentKind,
)
from apps.rental.reports import _with_status
from apps.rental.scoping import orders_for
from apps.rental.views import is_free_item, package_label
from apps.reports import common
from apps.reports.base import (
    COUNT,
    DATETIME,
    GRAND,
    MONEY,
    PERCENT,
    ZERO,
    Column,
    Kpi,
    Report,
    Result,
    Row,
    local,
    window,
)

PAY = {"cash": "Paid By Cash", "card": "Paid By Card", "tap": "Paid By Tap & Pay", "upi": "Paid By UPI",
       "other": "Paid By Other"}
STATUS_LABELS = order_status.LABELS
def _package(details):
    """The package on a vehicle row, with "(free)" for a free vehicle."""
    label = package_label(details)
    return f"{label} (free)" if label and is_free_item(details) else label


LINE_LABELS = {OrderItemStatus.ACTIVE: "Running", OrderItemStatus.RETURNED: "Received",
               OrderItemStatus.REPLACED: "Replaced", OrderItemStatus.REMOVED: "Removed",
               OrderItemStatus.CANCELLED: "Cancelled"}
# A card and a manager discount may share a bill (owner, 13 Nov 2026): the
# "card discount" and "supervisor" columns show each one's own amount as sent
# (together they may be more than the bill took off); a complimentary is
# supervisor, its whole discount.
_CARD = (DiscountSource.CARD, DiscountSource.CARD_MANAGER)
_DISCOUNTED = (DiscountSource.CARD, DiscountSource.MANAGER, DiscountSource.CARD_MANAGER)


def _part(field, source):
    """A discount's own amount in SQL, as Invoice.card_part / manager_part:
    the stored one, or the whole discount of a one-discount bill of `source`."""
    return Coalesce(f"invoice__{field}", Case(When(invoice__discount_source=source,
                                                   then=F("invoice__discount_amount"))), output_field=_DEC)
_DEC = DecimalField(max_digits=13, decimal_places=3)


def _sum(queryset, field):
    """A per-order sum as a subquery, 0 when there is nothing."""
    return Coalesce(Subquery(queryset.values("order").annotate(s=Sum(field)).values("s")[:1]),
                    ZERO, output_field=_DEC)


_MONEY_KEYS = ("initial", "collected", "balance", "rounding", "tax", "net", "credit", "actual", "supervisor",
               "card_discount", "bill")


def _money(order, invoice, credit, share, initial):
    """An order's money cells: the whole bill, or with `share` (a vehicle
    filter, owner 17 Dec 2026) the matching vehicles' part of each amount,
    by fare. A cancelled order's money is blank (apps/rental/counted.py)."""
    settled = order.status == OrderStatus.COMPLETED and invoice is not None
    live = counts(order)
    cut = share.of if share is not None else (lambda amount: amount)
    source = invoice.discount_source if settled else ""
    net = cut(order.net_amount) if settled else None
    tax = cut(order.tax_amount) if settled else None
    collected = cut(order.paid_amount) if live else None
    credit = cut(credit) if settled else None
    return {
        "initial": initial if live else None,
        "collected": collected,
        "balance": net - collected if live and settled else None,
        "rounding": cut(order.rounding_adjustment) if settled else None,
        "tax": tax,
        "net": net,
        "credit": credit,
        "actual": net - credit if settled else None,
        "supervisor": (cut(invoice.discount_amount if source == DiscountSource.COMPLIMENTARY
                           else invoice.manager_part or ZERO) if settled else None),
        "card_discount": cut(invoice.card_part or ZERO) if settled else None,
        "bill": net - tax if settled else None,
    }


class RentDetails(Report):
    slug = "rent-details"
    title = "Rent Details"
    sheet_title = "Rent Details Report"
    page_code = "reports.rent_details"
    filters = ("state", "branch", "cashier", "category", "vehicle_type", "customer", "phone", "order_no",
               "vehicle_no", "status", "time_from", "time_to")
    # The eight order statuses (owner, 3 Nov 2026), then three bill filters.
    statuses = (*order_status.CHOICES, ("complimentary", "Complimentary"),
                ("direct_rent", "Direct Rent"), ("discounted", "Discounted"))
    unit = ("order", "orders")
    empty = "No orders were booked in this range."
    description = "Every order booked in the range, with its bill, payments and each vehicle."

    def orders(self, ctx):
        f = ctx.f
        qs = orders_for(ctx.user).filter(booked_at__gte=f.since, booked_at__lt=f.until)
        qs = common.time_window(qs, f, "booked_at")
        qs = common.customer(common.cashier(common.place(qs, f), f, order=""), f, order="")
        if f.any_vehicle:
            qs = qs.filter(Exists(OrderItem.objects.filter(common.vehicle_q(f), order=OuterRef("pk"))))
        qs = _with_status(qs)
        status = f.get("status")
        if status:
            qs = qs.filter({
                **{value: Q(app_status=value) for value in order_status.VALUES},
                "complimentary": Q(invoice__discount_source=DiscountSource.COMPLIMENTARY),
                "direct_rent": Q(is_direct_bill=True),
                "discounted": Q(invoice__discount_source__in=_DISCOUNTED),
            }[status])
        return qs

    def size(self, ctx):
        return self.orders(ctx).count()

    def columns(self, with_other):
        order = "order"
        return [
            Column("branch", "Branch", part=order, width=22),
            Column("order_no", "Order Number", part=order, width=20),
            Column("booked", "Order Date And Time", DATETIME, part=order, width=21),
            Column("status", "Order Status", part=order, width=17),
            Column("open_by", "Open By", part=order, width=28),
            Column("close_by", "Close By", part=order, width=28),
            Column("customer", "Customer Name", part=order, width=20),
            Column("phone", "Phone No", part=order, width=16),
            Column("initial", "Initial Order Amount (AED)", MONEY, part=order),
            Column("collected", "Collected  Amount (AED)", MONEY, part=order),
            # What the customer left unpaid on a settled bill (owner, 27 Nov 2026).
            Column("balance", "Balance to Pay (AED)", MONEY, part=order),
            Column("rounding", "Rounded Difference", MONEY, part=order),
            Column("tax_pct", "Tax Percentage", PERCENT, part=order, width=10),
            Column("tax", "Tax Amount (AED)", MONEY, part=order),
            Column("net", "Net Amount (AED)", MONEY, part=order),
            Column("credit", "Credit Note Amount (AED)", MONEY, part=order),
            Column("actual", "Net After Credit Notes (AED)", MONEY, part=order),
            *common.pay_columns(PAY, with_other, part=order),
            Column("refs", "Referance Number", part=order, width=18),
            Column("vehicle_no", "Vehicle Number", part="line", width=14),
            Column("vehicle_status", "Vehicle Status", part="line", width=13),
            # The package the tablet applied to the vehicle (owner, 10 Nov 2026).
            Column("package", "Package", part="line", width=26),
            Column("start", "Start Date And Time", DATETIME, part="line", width=21),
            Column("exit", "Exit Date And Time", DATETIME, part="line", width=21),
            Column("initial_fare", "Initial Fare Amount (AED)", MONEY, part="line"),
            Column("total_fare", "Total Fare Amount (AED)", MONEY, part="line"),
            Column("supervisor", "SupervisorDiscount Amount (AED)", MONEY, part=order),
            Column("card_discount", "Discount Card (AED)", MONEY, part=order),
            Column("card_type", "Card Type", part=order, width=14),
            Column("card_grade", "Card Grade", part=order, width=22),
            Column("bill", "Bill Amount (AED)", MONEY, part=order),
        ]

    def build(self, ctx, page=None, per_page=None):
        f = ctx.f
        orders = self.orders(ctx)
        size = orders.count()
        page, pages, start, stop = window(size, page, per_page)
        ids = orders.values("pk")

        lines = OrderItem.objects.filter(order__in=ids)
        shown_lines = lines.filter(common.vehicle_q(f)) if f.any_vehicle else lines
        totals = (self._split_totals(orders, shown_lines, ctx) if f.any_vehicle
                  else self._totals(orders, ids, shown_lines))
        with_other = bool(totals["pay_other"])
        columns = self.columns(with_other)

        chunk = list(
            orders.order_by("booked_at", "pk")[start:stop]
            .select_related("branch", "invoice__issued_by__employee", "created_by__employee",
                            "discount_claim__card_type", "discount_claim__card_grade")
            .annotate(
                initial=_sum(OrderItem.objects.filter(order=OuterRef("pk"), status__in=common.BILLING), "base_fare"),
            )
            .prefetch_related(Prefetch(
                "items", to_attr="shown",
                queryset=OrderItem.objects.filter(common.vehicle_q(f)).select_related("vehicle")
                .order_by("start_time", "pk"),
            ))
        )
        page_ids = [o.pk for o in chunk]
        paid = common.payments_by_order(page_ids)
        refs = common.references_by_order(page_ids)
        credited = common.credit_notes_by_order(page_ids)
        shares = common.fare_shares(page_ids, f, ctx.places) if f.any_vehicle else {}
        rows = [self._row(o, ctx, paid[o.pk], refs.get(o.pk, ""), credited.get(o.pk) or ZERO, shares.get(o.pk))
                for o in chunk]
        if rows and stop == size:
            rows.append(Row(totals, GRAND, label="TOTAL"))
        return Result(
            columns=columns, rows=rows, total=totals, count=size, page=page, pages=pages,
            first=start + 1 if stop > start else 0, last=stop, size=size,
            # Owner, 14 Dec 2026: Net after credit notes in place of Vehicles.
            kpis=[Kpi("Orders", size, COUNT), Kpi("Net amount", totals["net"]),
                  Kpi("Net after credit notes", totals["actual"]), Kpi("Collected", totals["collected"]),
                  # Client, 14 Dec 2026: the whole range's, as the TOTAL row shows them.
                  Kpi("Balance to pay", totals["balance"]), Kpi("Credit notes", totals["credit"])],
        )

    def _row(self, order, ctx, paid, refs, credit, share=None):
        """One order's block. `share`: a vehicle filter's Share of this order --
        its amounts are then the matching vehicles' part, payments too."""
        invoice = getattr(order, "invoice", None)
        settled = order.status == OrderStatus.COMPLETED and invoice is not None
        source = invoice.discount_source if settled else ""
        claim = order.discount_claim if source in _CARD else None
        initial = order.initial
        if share is not None:
            initial = sum((i.base_fare or ZERO for i in order.shown if i.status in common.BILLING), ZERO)
        cells = {
            "branch": order.branch.name,
            "order_no": order.order_no,
            "booked": local(order.booked_at, ctx.zone),
            "status": STATUS_LABELS.get(order.app_status, order.app_status),
            "open_by": common.person(order.created_by),
            "close_by": common.person(invoice.issued_by) if settled else None,
            "customer": order.customer_name,
            "phone": order.customer_mobile,
            "tax_pct": order.tax_percentage if settled else None,
            **_money(order, invoice, credit, share, initial),
            **common.pay_cells(share.of_modes(paid) if share is not None else paid),
            "refs": refs or None,
            "card_type": claim.card_type.name if claim else None,
            "card_grade": claim.card_grade.name if claim else None,
        }
        live = counts(order)
        lines = []
        for item in order.shown:
            billed = item.status in common.BILLING and live
            lines.append({
                "vehicle_no": item.vehicle.vehicle_code,
                "vehicle_status": LINE_LABELS.get(item.status, item.status),
                "package": _package(item.package_details) or None,
                "start": local(item.start_time, ctx.zone),
                "exit": local(item.end_time, ctx.zone),
                "initial_fare": item.base_fare if billed else None,
                "total_fare": item.total_amount if billed else None,
            })
        return Row(cells, lines=lines)

    def _split_totals(self, orders, shown_lines, ctx):
        """The TOTAL under a vehicle filter: the sum of every listed order's
        split cells, built the way each row is -- so it equals the rows."""
        listed = list(orders.select_related("invoice").prefetch_related(Prefetch(
            "items", to_attr="shown", queryset=OrderItem.objects.filter(common.vehicle_q(ctx.f)))))
        ids = [o.pk for o in listed]
        shares = common.fare_shares(ids, ctx.f, ctx.places)
        credited = common.credit_notes_by_order(ids)
        paid = common.payments_by_order(ids)
        out = dict.fromkeys(_MONEY_KEYS, ZERO)
        modes = dict.fromkeys(common.PAY_KEYS, ZERO)
        for order in listed:
            initial = sum((i.base_fare or ZERO for i in order.shown if i.status in common.BILLING), ZERO)
            cells = _money(order, getattr(order, "invoice", None), credited.get(order.pk) or ZERO,
                           shares[order.pk], initial)
            for key in _MONEY_KEYS:
                out[key] += cells[key] or ZERO
            for key, amount in shares[order.pk].of_modes(paid[order.pk]).items():
                modes[key] += amount
        fares = counted(shown_lines.filter(status__in=common.BILLING)).aggregate(
            initial_fare=Coalesce(Sum("base_fare"), ZERO, output_field=_DEC),
            total_fare=Coalesce(Sum("total_amount"), ZERO, output_field=_DEC))
        return {**out, **common.pay_cells(modes), **fares,
                "_vehicles": shown_lines.aggregate(n=Count("pk"))["n"]}

    def _totals(self, orders, ids, shown_lines):
        """Every order the filters find, each counted once; the line columns over
        the lines shown."""
        # A cancelled order is in `orders` (listed) but none of its money is
        # summed (apps/rental/counted.py).
        settled = Q(status=OrderStatus.COMPLETED)
        agg = orders.aggregate(
            collected=Coalesce(Sum("paid_amount", filter=counted_q("")), ZERO, output_field=_DEC),
            rounding=Coalesce(Sum("rounding_adjustment", filter=settled), ZERO, output_field=_DEC),
            tax=Coalesce(Sum("tax_amount", filter=settled), ZERO, output_field=_DEC),
            net=Coalesce(Sum("net_amount", filter=settled), ZERO, output_field=_DEC),
            balance=Coalesce(Sum(F("net_amount") - F("paid_amount"), filter=settled & counted_q("")), ZERO,
                             output_field=_DEC),
            complimentary=Coalesce(Sum("invoice__discount_amount", filter=settled & Q(
                invoice__discount_source=DiscountSource.COMPLIMENTARY)), ZERO, output_field=_DEC),
            manager=Coalesce(Sum(_part("manager_discount_amount", DiscountSource.MANAGER), filter=settled),
                             ZERO, output_field=_DEC),
            card_discount=Coalesce(Sum(_part("card_discount_amount", DiscountSource.CARD), filter=settled),
                                   ZERO, output_field=_DEC),
        )
        credit = (counted(CreditNote.objects.filter(order__in=ids, status=CreditNoteStatus.APPROVED))
                  .aggregate(s=Coalesce(Sum("net_amount"), ZERO, output_field=_DEC))["s"])
        initial = (counted(OrderItem.objects.filter(order__in=ids, status__in=common.BILLING))
                   .aggregate(s=Coalesce(Sum("base_fare"), ZERO, output_field=_DEC))["s"])
        fares = counted(shown_lines.filter(status__in=common.BILLING)).aggregate(
            initial_fare=Coalesce(Sum("base_fare"), ZERO, output_field=_DEC),
            total_fare=Coalesce(Sum("total_amount"), ZERO, output_field=_DEC))
        paid = dict.fromkeys(common.PAY_KEYS, ZERO)
        for row in (counted(Payment.objects.filter(order__in=ids)).values("mode__name", "kind")
                    .annotate(total=Sum("amount")).order_by()):
            sign = -1 if row["kind"] == PaymentKind.REFUND else 1
            paid[common.bucket(row["mode__name"])] += sign * (row["total"] or ZERO)
        return {
            "initial": initial, "collected": agg["collected"], "balance": agg["balance"],
            "rounding": agg["rounding"], "tax": agg["tax"], "net": agg["net"], "credit": credit,
            "actual": agg["net"] - credit, **common.pay_cells(paid),
            "supervisor": agg["complimentary"] + agg["manager"], "card_discount": agg["card_discount"],
            "bill": agg["net"] - agg["tax"], **fares,
            "_vehicles": shown_lines.aggregate(n=Count("pk"))["n"],
        }
