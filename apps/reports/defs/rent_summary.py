"""Rent Summary -- the client's sheet "Rent Summary Report".

Settled orders by **settle time** (the invoice's issue), the basis agreed for
collections (apps/rental/reports.py): one row per day x station, in one block
per state with its TOTAL, then the GRAND TOTAL. Credit notes are the approved
ones on those bills; Net After Credit Notes is the net less them. Payments are each
bill's advance and settlement less refunds, by mode.

The sheet's "Referance Number (AED)" is left out: a payment's reference has
no meaning summed per station (Rent Details lists them per order).
"""

from collections import defaultdict

from django.db.models import Exists, OuterRef, Q

from apps.rental.counted import counted
from apps.rental.models import OrderItem
from apps.rental.scoping import invoices_for
from apps.reports import common
from apps.reports.base import (
    COUNT,
    DATE,
    GRAND,
    MONEY,
    TOTAL,
    ZERO,
    Column,
    Kpi,
    Report,
    Row,
    paged,
    total_of,
)

PAY = {"cash": "Paid By Cash (AED)", "card": "Paid By Card (AED)", "tap": "Paid By Tap & Pay (AED)",
       "upi": "Paid By UPI (AED)", "other": "Paid By Other (AED)"}


class RentSummary(Report):
    slug = "rent-summary"
    title = "Rent Summary"
    sheet_title = "Rent Summary Report"
    page_code = "reports.rent_summary"
    # Filters (client, 22 and 24 Nov 2026): who, which tablet, how paid, which
    # discount, and which vehicles -- a bill is kept when any of its vehicles
    # matches, and shows those vehicles' share of it (as Consolidated). No customer or
    # order filters: Rent Details has those.
    # Vehicle No (client, 22 Dec 2026) picks one vehicle: its share of each bill, as the others.
    filters = ("state", "branch", "cashier", "device", "payment_mode", "discount", "category",
               "vehicle_type", "vehicle", "time_from", "time_to")
    unit = ("branch-day", "branch-days")
    empty = "No orders were settled in this range."
    description = "Settled orders per day and branch, by state, with how they were paid."

    def build(self, ctx, page=None, per_page=None):
        f = ctx.f
        # a cancelled order's (voided) invoice counts nowhere -- apps/rental/counted.py
        invoices = common.place(counted(invoices_for(ctx.user)).filter(issued_at__gte=f.since, issued_at__lt=f.until), f)
        invoices = common.cashier(invoices, f)
        # The time window checks the booking time (owner, 10 Dec 2026), not the issue time.
        invoices = common.time_window(invoices, f, "order__booked_at")
        if f.any_vehicle:
            invoices = invoices.filter(Exists(OrderItem.objects.filter(common.vehicle_q(f),
                                                                       order=OuterRef("order"))))
        invoices = common.discount(common.payment_mode(invoices, f), f, invoice="")
        if f.get("device"):
            invoices = invoices.filter(Q(device__name__icontains=f.get("device"))
                                       | Q(device__device_registration_id__icontains=f.get("device")))
        invoices = list(invoices.select_related("branch__location__state")
                        .only("id", "order_id", "issued_at", "net_amount", "branch__name",
                              "branch__location__state__name"))
        order_ids = [i.order_id for i in invoices]
        paid = common.payments_by_order(order_ids)
        credited = common.credit_notes_by_order(order_ids)
        # A vehicle filter shows those vehicles' share of each bill, by fare (owner, 17 Dec 2026).
        shares = common.fare_shares(order_ids, f, ctx.places) if f.any_vehicle else None

        groups = defaultdict(lambda: {"orders": 0, "net": ZERO, "credit": ZERO,
                                      **{k: ZERO for k in common.PAY_KEYS}})
        for invoice in invoices:
            branch = invoice.branch
            key = (branch.location.state.name, invoice.issued_at.astimezone(ctx.zone).date(), branch.name)
            g = groups[key]
            g["orders"] += 1
            credit = credited.get(invoice.order_id) or ZERO
            if shares is not None:
                share = shares[invoice.order_id]
                g["net"] += share.of(invoice.net_amount)
                g["credit"] += share.of(credit)
                modes = share.of_modes(paid[invoice.order_id])
            else:
                g["net"] += invoice.net_amount
                g["credit"] += credit
                modes = paid[invoice.order_id]
            for k, v in modes.items():
                g[k] += v

        with_other = any(g["other"] for g in groups.values())
        columns = [
            Column("date", "Date", DATE, width=12),
            Column("state", "State", width=16),
            Column("branch", "Branch", width=26),
            Column("orders", "Total No Of Order", COUNT),
            Column("net", "Net Bill Amount (AED)", MONEY),
            Column("credit", "Credit Note Amount (AED)", MONEY),
            Column("actual", "Net After Credit Notes (AED)", MONEY),
            *common.pay_columns(PAY, with_other),
        ]

        rows, data = [], []
        for state in sorted({k[0] for k in groups}):
            block = []
            for key in sorted(k for k in groups if k[0] == state):
                g = groups[key]
                block.append(Row({"date": key[1], "state": state, "branch": key[2], "orders": g["orders"],
                                  "net": g["net"], "credit": g["credit"], "actual": g["net"] - g["credit"],
                                  **common.pay_cells(g)}))
            rows += block
            rows.append(Row(total_of(block, columns), TOTAL, label="TOTAL"))
            data += block

        grand = total_of(data, columns)
        if rows:
            rows.append(Row(grand, GRAND, label="GRAND TOTAL"))
        return paged(
            rows, page, per_page, columns=columns, total=grand, count=len(data), blocks=True,
            kpis=[Kpi("Orders", grand.get("orders", 0), COUNT), Kpi("Net bill", grand.get("net", ZERO)),
                  Kpi("Credit notes", grand.get("credit", ZERO)),
                  Kpi("Net after credit notes", grand.get("actual", ZERO))],
        )
