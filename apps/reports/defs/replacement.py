"""Replacement Details -- the client's sheet "Replacement Details Report".

One row per vehicle replaced in the range: the order, who replaced it and
when, the vehicle taken off and the one put on. A vehicle filter matches
either of the two. Cashier: the user who replaced it, opened the order or
closed it.

A replacement is either the tablet's replace call, or a remove and an add on
the same order within common.PAIR_WINDOW of each other, either way round --
how the operators actually swap a vehicle (owner, 14 Dec 2026: on live 275 of
276 swaps were a remove plus an add, every pair within 2 minutes). Pairing is
one to one (common.pair_remove_add). For a pair, the time and the person are
the add's: that is when the new vehicle went out.
"""

from django.db.models import Prefetch, Q

from apps.rental.models import OrderAction, OrderEvent, OrderItem
from apps.rental.scoping import orders_for
from apps.reports import common
from apps.reports.base import COUNT, DATETIME, Column, Kpi, Report, Row, local, paged


class ReplacementDetails(Report):
    slug = "replacement-details"
    title = "Replacement Details"
    sheet_title = "Replacement Details Report"
    page_code = "reports.replacement_details"
    filters = ("state", "branch", "cashier", "category", "vehicle_type", "customer", "phone", "order_no",
               "vehicle_no")
    unit = ("replacement", "replacements")
    empty = "No vehicle was replaced in this range."
    description = "Every vehicle swapped on a running order: when, by whom, and which for which."

    def build(self, ctx, page=None, per_page=None):
        f = ctx.f
        orders = common.place(common.customer(orders_for(ctx.user), f, order=""), f)
        cashier = f.get("cashier")
        swaps = []          # (when, event id, order id, user, old line, new line)

        # The replace call.
        events = OrderEvent.objects.filter(order__in=orders.values("pk"), action=OrderAction.REPLACE,
                                           happened_at__gte=f.since, happened_at__lt=f.until)
        if cashier:
            events = events.filter(Q(user_id=cashier) | Q(order__created_by_id=cashier)
                                   | Q(order__invoice__issued_by_id=cashier))
        if f.any_vehicle:
            events = events.filter(common.vehicle_q(f, "item__") | common.vehicle_q(f, "new_item__"))
        for e in events.select_related("user__employee", "item__vehicle", "new_item__vehicle"):
            swaps.append((e.happened_at, str(e.pk), e.order_id, e.user, e.item, e.new_item))

        # A remove and an add, paired. The orders that had either near the
        # range -- a pair can straddle its edge -- are paired whole, and a pair
        # is listed when its add falls in the range.
        near = (OrderEvent.objects.filter(order__in=orders.values("pk"),
                                          action__in=[OrderAction.REMOVE, OrderAction.ADD],
                                          happened_at__gte=f.since - common.PAIR_WINDOW,
                                          happened_at__lt=f.until + common.PAIR_WINDOW)
                .values_list("order_id", flat=True).distinct())
        pairs = common.swap_pairs(set(near))
        if pairs:
            ran_by_cashier = set()
            if cashier:
                ran_by_cashier = set(orders.filter(pk__in=pairs).filter(
                    Q(created_by_id=cashier) | Q(invoice__issued_by_id=cashier)).values_list("pk", flat=True))
            matching = None
            if f.any_vehicle:
                matching = set(OrderItem.objects.filter(order_id__in=pairs).filter(common.vehicle_q(f))
                               .values_list("pk", flat=True))
            for order_id, order_pairs in pairs.items():
                for remove, add in order_pairs:
                    if not f.since <= add.happened_at < f.until:
                        continue
                    if cashier and order_id not in ran_by_cashier \
                            and str(cashier) not in (str(remove.user_id), str(add.user_id)):
                        continue
                    if matching is not None and remove.item_id not in matching and add.new_item_id not in matching:
                        continue
                    swaps.append((add.happened_at, str(add.pk), order_id, add.user, remove.item, add.new_item))

        swaps.sort(key=lambda s: (s[0], s[1]))
        by_id = {o.pk: o for o in orders.filter(pk__in={s[2] for s in swaps}).select_related("branch")
                 .prefetch_related(Prefetch("items", queryset=OrderItem.objects.only("order_id", "status")))}

        columns = [
            Column("branch", "Branch", width=22),
            Column("order_no", "Order Number", width=20),
            Column("booked", "Order Date And Time", DATETIME, width=21),
            Column("status", "Order Status", width=17),
            Column("customer", "Customer Name", width=20),
            Column("phone", "Phone No", width=16),
            Column("replaced_at", "Replaced Date And Time", DATETIME, width=21),
            Column("replaced_by", "Replaced By", width=26),
            Column("old", "Old Vehicle Number", width=16),
            Column("new", "Replaced Vehicle Number", width=16),
            Column("vehicle_status", "Vehicle Status", width=14),
        ]
        rows = []
        for when, _, order_id, user, old, new in swaps:
            order = by_id[order_id]
            rows.append(Row({
                "branch": order.branch.name, "order_no": order.order_no,
                "booked": local(order.booked_at, ctx.zone), "status": common.order_status(order),
                "customer": order.customer_name, "phone": order.customer_mobile,
                "replaced_at": local(when, ctx.zone), "replaced_by": common.person(user),
                "old": old.vehicle.vehicle_code if old else None,
                "new": new.vehicle.vehicle_code if new else None,
                "vehicle_status": "Replaced",
            }))
        orders_count = len({r.cells["order_no"] for r in rows})
        return paged(rows, page, per_page, columns=columns, total=None, count=len(rows),
                     kpis=[Kpi("Replacements", len(rows), COUNT), Kpi("Orders", orders_count, COUNT),
                           Kpi("Branches", len({r.cells["branch"] for r in rows}), COUNT)])
