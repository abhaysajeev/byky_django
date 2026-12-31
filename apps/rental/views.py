"""Rental Management screens: the Orders and Invoices lists and details
(read-only, with the invoice print preview), and the Customer and Payment
Mode lists + drawers."""

import datetime
import uuid
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import CharField, Count, Q, Sum, Value
from django.http import Http404, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views import View

from apps.company import dial_codes
from apps.company import writes as company_writes
from apps.company.models import DialCode, PaymentMode, State
from apps.company.scoping import branches_for, companies_for, payment_modes_for
from apps.discount import scoping as card_scoping
from apps.discount.models import CardDiscountClaim, ClaimStatus
from apps.fleet import scoping as fleet_scoping
from apps.portal.permissions import PagePermissionMixin
from apps.portal.screens import PrivilegeScreenView
from apps.portal.services import has_permission
from apps.rental import blocked, drawers, forms, live, order_status, scoping, suspense
from apps.rental.letterhead import letterhead
from apps.rental.models import (
    CREDIT_NOTE_LIVE,
    CreditNoteSource,
    CreditNoteStatus,
    Customer,
    DiscountSource,
    Gender,
    IdType,
    Invoice,
    OrderAction,
    OrderItem,
    OrderItemStatus,
    OrderRequestKind,
    OrderRequestStatus,
    OrderStatus,
    PaymentKind,
    SuspenseKind,
    SuspenseStatus,
    full_number,
)
from apps.rental.request_links import back_to_list, with_list
from core import money
from core.ordering import recent_first
from core.timezones import business_date_for, zone_for
from theme import drawers as theme_drawers
from theme.views import ThemedTemplateView

ACTIONS = ("create", "read", "update", "delete", "print", "approve")


SUSPENSE_TABLET = "Web (suspense)"


def tablet_label(bill):
    """The tablet that made an order or invoice -- a suspense bill was made on the web."""
    return bill.device.device_registration_id if bill.device_id else SUSPENSE_TABLET


class RentalScreenView(PagePermissionMixin, ThemedTemplateView):
    """Shared by every rental screen: the lists its drawers resolve against,
    and the permission flags its buttons check."""

    drawer_specs = drawers.SPECS

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        context.update({
            "companies_list": list(companies_for(user).filter(is_active=True).values("id", "name")),
            "genders_list": [{"id": value, "name": label} for value, label in Gender.choices],
            "id_types_list": [{"id": value, "name": label} for value, label in IdType.choices],
            "perm": {action: has_permission(user, self.page_code, action) for action in ACTIONS},
        })
        return context

    def render_to_response(self, context, **response_kwargs):
        specs = theme_drawers.all_for_user(self.drawer_specs, self.request.user.sees_every_company)
        context.update(theme_drawers.resolve_all(specs, context))
        return super().render_to_response(context, **response_kwargs)


class CustomerListView(RentalScreenView):
    template_name = "rental/customer_list.html"
    page_code = "rental.customer"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        customers = recent_first(scoping.customers_for(self.request.user)).select_related("company")

        rows = []
        for i, customer in enumerate(customers):
            rows.append({
                "pk": customer.pk,
                "code": customer.customer_code,
                "name": customer.full_name,
                "id_no": customer.id_no,
                "mobile": f"{customer.mobile_country_code} {customer.mobile_no}".strip(),
                "email": customer.email,
                "star_rating": customer.star_rating,
                "status": "Blocked" if customer.is_blocked else "Active",
                "active": customer.is_active,
                "json_id": f"scr-record-customer-{i}",
                "fields_json": self._fields_json(customer),
            })

        context.update({
            "customers": rows,
            "active_count": sum(1 for row in rows if row["status"] == "Active"),
            "blocked_count": sum(1 for row in rows if row["status"] == "Blocked"),
            "save_url_customer": reverse("rental-customer-save"),
            "delete_url_customer": reverse("rental-customer-delete", args=[0]),
            "noun_customer": "Customer",
        })
        return context

    @staticmethod
    def _fields_json(customer):
        return {
            "pk": customer.pk,
            "company": customer.company_id,
            "first_name": customer.first_name,
            "last_name": customer.last_name,
            "gender": customer.gender,
            "date_of_birth": customer.date_of_birth.isoformat() if customer.date_of_birth else "",
            "nationality": customer.nationality,
            "id_type": customer.id_type,
            "id_no": customer.id_no,
            "mobile_country_code": customer.mobile_country_code,
            "mobile_no": customer.mobile_no,
            "mobile_full": customer.mobile_full,
            "email": customer.email,
            "address": customer.address,
            "remarks": customer.remarks,
            "is_blocked": customer.is_blocked,
            "block_reason": customer.block_reason,
            "was_blocked": "yes" if customer.is_blocked else "no",
            "unblock_reason": "",
            "is_active": customer.is_active,
        }


class BlockedCustomerListView(RentalScreenView):
    """Blocked Customers: blocked now, every block / unblock, Block / Unblock
    with a reason (apps/rental/blocked.py)."""

    template_name = "rental/blocked_customer_list.html"
    page_code = "rental.blocked_customer"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(blocked.context_for(self.request))
        return context


class BlockedCustomerExport(PagePermissionMixin, View):
    page_code = "rental.blocked_customer"
    required_action = "print"

    def get(self, request):
        return blocked.workbook(request)


class CustomerDelete(company_writes.EntityDeleteView):
    model = Customer
    page_code = "rental.customer"
    noun = "Customer"


class PaymentModeListView(RentalScreenView):
    """How a customer may pay. The operator app offers the active ones at
    checkout (POST /api/v1/{app}/payment-modes)."""

    template_name = "rental/payment_mode_list.html"
    page_code = "rental.payment_mode"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        modes = recent_first(payment_modes_for(self.request.user)).select_related("company")

        rows = []
        for i, mode in enumerate(modes):
            rows.append({
                "pk": mode.pk,
                "name": mode.name,
                "company": mode.company.name,
                "active": mode.is_active,
                "json_id": f"scr-record-payment-mode-{i}",
                "fields_json": {
                    "pk": mode.pk,
                    "company": mode.company_id,
                    "name": mode.name,
                    "is_active": mode.is_active,
                },
            })

        context.update({
            "payment_modes": rows,
            "show_company": self.request.user.sees_every_company,
            "save_url_payment_mode": reverse("rental-payment-mode-save"),
            "delete_url_payment_mode": reverse("rental-payment-mode-delete", args=[0]),
            "noun_payment_mode": "Payment Mode",
        })
        return context


class PaymentModeSave(company_writes.EntitySaveView):
    model = PaymentMode
    form_class = forms.PaymentModeForm
    page_code = "rental.payment_mode"
    noun = "Payment Mode"


class PaymentModeDelete(company_writes.EntityDeleteView):
    """Orders and payments point at a mode (PROTECT), so a used one is
    switched off rather than removed."""

    model = PaymentMode
    page_code = "rental.payment_mode"
    noun = "Payment Mode"


class RentalPrivilegeView(PrivilegeScreenView):
    """Rental Management's copy of the shared privilege grid."""

    page_code = "rental.privileges"
    module_code = "rental"
    module_label = "Rental Management"


# -- Orders (read-only: orders change only from the tablet) -----------------------

ORDERS_PER_PAGE = 50

# The order's display status, as every screen shows it (apps/rental/order_status.py).
ORDER_STATUSES = order_status.CHOICES


_APPLIED = {"base": "Base fare", "season": "Season fare", "special_price": "Special price"}


# Cancel order on the web order screen: hidden for now (client, 3 Nov 2026).
# The cancel endpoint and the tablet's cancel request are unchanged; set True
# to show the button again.
WEB_ORDER_CANCEL = False


def _fare_parts(details):
    """(price parts, extra-time rule) of the fare terms a vehicle line was
    priced on (the tablet's fare_details, as sent)."""
    if not isinstance(details, dict) or not details:
        return [], ""
    parts = [_APPLIED.get(details.get("applied"), "")]
    if details.get("base_fare") not in (None, ""):
        parts.append(f"AED {details['base_fare']}")
    if details.get("grace_minutes"):
        parts.append(f"grace {details['grace_minutes']} min")
    extra = ""
    if details.get("concurrent_fare") not in (None, "") and details.get("concurrent_interval_minutes"):
        extra = f"AED {details['concurrent_fare']} per extra {details['concurrent_interval_minutes']} min"
        if details.get("concurrent_grace_minutes"):
            extra += f" (grace {details['concurrent_grace_minutes']})"
    return [p for p in parts if p], extra


def fare_terms(details):
    """One line for the fare terms a vehicle line was priced on (the tablet's
    fare_details, owner 29 Oct 2026) -- e.g. "Special price · AED 50.00 ·
    grace 5 min · AED 15.00 per extra 15 min (grace 3)". "" when none were
    sent. Reads only what is there: the block is stored as the tablet sent it."""
    price, extra = _fare_parts(details)
    return " · ".join([*price, extra] if extra else price)


def fare_terms_lines(details):
    """The same terms on two lines for the order screen (owner, 3 Nov 2026):
    the package price ("Base fare · AED 50.00 · grace 4 min"), then the
    extra-time rule whole ("AED 10.00 per extra 6 min (grace 2)"). [] when no
    terms were sent."""
    price, extra = _fare_parts(details)
    return [line for line in (" · ".join(price), extra) if line]


def package_label(details):
    """The package applied to a vehicle line, for the screens (owner, 10 Nov
    2026): "Couple Scooter Ride · AED 7.500 off". Reads only name and
    amount_off from the tablet's package_details, as sent; "" when none."""
    if not isinstance(details, dict) or not details:
        return ""
    parts = [str(details.get("name") or "Package")]
    if details.get("amount_off") not in (None, "", 0, "0"):
        parts.append(f"AED {details['amount_off']} off")
    return " · ".join(parts)


def is_free_item(details):
    return isinstance(details, dict) and details.get("is_free_item") is True


def _status(value):
    return {"status": value, "status_label": order_status.label(value), "status_badge": order_status.BADGES[value]}


def _aed(value):
    """AED with the company's decimals (core/money.py, CR1)."""
    return f"AED {money.quantize(value):,}" if value is not None else None


def _day_bounds(day, zone):
    start = datetime.datetime.combine(day, datetime.time.min, tzinfo=zone)
    return start, start + datetime.timedelta(days=1)


def _date_param(value):
    try:
        return datetime.date.fromisoformat(value) if value else None
    except ValueError:
        return None


def _orders(request, zone):
    """The orders the list shows, narrowed by the query string."""
    params = request.GET
    orders = order_status.with_display_status(scoping.orders_for(request.user).select_related("branch", "device"))
    text = params.get("q", "").strip()
    if text:
        orders = orders.filter(Q(order_no__icontains=text) | Q(customer_name__icontains=text)
                               | Q(customer_mobile__icontains=text))
    if params.get("branch", "").isdigit():
        orders = orders.filter(branch_id=int(params["branch"]))
    if params.get("status") in order_status.VALUES:
        orders = orders.filter(display_status=params["status"])
    start, end = _date_param(params.get("from")), _date_param(params.get("to"))
    if start:
        orders = orders.filter(booked_at__gte=_day_bounds(start, zone)[0])
    if end:
        orders = orders.filter(booked_at__lt=_day_bounds(end, zone)[1])
    return orders.order_by("-booked_at")


def _order_kpis(user, branch_id, zone, company):
    """Right now and today, for the whole scope or one station -- never
    narrowed by the list's status or date filters."""
    orders = scoping.orders_for(user)
    items = OrderItem.objects.filter(order__in=orders)
    if branch_id:
        orders, items = orders.filter(branch_id=branch_id), items.filter(order__branch_id=branch_id)
    start, end = _day_bounds(business_date_for(company), zone)
    settled = orders.filter(status=OrderStatus.COMPLETED, completed_at__gte=start, completed_at__lt=end)
    return [
        {"label": "Active orders now", "value": orders.filter(status=OrderStatus.ACTIVE).count()},
        {"label": "Vehicles out now", "value": items.filter(status=OrderItemStatus.ACTIVE).count()},
        {"label": "Settled today", "value": settled.count()},
        {"label": "Settled revenue today",
         "value": _aed(settled.aggregate(total=Sum("net_amount"))["total"] or Decimal("0"))},
    ]


def _order_row(order):
    return {
        "order_no": order.order_no, "transaction_no": order.transaction_no, "booked_at": order.booked_at,
        "customer": order.customer_name, "mobile": order.customer_mobile,
        "station": order.branch.name, "tablet": tablet_label(order),
        **_status(order.display_status), "is_direct": order.is_direct_bill,
        "detail_url": reverse("rental-order-detail", args=[order.pk]),
    }


class OrderListView(RentalScreenView):
    template_name = "rental/order_list.html"
    page_code = "rental.order"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user, params = self.request.user, self.request.GET
        company = getattr(user, "company", None)
        zone = zone_for(company)
        page = Paginator(_orders(self.request, zone), ORDERS_PER_PAGE).get_page(params.get("page"))
        query = params.copy()
        query.pop("page", None)
        branch_id = int(params["branch"]) if params.get("branch", "").isdigit() else None
        context.update({
            "kpis": _order_kpis(user, branch_id, zone, company),
            "rows": [_order_row(order) for order in page.object_list],
            "page": page, "query": query.urlencode(), "params": params,
            "filtered": any(params.get(k) for k in ("q", "branch", "status", "from", "to")),
            "statuses": ORDER_STATUSES,
            "branches": list(branches_for(user).filter(is_active=True).order_by("name").values("id", "name")),
        })
        return context


_ACTION_LABEL = dict(OrderAction.choices)


def _event_summary(event):
    """One line for the history: what the call did, from its own record."""
    detail, action = event.detail or {}, event.action
    vehicle = event.item.vehicle.vehicle_name if event.item_id else ""
    new_vehicle = event.new_item.vehicle.vehicle_name if event.new_item_id else ""
    if "suspense_entry" in detail:          # a suspense bill's BOOK / SETTLE (apps/rental/suspense.py)
        order = event.order
        if action == OrderAction.BOOK:
            return f"Suspense bill · AED {order.net_amount}"
        if action == OrderAction.SETTLE:
            return f"Settled · Net AED {order.net_amount}"
    if action == OrderAction.BOOK:
        return f"{detail.get('items', 0)} vehicle(s) · advance AED {detail.get('advance', '0.00')}"
    if action == OrderAction.ADD:
        return f"{new_vehicle} · advance AED {detail.get('advance', '0.00')}"
    if action == OrderAction.REPLACE:
        return f"{vehicle} → {new_vehicle} · {detail.get('reason', '')}"
    if action == OrderAction.REMOVE:
        return f"{vehicle} · {detail.get('reason', '')}"
    if action == OrderAction.RETURN:
        return f"{vehicle} · {detail.get('run_minutes')} min · AED {detail.get('total_amount')}"
    if action == OrderAction.PAYMENT:
        return f"{str(detail.get('kind', '')).capitalize()} AED {detail.get('total')} · {detail.get('count')} entr" \
               f"{'y' if detail.get('count') == 1 else 'ies'}"
    if action == OrderAction.SETTLE:
        text = f"Net AED {detail.get('net_amount')} · discount AED {detail.get('discount_amount')}"
        missed = detail.get("not_applied")           # approvals the tablet settled without
        return f"{text} · approved but not applied: {', '.join(missed)}" if missed else text
    return ""


class OrderDetailView(RentalScreenView):
    template_name = "rental/order_detail.html"
    page_code = "rental.order"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        zone = zone_for(getattr(user, "company", None))
        order = (scoping.orders_for(user)
                 .select_related("branch", "device", "created_by", "discount_claim__card_type",
                                 "discount_claim__card_grade")
                 .filter(pk=self.kwargs["pk"]).first())
        if order is None:
            raise Http404("No such order.")

        items = list(order.items.select_related("vehicle__vehicle_type").order_by("start_time", "created_on"))
        replaced_by = {item.replaced_item_id: item for item in items if item.replaced_item_id}
        items_out = sum(1 for item in items if order_status.is_out(item))
        invoice = Invoice.objects.filter(order=order).select_related("issued_by", "voided_by").first()
        claim = order.discount_claim

        def local(moment):
            return moment.astimezone(zone) if moment else None

        context.update({
            "order": order, **_status(order_status.display_status(order, items)),
            "booked_at": local(order.booked_at), "start_time": local(order.start_time),
            "completed_at": local(order.completed_at), "cancelled_at": local(order.cancelled_at),
            "operator": order.created_by.display_name if order.created_by_id else "",
            "tablet": tablet_label(order),
            "discount_card": f"{claim.card_type.name} · {claim.card_grade.name}" if claim else "",
            "items": [
                {
                    "vehicle": item.vehicle.vehicle_name, "identifier": item.vehicle.identifier,
                    "vehicle_type": item.vehicle.vehicle_type.vehicle_type_name,
                    "status": item.status, "status_label": item.get_status_display(),
                    "package_minutes": item.package_minutes, "run_minutes": item.run_minutes,
                    "start_time": local(item.start_time), "expected_end_time": local(item.expected_end_time),
                    "end_time": local(item.end_time),
                    "base_fare": item.base_fare, "overtime_amount": item.overtime_amount,
                    "total_amount": item.total_amount, "reason": item.reason,
                    "replaced_by": replaced_by[item.pk].vehicle.vehicle_name if item.pk in replaced_by else "",
                    "fare_terms": fare_terms(item.fare_details),
                    "fare_lines": fare_terms_lines(item.fare_details),
                    "package": package_label(item.package_details),
                    "free_item": is_free_item(item.package_details),
                }
                for item in items
            ],
            "items_out": items_out,
            "payments": [
                {
                    "paid_at": local(payment.paid_at), "kind": payment.kind, "kind_label": payment.get_kind_display(),
                    "mode": payment.mode.name, "reference_no": payment.reference_no,
                    "reference_date": payment.reference_date,
                    "amount": -payment.amount if payment.kind == PaymentKind.REFUND else payment.amount,
                }
                for payment in order.payments.select_related("mode").order_by("paid_at", "created_on")
            ],
            "invoice": {
                "invoice_no": invoice.invoice_no, "issued_at": local(invoice.issued_at),
                "issued_by": invoice.issued_by.display_name, "net_amount": invoice.net_amount,
                # cancelled after settle (requests.cancel_settled): kept, marked void
                "is_void": invoice.is_void, "voided_at": local(invoice.voided_at),
                "voided_by": invoice.voided_by.display_name if invoice.voided_by_id else "",
                "void_reason": invoice.void_reason,
            } if invoice else None,
            # A system administrator may cancel a settled order's invoice (owner, 6 Nov 2026).
            "can_cancel_invoice": (getattr(user, "sees_every_company", False) and invoice is not None
                                   and not invoice.is_void and order.status == OrderStatus.COMPLETED),
            "cancel_invoice_url": reverse("rental-invoice-cancel", args=[order.pk]),
            "history": [
                {
                    "label": _ACTION_LABEL.get(event.action, event.action), "at": local(event.happened_at),
                    "who": event.user.display_name,
                    "tablet": event.device.device_registration_id if event.device_id else "",
                    "summary": _event_summary(event),
                }
                for event in order.events.select_related("user", "device", "item__vehicle", "new_item__vehicle")
                .order_by("happened_at", "received_at")
            ],
            "credit_note": credit_note_link(order),
            "requests": request_links(order),
            "list_url": reverse("rental-order-list"),
            # A running order may be cancelled straight from here by whoever
            # decides requests (they approve operators' cancels too).
            "can_cancel": (WEB_ORDER_CANCEL and order.status == OrderStatus.ACTIVE
                           and has_permission(user, "rental.request", "approve")),
            "cancel_url": reverse("rental-order-cancel", args=[order.pk]),
            "cancellation": _cancellation(order, local),
        })
        return context


def _cancellation(order, local):
    """Why and by whom a cancelled order was cancelled: its approved cancel
    request (asked on a tablet, or asked and approved on the web at once)."""
    if order.status != OrderStatus.CANCELLED:
        return None
    req = (order.requests.filter(kind=OrderRequestKind.CANCEL, status=OrderRequestStatus.APPROVED)
           .select_related("requested_by", "decided_by").first())
    if req is None:
        return None
    return {
        "reason": req.reason, "requested_by": req.requested_by.display_name if req.requested_by_id else "",
        "from_tablet": req.device_id is not None,
        "decided_by": req.decided_by.display_name if req.decided_by_id else "",
        "channel": req.get_decided_channel_display(), "decided_at": local(req.decided_at),
        "url": reverse("rental-request-detail", args=[req.pk]),
    }


def request_links(order):
    """The order's latest request of each kind, for the order page: the kind,
    the approved rule (or its state) and its page -- and its latest card-discount
    claim beside them (owner, 16 Nov 2026): a card and a manager discount can
    share a bill, and the claim lives in its own table."""
    latest = {}
    for req in order.requests.order_by("-requested_at"):
        latest.setdefault(req.kind, req)
    links = [
        {"kind": req.get_kind_display(), "label": rule_label(req), "status_label": req.get_status_display(),
         "applied_amount": req.applied_amount, "url": reverse("rental-request-detail", args=[req.pk])}
        for req in latest.values()
    ]
    claim = (order.card_claims.select_related("card_type", "card_grade")
             .order_by("-requested_at", "-created_on").first())
    if claim is not None:
        links.append(card_claim_link(claim))
    return links


def card_claim_link(claim):
    """One card-discount claim as an order-page request row: the card, its %, its
    state as the Requests page words it (Used once the bill took it, Closed when
    the settle cancelled it) and, once used, what the bill took off."""
    used = claim.status == ClaimStatus.REDEEMED
    return {
        "kind": "Card Discount",
        "label": f"{claim.card_type.name} · {claim.card_grade.name} · {claim.discount_percent:.2f}%",
        "status_label": {ClaimStatus.REDEEMED: "Used", ClaimStatus.CANCELLED: "Closed"}.get(
            claim.status, claim.get_status_display()),
        "applied_amount": claim.discount_amount if used else None,
        "url": reverse("discount-approval-detail", args=[claim.pk]),
    }


def credit_note_link(order):
    """The order's credit note -- waiting or issued -- for the order and
    invoice pages: number (or "Requested"), amount, status and its page."""
    note = order.credit_notes.filter(status__in=CREDIT_NOTE_LIVE).first()
    if note is None:
        return None
    return {
        "label": note.credit_note_no or "Requested", "status": note.status, "status_label": note.get_status_display(),
        "net_amount": note.net_amount, "tax_amount": note.tax_amount,
        "url": reverse("rental-credit-note-detail", args=[note.pk]),
    }


# -- Invoices (read-only: issued at settle, never edited) ---------------------------

INVOICES_PER_PAGE = 50


def _hhmm(minutes):
    return f"{minutes // 60:02d}:{minutes % 60:02d}" if minutes is not None else "—"


def _clock(moment):
    return moment.strftime("%I:%M %p") if moment else "—"


def _rate(amount, minutes):
    """The fare's extra-time rate, or a dash when the fare has none (the
    concurrent values are optional)."""
    if amount is None or not minutes:
        return "—"
    return f"{money.fmt(amount)}/{minutes} MINS"


def discount_lines(invoice):
    """The bill's discount lines: one, as always -- or, for a card and a manager
    discount on one bill (owner, 13 Nov 2026), one each, their own amounts as
    sent (together they may be more than discount_amount took off). `short` is
    the receipt's label, `label` the screen's."""
    if invoice.discount_source == DiscountSource.CARD_MANAGER:
        return [
            {"short": "Card Disc.", "label": "Card Discount", "amount": invoice.card_discount_amount,
             "percentage": invoice.card_discount_percentage},
            {"short": "Discount", "label": "Manager Discount", "amount": invoice.manager_discount_amount,
             "percentage": invoice.manager_discount_percentage},
        ]
    short, label = {"card": ("Card Disc.", "Card Discount"), "complimentary": ("Complimentary", "Complimentary")}.get(
        invoice.discount_source, ("Discount", "Discount"))
    return [{"short": short, "label": label, "amount": invoice.discount_amount,
             "percentage": invoice.discount_percentage}]


def _receipt(invoice, zone):
    """The printed tax invoice, laid out as the station's receipt -- one dict
    for the print preview and the detail page. Everything comes from the
    invoice's own copy, frozen at issue; only what it does not hold is read
    from the order (who opened it, the customer's ID, the fare's extra rate)."""
    order = invoice.order

    def local(moment):
        return moment.astimezone(zone) if moment else None

    items = list(invoice.items.select_related("order_item__fare").order_by("start_time"))
    lines = []
    for number, item in enumerate(items, start=1):
        fare = item.order_item.fare
        lines.append({
            "sno": f"{number:02d}", "vehicle": item.vehicle_name, "identifier": item.vehicle_identifier,
            "vehicle_type": item.vehicle_type, "package_minutes": item.package_minutes,
            "run_minutes": item.run_minutes,
            "base_rate": _rate(item.base_fare, item.package_minutes),
            "extra_rate": _rate(fare.concurrent_fare, fare.concurrent_interval_minutes) if fare else "—",
            "start_time": local(item.start_time), "end_time": local(item.end_time),
            "returned": _clock(local(item.end_time)), "duration": _hhmm(item.run_minutes),
            "base_fare": item.base_fare, "overtime_amount": item.overtime_amount, "amount": item.total_amount,
            "package": package_label(item.order_item.package_details),
            "free_item": is_free_item(item.order_item.package_details),
        })
    returned = max((item.end_time for item in items if item.end_time), default=None)
    run = sum(item.run_minutes or 0 for item in items) if items else None
    customer = order.customer
    issued = local(invoice.issued_at)
    return {
        "invoice_no": invoice.invoice_no, "issued_at": issued, "date": issued.strftime("%d-%m-%Y"),
        # The tablet's transaction number, as sent at booking (owner, 28 Oct 2026).
        "trans_no": order.transaction_no or "—",
        "station": invoice.branch_name, "emirate": invoice.branch.location.state.name,
        "company": print_company_name(invoice.company, invoice.company_name), "trn": invoice.company_trn or "—",
        # The printout's letterhead and footer: the station's device settings.
        "head": letterhead(invoice.branch, invoice.company, print_company_name(invoice.company, invoice.company_name)),
        "open_by": order.created_by.display_name if order.created_by_id else "—",
        "closed_by": invoice.issued_by.display_name,
        "starting_time": _clock(local(order.start_time)), "returning_time": _clock(local(returned)),
        "closing_time": _clock(issued),
        "lines": lines,
        "subtotal": invoice.subtotal, "discount_percentage": invoice.discount_percentage,
        "discount_amount": invoice.discount_amount, "discount_source": invoice.discount_source,
        "discount_label": {"card": "Card Disc.", "manager": "Discount", "complimentary": "Complimentary"}.get(
            invoice.discount_source, "Discount"),
        "discount_lines": discount_lines(invoice),
        "taxable_amount": invoice.net_amount - invoice.tax_amount,      # VAT is inside the net
        "tax_percentage": invoice.tax_percentage, "tax_amount": invoice.tax_amount,
        "rounding": invoice.rounding_adjustment, "net_amount": invoice.net_amount,
        "customer": invoice.customer_name or "—", "mobile": invoice.customer_mobile or "—",
        # A suspense bill for a new phone has no customer record (apps/rental/suspense.py).
        "id_type": customer.get_id_type_display() if customer and customer.id_type else "—",
        "id_no": (customer.id_no if customer else "") or "—",
        "star_rating": invoice.star_rating, "rating_remarks": invoice.rating_remarks,
        "balance": invoice.net_amount - order.paid_amount, "time": _hhmm(run),
        "payments": invoice.payments,
        "order_no": order.order_no, "tablet": tablet_label(invoice),
        "receipt_url": reverse("rental-invoice-receipt", args=[invoice.pk]),
        "credit_note": credit_note_link(order),
    }


def _invoices_for_receipt(user):
    return scoping.invoices_for(user).select_related(
        "order__customer", "order__created_by", "order__device", "order__branch", "branch__location__state",
        "device", "issued_by", "voided_by",
    )


def _invoices(request, zone):
    """The invoices the list shows, narrowed by the query string."""
    params = request.GET
    invoices = scoping.invoices_for(request.user).select_related("device", "issued_by")
    text = params.get("q", "").strip()
    if text:
        invoices = invoices.filter(Q(invoice_no__icontains=text) | Q(customer_name__icontains=text)
                                   | Q(customer_mobile__icontains=text))
    if params.get("branch", "").isdigit():
        invoices = invoices.filter(branch_id=int(params["branch"]))
    start, end = _date_param(params.get("from")), _date_param(params.get("to"))
    if start:
        invoices = invoices.filter(issued_at__gte=_day_bounds(start, zone)[0])
    if end:
        invoices = invoices.filter(issued_at__lt=_day_bounds(end, zone)[1])
    return invoices.order_by("-issued_at")


class InvoiceListView(RentalScreenView):
    template_name = "rental/invoice_list.html"
    page_code = "rental.invoice"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user, params = self.request.user, self.request.GET
        zone = zone_for(getattr(user, "company", None))
        page = Paginator(_invoices(self.request, zone), INVOICES_PER_PAGE).get_page(params.get("page"))
        query = params.copy()
        query.pop("page", None)
        context.update({
            "rows": [
                {
                    "invoice_no": invoice.invoice_no, "issued_at": invoice.issued_at.astimezone(zone),
                    "customer": invoice.customer_name, "mobile": invoice.customer_mobile,
                    "station": invoice.branch_name, "tablet": tablet_label(invoice),
                    "issued_by": invoice.issued_by.display_name,
                    "net_amount": invoice.net_amount, "tax_amount": invoice.tax_amount,
                    # cancelled after settle: listed with a VOID tag, not printable
                    "is_void": invoice.is_void,
                    "receipt_url": reverse("rental-invoice-receipt", args=[invoice.pk]),
                    "detail_url": reverse("rental-invoice-detail", args=[invoice.pk]),
                }
                for invoice in page.object_list
            ],
            "page": page, "query": query.urlencode(), "params": params,
            "filtered": any(params.get(k) for k in ("q", "branch", "from", "to")),
            "branches": list(branches_for(user).filter(is_active=True).order_by("name").values("id", "name")),
        })
        return context


class InvoiceReceiptView(PagePermissionMixin, View):
    """The receipt alone -- an HTML fragment the print preview loads."""

    page_code = "rental.invoice"

    def get(self, request, pk):
        invoice = _invoices_for_receipt(request.user).filter(pk=pk).first()
        if invoice is None:
            raise Http404("No such invoice.")
        if invoice.is_void:                    # cancelled: kept for the record, never printed again
            raise Http404("This invoice was cancelled.")
        bill = _receipt(invoice, zone_for(getattr(request.user, "company", None)))
        return render(request, "rental/partials/invoice_receipt.html", {"bill": bill})


class InvoicePrintView(PagePermissionMixin, View):
    """The tax invoice on A4, opened in its own tab by the preview's Print
    button (client, 22 Nov 2026): the preview's receipt itself, scaled up to
    the page -- no layout of its own."""

    page_code = "rental.invoice"

    def get(self, request, pk):
        invoice = _invoices_for_receipt(request.user).filter(pk=pk).first()
        if invoice is None:
            raise Http404("No such invoice.")
        if invoice.is_void:
            raise Http404("This invoice was cancelled.")
        bill = _receipt(invoice, zone_for(getattr(request.user, "company", None)))
        return render(request, "rental/print/invoice_a4.html", {
            "bill": bill, "autoprint": request.GET.get("print") != "0",
        })


class InvoiceDetailView(RentalScreenView):
    template_name = "rental/invoice_detail.html"
    page_code = "rental.invoice"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        invoice = _invoices_for_receipt(self.request.user).filter(pk=self.kwargs["pk"]).first()
        if invoice is None:
            raise Http404("No such invoice.")
        bill = _receipt(invoice, zone_for(getattr(self.request.user, "company", None)))
        context.update({
            "bill": bill,
            "list_url": reverse("rental-invoice-list"),
            "order_url": reverse("rental-order-detail", args=[invoice.order_id]),
            "can_issue_credit_note": bill["credit_note"] is None and not invoice.is_void
            and has_permission(self.request.user, "rental.credit_note", "create"),
            "void": {"at": invoice.voided_at.astimezone(zone_for(getattr(self.request.user, "company", None))),
                     "by": invoice.voided_by.display_name if invoice.voided_by_id else "",
                     "reason": invoice.void_reason} if invoice.is_void else None,
            "issue_credit_note_url": reverse("rental-credit-note-issue", args=[invoice.pk]),
            "issue_max": invoice.order.net_amount,
            "issue_tax_percentage": invoice.tax_percentage,
        })
        return context


# -- Credit notes (requested on a tablet or issued here; apps/rental/credit_notes.py) --

CREDIT_NOTES_PER_PAGE = 50
# The list's tabs, one per state -- as the Card Discount Approval screen.
CREDIT_NOTE_TABS = [
    (CreditNoteStatus.PENDING, "Pending"), (CreditNoteStatus.APPROVED, "Approved"),
    (CreditNoteStatus.REJECTED, "Rejected"), (CreditNoteStatus.CANCELLED, "Cancelled"),
]


def _credit_notes(request, zone):
    """The credit notes the list's filters match, every state -- the tab
    picks the state, so its counts come from the same filters."""
    params = request.GET
    notes = scoping.credit_notes_for(request.user).select_related("order", "invoice", "branch")
    text = params.get("q", "").strip()
    if text:
        notes = notes.filter(Q(order__order_no__icontains=text) | Q(credit_note_no__icontains=text)
                             | Q(invoice__customer_name__icontains=text)
                             | Q(invoice__customer_mobile__icontains=text))
    if params.get("source") in CreditNoteSource.values:
        notes = notes.filter(source=params["source"])
    if params.get("branch", "").isdigit():
        notes = notes.filter(branch_id=int(params["branch"]))
    start, end = _date_param(params.get("from")), _date_param(params.get("to"))
    if start:
        notes = notes.filter(created_on__gte=_day_bounds(start, zone)[0])
    if end:
        notes = notes.filter(created_on__lt=_day_bounds(end, zone)[1])
    return notes


class CreditNoteListView(RentalScreenView):
    template_name = "rental/credit_note_list.html"
    page_code = "rental.credit_note"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user, params = self.request.user, self.request.GET
        zone = zone_for(getattr(user, "company", None))
        tab = params.get("tab", CreditNoteStatus.PENDING)
        if tab not in dict(CREDIT_NOTE_TABS):
            tab = CreditNoteStatus.PENDING
        notes = _credit_notes(self.request, zone)
        counts = dict(notes.order_by().values_list("status").annotate(n=Count("pk")))
        page = Paginator(notes.filter(status=tab).order_by("-created_on"),
                         CREDIT_NOTES_PER_PAGE).get_page(params.get("page"))
        # Tabs keep the other filters; the pager keeps the tab too.
        filters = params.copy()
        for key in ("page", "tab"):
            filters.pop(key, None)
        query = filters.copy()
        query["tab"] = tab
        context.update({
            "tab": tab,
            "tab_label": dict(CREDIT_NOTE_TABS)[tab],
            "tabs": [{"value": value, "label": label, "count": counts.get(value, 0)}
                     for value, label in CREDIT_NOTE_TABS],
            "filter_query": filters.urlencode(),
            "rows": [
                {
                    "number": note.credit_note_no or "Request", "created_on": note.created_on.astimezone(zone),
                    "invoice_no": note.invoice.invoice_no, "customer": note.invoice.customer_name,
                    "mobile": note.invoice.customer_mobile, "station": note.branch.name,
                    "source": note.source, "source_label": "Tablet" if note.source == CreditNoteSource.DEVICE
                    else "Web", "net_amount": note.net_amount, "status": note.status,
                    "status_label": note.get_status_display(),
                    "detail_url": reverse("rental-credit-note-detail", args=[note.pk]),
                }
                for note in page.object_list
            ],
            "page": page, "query": query.urlencode(), "params": params,
            "filtered": any(params.get(k) for k in ("q", "source", "branch", "from", "to")),
            "branches": list(branches_for(user).filter(is_active=True).order_by("name").values("id", "name")),
        })
        return context


def _credit_note_for(user, pk):
    note = (scoping.credit_notes_for(user)
            .select_related("order", "invoice", "branch", "device", "requested_by", "decided_by", "created_by")
            .filter(pk=pk).first())
    if note is None:
        raise Http404("No such credit note.")
    return note


class CreditNoteDetailView(RentalScreenView):
    template_name = "rental/credit_note_detail.html"
    page_code = "rental.credit_note"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        zone = zone_for(getattr(user, "company", None))
        note = _credit_note_for(user, self.kwargs["pk"])
        order, invoice = note.order, note.invoice

        def local(moment):
            return moment.astimezone(zone) if moment else None

        context.update({
            "note": note,
            "requested_at": local(note.requested_at), "decided_at": local(note.decided_at),
            "created_on": local(note.created_on),
            "requested_by": note.requested_by.display_name if note.requested_by_id else "",
            "tablet": note.device.device_registration_id if note.device_id else "",
            "decided_by": note.decided_by.display_name if note.decided_by_id else "",
            "invoice": invoice, "invoice_issued_at": local(invoice.issued_at), "order": order,
            "paid_amount": order.paid_amount,
            "invoice_url": reverse("rental-invoice-detail", args=[invoice.pk]),
            "order_url": reverse("rental-order-detail", args=[order.pk]),
            "list_url": reverse("rental-credit-note-list"),
            "approve_url": reverse("rental-credit-note-approve", args=[note.pk]),
            "reject_url": reverse("rental-credit-note-reject", args=[note.pk]),
            "receipt_url": reverse("rental-credit-note-receipt", args=[note.pk]),
            "max_amount": order.net_amount,
        })
        return context


class CreditNoteReceiptView(PagePermissionMixin, View):
    """The printed credit note alone -- an HTML fragment for the print preview."""

    page_code = "rental.credit_note"
    required_action = "print"

    def get(self, request, pk):
        note = _credit_note_for(request.user, pk)
        if note.status != CreditNoteStatus.APPROVED:
            raise Http404("Only an issued credit note prints.")
        zone = zone_for(getattr(request.user, "company", None))
        return render(request, "rental/partials/credit_note_receipt.html", _credit_note_print(note, zone))


# Web printouts only (owner, 4 Dec 2026): BYKY's legal name, hardcoded for now.
# Keyed by company short code -- 0213 on live, 0598 on the older dev/qa copies.
# Screens, reports, stored invoices and tablet prints keep the stored name.
BYKY_PRINT_NAME = "BYKY SPORTS LEISURE EQUIP.RENTAL L.L.C - S.P"
PRINT_LEGAL_NAME = {"0213": BYKY_PRINT_NAME, "0598": BYKY_PRINT_NAME}


def print_company_name(company, stored_name):
    """The company name a web invoice / credit-note printout shows."""
    return PRINT_LEGAL_NAME.get(getattr(company, "short_code", None), stored_name)


def _credit_note_print(note, zone):
    invoice = note.invoice
    return {
        "note": note, "invoice": invoice, "date": note.decided_at.astimezone(zone).strftime("%d-%m-%Y"),
        "invoice_date": invoice.issued_at.astimezone(zone).strftime("%d-%m-%Y"),
        "emirate": invoice.branch.location.state.name,
        "company": print_company_name(invoice.company, invoice.company_name),
        "head": letterhead(invoice.branch, invoice.company, print_company_name(invoice.company, invoice.company_name)),
        "issued_by": note.decided_by.display_name
        if note.decided_by_id else "—",
    }


class CreditNotePrintView(PagePermissionMixin, View):
    """The credit note as an A4 page (client, 22 Nov 2026) -- same rules as
    its receipt: print right, approved notes only."""

    page_code = "rental.credit_note"
    required_action = "print"

    def get(self, request, pk):
        note = _credit_note_for(request.user, pk)
        if note.status != CreditNoteStatus.APPROVED:
            raise Http404("Only an issued credit note prints.")
        zone = zone_for(getattr(request.user, "company", None))
        context = _credit_note_print(note, zone)
        context["autoprint"] = request.GET.get("print") != "0"
        return render(request, "rental/print/credit_note_a4.html", context)



# -- Requests (operator asks on a tablet, a manager decides; apps/rental/requests.py) --

REQUESTS_PER_PAGE = 50
# One tab per state; Closed holds both endings that were nobody's decision --
# withdrawn by the tablet and closed by the settle.
REQUEST_TABS = [
    ("pending", "Pending", (OrderRequestStatus.PENDING,)),
    # A reprint once printed stays with the approvals.
    ("approved", "Approved", (OrderRequestStatus.APPROVED, OrderRequestStatus.USED)),
    ("rejected", "Rejected", (OrderRequestStatus.REJECTED,)),
    ("revoked", "Revoked", (OrderRequestStatus.REVOKED,)),
    ("closed", "Closed", (OrderRequestStatus.WITHDRAWN, OrderRequestStatus.CLOSED)),
]


def rule_label(req):
    """What the request is for, in a phrase: an approved discount ("10.00%",
    "AED 15.000"), "Whole bill" for a complimentary, "One print" for a
    reprint; blank for a discount not approved yet."""
    if req.kind == OrderRequestKind.COMPLIMENTARY:
        return "Whole bill"
    if req.kind == OrderRequestKind.REPRINT:
        return "Invoice"
    if req.kind == OrderRequestKind.ORDER_REPRINT:
        return "Order receipt"
    if req.kind == OrderRequestKind.CANCEL:
        return "Whole order"
    if req.discount_value is None:
        return ""
    if req.discount_type == "percent":
        return f"{req.discount_value.quantize(Decimal('0.01'))}%"
    # In the company's decimals (CR1), not the column's three: "AED 20.00".
    return f"AED {money.fmt(req.discount_value)}"


# Card-discount requests (apps/discount) are listed here too, like the other
# kinds (owner, 3 Nov 2026). UI only: their detail page and their approve /
# reject / revoke stay the card-discount ones, under the Card Discount Approval
# permission -- each row follows its own kind's permission.
CARD_KIND, CARD_KIND_LABEL = "card_discount", "Card discount"
CARD_TABS = {
    "pending": (ClaimStatus.PENDING,),
    "approved": (ClaimStatus.APPROVED, ClaimStatus.REDEEMED),      # used at settle: badge "Used"
    "rejected": (ClaimStatus.REJECTED,),
    "revoked": (ClaimStatus.REVOKED,),
    "closed": (ClaimStatus.CANCELLED,),                             # cancelled by the settle: "Closed"
}
CARD_BADGE = {ClaimStatus.REDEEMED: "used", ClaimStatus.CANCELLED: "closed"}


def may_see_requests(user):
    return has_permission(user, "rental.request", "read")


def may_see_card_requests(user):
    return has_permission(user, "discount.approval", "read")


def _card_requests(request, zone):
    """The card-discount requests the same filters match (only those needing a
    manager), or none when the user cannot see them or another kind is asked."""
    params, user = request.GET, request.user
    kind = params.get("kind")
    if not may_see_card_requests(user) or (kind and kind != CARD_KIND):
        return CardDiscountClaim.objects.none()
    rows = (card_scoping.claims_for(user).filter(requires_approval=True)
            .select_related("order", "branch", "requested_by", "card_grade"))
    text = params.get("q", "").strip()
    if text:
        rows = rows.filter(Q(order__order_no__icontains=text) | Q(customer_name__icontains=text)
                           | Q(mobile_full__icontains=text))
    if params.get("branch", "").isdigit():
        rows = rows.filter(branch_id=int(params["branch"]))
    start, end = _date_param(params.get("from")), _date_param(params.get("to"))
    if start:
        rows = rows.filter(requested_at__gte=_day_bounds(start, zone)[0])
    if end:
        rows = rows.filter(requested_at__lt=_day_bounds(end, zone)[1])
    return rows


def _card_row(claim, zone):
    return {
        # The card's grade in the grid (client, 24 Nov 2026); the kind filter
        # still offers "Card discount".
        "requested_at": claim.requested_at.astimezone(zone), "kind": claim.card_grade.name,
        "order_no": claim.order.order_no, "order_url": reverse("rental-order-detail", args=[claim.order_id]),
        "customer": claim.customer_name, "mobile": claim.mobile_full,
        "station": claim.branch.name if claim.branch_id else "",
        "requested_by": claim.requested_by.display_name if claim.requested_by_id else "",
        "reason": claim.request_remarks, "rule": f"{claim.discount_percent.quantize(Decimal('0.01'))}%",
        "applied_amount": claim.discount_amount if claim.status == ClaimStatus.REDEEMED else None,
        "status": CARD_BADGE.get(claim.status, claim.status),
        "detail_url": reverse("discount-approval-detail", args=[claim.pk]),
    }


def _requests(request, zone):
    """The requests the list's filters match, every state -- the tab picks the
    state, so its counts come from the same filters."""
    params = request.GET
    if not may_see_requests(request.user) or params.get("kind") == CARD_KIND:
        return scoping.requests_for(request.user).none()
    rows = scoping.requests_for(request.user).select_related("order", "branch", "requested_by")
    text = params.get("q", "").strip()
    if text:
        rows = rows.filter(Q(order__order_no__icontains=text) | Q(order__customer_name__icontains=text)
                           | Q(order__customer_mobile__icontains=text))
    if params.get("branch", "").isdigit():
        rows = rows.filter(branch_id=int(params["branch"]))
    if params.get("kind") in OrderRequestKind.values:
        rows = rows.filter(kind=params["kind"])
    start, end = _date_param(params.get("from")), _date_param(params.get("to"))
    if start:
        rows = rows.filter(requested_at__gte=_day_bounds(start, zone)[0])
    if end:
        rows = rows.filter(requested_at__lt=_day_bounds(end, zone)[1])
    return rows


class RequestListView(RentalScreenView):
    """Operator requests and card-discount requests in one list. Opens for
    either permission; each kind's rows only for its own."""

    template_name = "rental/request_list.html"
    page_code = "rental.request"

    def dispatch(self, request, *args, **kwargs):
        user = getattr(request, "user", None)
        if user and not may_see_requests(user):
            if not may_see_card_requests(user):
                raise PermissionDenied("You do not have permission for this screen.")
            self.page_code = "discount.approval"        # a card-only approver
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user, params = self.request.user, self.request.GET
        zone = zone_for(getattr(user, "company", None))
        tabs = {value: (label, states) for value, label, states in REQUEST_TABS}
        tab = params.get("tab", "pending")
        if tab not in tabs:
            tab = "pending"
        rows = _requests(self.request, zone)
        cards = _card_requests(self.request, zone)
        by_status = dict(rows.order_by().values_list("status").annotate(n=Count("pk")))
        card_status = dict(cards.order_by().values_list("status").annotate(n=Count("pk")))
        # One list across both kinds, newest first -- or, on Pending, oldest
        # first: the longest wait is answered first. Paged as one UNION of
        # (id, time, kind), then each page's rows are loaded from their table.
        tagged = (rows.filter(status__in=tabs[tab][1]).order_by()
                  .values_list("pk", "requested_at", Value("request", output_field=CharField()))
                  .union(cards.filter(status__in=CARD_TABS[tab]).order_by()
                         .values_list("pk", "requested_at", Value("card", output_field=CharField())), all=True))
        tagged = tagged.order_by("requested_at" if tab == "pending" else "-requested_at")
        page = Paginator(tagged, REQUESTS_PER_PAGE).get_page(params.get("page"))
        wanted = list(page.object_list)
        loaded = {pk: req for pk, req in rows.in_bulk([pk for pk, _, src in wanted if src == "request"]).items()}
        loaded.update(cards.in_bulk([pk for pk, _, src in wanted if src == "card"]))
        request_rows = [_card_row(loaded[pk], zone) if src == "card" else _request_row(loaded[pk], zone)
                        for pk, _, src in wanted if pk in loaded]
        for row in request_rows:
            row["detail_url"] = with_list(row["detail_url"], params, tab, page.number)
        filters = params.copy()
        for key in ("page", "tab"):
            filters.pop(key, None)
        query = filters.copy()
        query["tab"] = tab
        context.update({
            "tab": tab, "tab_label": tabs[tab][0],
            "tabs": [{"value": value, "label": label,
                      "count": sum(by_status.get(s, 0) for s in states)
                      + sum(card_status.get(s, 0) for s in CARD_TABS[value])}
                     for value, label, states in REQUEST_TABS],
            "filter_query": filters.urlencode(),
            "rows": request_rows,
            "page": page, "query": query.urlencode(), "params": params,
            "filtered": any(params.get(k) for k in ("q", "kind", "branch", "from", "to")),
            "branches": list(branches_for(user).filter(is_active=True).order_by("name").values("id", "name")),
            "kinds": ((list(OrderRequestKind.choices) if may_see_requests(user) else [])
                      + ([(CARD_KIND, CARD_KIND_LABEL)] if may_see_card_requests(user) else [])),
        })
        return context


def _request_row(req, zone):
    return {
        "requested_at": req.requested_at.astimezone(zone), "kind": req.get_kind_display(),
        "order_no": req.order.order_no, "order_url": reverse("rental-order-detail", args=[req.order_id]),
        "customer": req.order.customer_name, "mobile": req.order.customer_mobile,
        "station": req.branch.name,
        "requested_by": req.requested_by.display_name if req.requested_by_id else "",
        "reason": req.reason, "rule": rule_label(req), "applied_amount": req.applied_amount,
        "status": req.status,
        "detail_url": reverse("rental-request-detail", args=[req.pk]),
    }


class RequestDetailView(RentalScreenView):
    template_name = "rental/request_detail.html"
    page_code = "rental.request"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        zone = zone_for(getattr(user, "company", None))
        req = (scoping.requests_for(user)
               .select_related("order", "branch", "device", "requested_by", "decided_by", "revoked_by")
               .filter(pk=self.kwargs["pk"]).first())
        if req is None:
            raise Http404("No such request.")
        order = req.order

        def local(moment):
            return moment.astimezone(zone) if moment else None

        now = timezone.now()
        lines = []
        for item in order.items.select_related("vehicle__vehicle_type").order_by("start_time", "created_on"):
            if item.status not in (OrderItemStatus.ACTIVE, OrderItemStatus.RETURNED):
                continue
            end = item.end_time or now
            lines.append({
                "vehicle": item.vehicle.vehicle_name, "identifier": item.vehicle.identifier,
                "vehicle_type": item.vehicle.vehicle_type.vehicle_type_name, "status": item.status,
                "status_label": item.get_status_display(), "start_time": local(item.start_time),
                "end_time": local(item.end_time),
                "minutes": max(int((end - item.start_time).total_seconds() // 60), 0),
            })
        context.update({
            "req": req, "order": order, "lines": lines, "rule": rule_label(req),
            "order_display": _status(order_status.display_status(order)),
            "order_running": order.status == OrderStatus.ACTIVE,
            # A discount, complimentary or cancel while the order runs; an invoice
            # reprint once it is settled; an order receipt reprint unless cancelled.
            "decidable": (order.status == OrderStatus.COMPLETED if req.kind == OrderRequestKind.REPRINT
                          else order.status != OrderStatus.CANCELLED
                          if req.kind == OrderRequestKind.ORDER_REPRINT
                          else order.status == OrderStatus.ACTIVE),
            "revocable": req.kind in (OrderRequestKind.DISCOUNT, OrderRequestKind.COMPLIMENTARY),
            "used_at": local(req.used_at),
            "requested_at": local(req.requested_at), "decided_at": local(req.decided_at),
            "revoked_at": local(req.revoked_at), "closed_at": local(req.closed_at),
            "applied_at": local(req.applied_at), "booked_at": local(order.booked_at),
            "requested_by": req.requested_by.display_name if req.requested_by_id else "",
            "decided_by": req.decided_by.display_name if req.decided_by_id else "",
            "revoked_by": req.revoked_by.display_name if req.revoked_by_id else "",
            "tablet": req.device.device_registration_id if req.device_id else "",
            "order_url": reverse("rental-order-detail", args=[order.pk]),
            "list_url": back_to_list(
                self.request.GET, next(value for value, _, states in REQUEST_TABS if req.status in states)),
            "approve_url": reverse("rental-request-approve", args=[req.pk]),
            "reject_url": reverse("rental-request-reject", args=[req.pk]),
            "revoke_url": reverse("rental-request-revoke", args=[req.pk]),
        })
        return context


# -- Live Monitoring (apps/rental/live.py) ------------------------------------------------

LIVE_PAGE = "rental.live"


def _live_day(request):
    """The day on screen (?day=), and whether it is today -- only today is
    live; another day is a static look back."""
    company = getattr(request.user, "company", None)
    zone, today = zone_for(company), business_date_for(company)
    day = _date_param(request.GET.get("day", "")) or today
    return day, zone, day == today


def _live_payload(request, ids=None):
    user, params = request.user, request.GET
    day, zone, is_today = _live_day(request)
    orders = live.orders_for_day(user, params, day, zone, today=is_today)
    if ids is not None:
        orders = orders.filter(pk__in=ids)
    rows = [live.row(order, zone) for order in live.with_rows(orders)]
    return {
        "rows": rows,
        "kpis": live.kpis(user, params, day, zone),
        "counts": live.counts(user, params, day, zone, today=is_today),
        "live": is_today,
    }


def _uuids(value):
    found = []
    for part in (value or "").split(","):
        try:
            found.append(uuid.UUID(part.strip()))
        except ValueError:
            continue
    return found


class LiveMonitorView(RentalScreenView):
    """The screen: filters, KPIs and the day's orders, kept current by the
    websocket (static/js/byky-live.js)."""

    template_name = "rental/live_monitor.html"
    page_code = LIVE_PAGE

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        day, _, is_today = _live_day(self.request)
        branches = branches_for(user).filter(is_active=True)
        context.update({
            "initial": _live_payload(self.request),
            "day": day, "is_today": is_today,
            "branches": list(branches.order_by("name").values("id", "name", "location__state_id")),
            "states": list(State.objects.filter(locations__branches__in=branches).distinct()
                           .order_by("name").values("id", "name")),
            # Category / vehicle type filters (client, 24 Nov 2026), as the reports offer them.
            "categories": list(fleet_scoping.categories_for(user).filter(is_active=True)
                               .order_by("category_name").values("id", "category_name")),
            "vehicle_types": list(fleet_scoping.vehicle_types_for(user).filter(is_active=True)
                                  .order_by("vehicle_type_name").values("id", "vehicle_type_name", "category_id")),
            "rows_url": reverse("rental-live-rows"),
            "ws_url": settings.REALTIME_WS_URL,
        })
        return context


class _LiveJson(View):
    """JSON for the Live Monitoring page: 401 once signed out (the page then
    says so instead of following a redirect), 403 without the permission."""

    def dispatch(self, request, *args, **kwargs):
        if not getattr(request, "user", None):
            return JsonResponse({"detail": "Signed out."}, status=401)
        if not has_permission(request.user, LIVE_PAGE, "read"):
            return JsonResponse({"detail": "Not allowed."}, status=403)
        return super().dispatch(request, *args, **kwargs)


class LiveRowsView(_LiveJson):
    """The whole list (on load, after a reconnect, on a filter change), or
    just `?ids=` -- the orders a push said changed. An id that no longer
    matches the filters is simply absent: the page drops it."""

    def get(self, request):
        ids = _uuids(request.GET.get("ids")) if "ids" in request.GET else None
        return JsonResponse(_live_payload(request, ids))


# -- Test rides (apps/rental/test_rides.py) ---------------------------------------------

TEST_RIDES_PER_PAGE = 50


class TestRideListView(RentalScreenView):
    """Every test ride, newest first -- read only (owner, 28 Oct 2026). Replaces
    legacy Live Monitoring's Test Vehicle Details tab
    (Rms_Search_Test_Vehicle_Details): emirate, station, status, mode, dates,
    and a search on test no, customer, mobile, vehicle or staff. A ride still
    on test past its expected end shows as Overdue."""

    template_name = "rental/test_ride_list.html"
    page_code = "rental.test_ride"

    def get_context_data(self, **kwargs):
        from apps.rental import test_rides
        from apps.rental.models import TestRideMode, TestRideStatus

        context = super().get_context_data(**kwargs)
        user, params = self.request.user, self.request.GET
        zone = zone_for(getattr(user, "company", None))
        rides = scoping.test_rides_for(user)
        if params.get("state", "").isdigit():
            rides = rides.filter(branch__location__state_id=int(params["state"]))
        if params.get("branch", "").isdigit():
            rides = rides.filter(branch_id=int(params["branch"]))
        if params.get("status") == "overdue":
            rides = rides.filter(status=TestRideStatus.ON_TEST, expected_end_at__lt=timezone.now())
        elif params.get("status") in TestRideStatus.values:
            rides = rides.filter(status=params["status"])
        if params.get("mode") in TestRideMode.values:
            rides = rides.filter(mode=params["mode"])
        text = params.get("q", "").strip()
        if text:
            rides = rides.filter(Q(test_no__icontains=text) | Q(customer_name__icontains=text)
                                 | Q(customer_mobile__icontains=text) | Q(vehicle__vehicle_name__icontains=text)
                                 | Q(vehicle__vehicle_code__icontains=text)
                                 | Q(employee__employee_code__icontains=text)
                                 | Q(employee__first_name__icontains=text) | Q(employee__last_name__icontains=text)
                                 | Q(started_by__display_name__icontains=text))
        rides = test_rides.between(rides, zone, _date_param(params.get("from")), _date_param(params.get("to")))
        page = Paginator(test_rides.with_rows(rides).order_by("-started_at", "-pk"), TEST_RIDES_PER_PAGE).get_page(
            params.get("page"))
        query = params.copy()
        query.pop("page", None)
        now = timezone.now()
        branches = branches_for(user).filter(is_active=True)
        context.update({
            "rows": [{
                "test_no": r.test_no, "vehicle": r.vehicle.vehicle_name, "vehicle_code": r.vehicle.vehicle_code,
                "mode": r.get_mode_display(), "customer": r.customer_name, "mobile": r.customer_mobile,
                "employee": r.employee.full_name if r.employee_id else "",
                "employee_code": r.employee.employee_code if r.employee_id else "",
                "station": r.branch.name, "emirate": r.branch.location.state.name,
                "started_by": test_rides._name(r.started_by) or "", "started_at": r.started_at.astimezone(zone),
                "expected_end_at": r.expected_end_at.astimezone(zone), "minutes": r.allowed_minutes,
                "ended_at": r.ended_at.astimezone(zone) if r.ended_at else None,
                "status": "overdue" if test_rides.is_overdue(r, now) else r.status,
                "status_label": "Overdue" if test_rides.is_overdue(r, now) else r.get_status_display(),
                "order_no": r.order.order_no if r.order_id else "",
                "order_url": reverse("rental-order-detail", args=[r.order_id]) if r.order_id else "",
            } for r in page.object_list],
            "statuses": [*TestRideStatus.choices, ("overdue", "Overdue")],
            "modes": TestRideMode.choices,
            "states": list(State.objects.filter(locations__branches__in=branches).distinct().order_by("name")
                          .values("id", "name")),
            "branches": list(branches.order_by("name").values("id", "name")),
            "page": page, "query": query.urlencode(), "params": params,
            "filtered": any(params.get(k) for k in ("q", "state", "branch", "status", "mode", "from", "to")),
        })
        return context


# -- Suspense entries (owner, 26 Nov 2026; apps/rental/suspense.py) ----------------------

SUSPENSE_PER_PAGE = 30


def _user_name(user):
    return (user.display_name or user.username) if user is not None else ""


def _suspense_row(entry, zone):
    """One entry as the list row, the grid card and the edit drawer read it."""
    orders = list(entry.suspected_orders.all())
    return {
        "pk": str(entry.pk),
        "url": reverse("rental-suspense-detail", args=[entry.pk]),
        "branch": entry.branch.name,
        "date": entry.entry_date,
        "kind": entry.kind,
        "kind_label": entry.get_kind_display(),
        "amount": entry.amount,
        "orders": [{"no": o.order_no, "url": reverse("rental-order-detail", args=[o.pk])} for o in orders],
        "remarks": entry.remarks,
        "status": entry.status,
        "status_label": entry.get_status_display(),
        "created_by": _user_name(entry.created_by),
        "created_on": timezone.localtime(entry.created_on, zone),
        "json_id": f"scr-record-suspense-{entry.pk}",
        "fields_json": {
            "pk": str(entry.pk),
            "title": f"{entry.branch.name} · {entry.entry_date:%d %b %Y}",
            "branch": str(entry.branch_id),
            "entry_date": f"{entry.entry_date:%d %b %Y}",
            "kind": entry.kind,
            "amount": str(money.quantize(entry.amount, money.places_for(entry.company, entry.branch))),
            "suspected_orders": [str(o.pk) for o in orders],
            "remarks": entry.remarks,
        },
    }


def _suspense_drawer_lists(user):
    branches = branches_for(user).filter(is_active=True).order_by("name")
    return {
        "suspense_branches_list": list(branches.values("id", "name")),
        "suspense_kinds_list": [{"id": value, "name": label} for value, label in SuspenseKind.choices],
        "suspense_no_orders": [],
        "suspense_no_vehicles": [],
        "suspense_no_modes": [],
        "suspense_dial_codes": [{"id": c["dial_code"], "name": f"{c['flag']} +{c['dial_code']} {c['country']}"}
                                for c in dial_codes.picker_options(DialCode)],
        "save_url_suspense": reverse("rental-suspense-save"),
        "orders_url": reverse("rental-suspense-orders"),
        "bill_info_url": reverse("rental-suspense-bill-info"),
        "bill_preview_url": reverse("rental-suspense-bill-preview"),
        "customer_url": reverse("rental-suspense-customer"),
    }


class SuspenseListView(RentalScreenView):
    """Collection differences the field team could not put against an order,
    as a list. Status tabs (Open by default) and filters by date range, branch
    and type."""

    template_name = "rental/suspense_list.html"
    page_code = "rental.suspense"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        params = self.request.GET
        company = getattr(user, "company", None)
        zone = zone_for(company)
        entries = (scoping.suspense_for(user)
                   .select_related("branch", "company", "created_by").prefetch_related("suspected_orders"))
        status = params.get("status", SuspenseStatus.OPEN)
        if status not in SuspenseStatus.values:
            status = "all"
        if params.get("kind") in SuspenseKind.values:
            entries = entries.filter(kind=params["kind"])
        if (params.get("branch") or "").isdigit():
            entries = entries.filter(branch_id=int(params["branch"]))
        start, end = _date_param(params.get("from")), _date_param(params.get("to"))
        if start:
            entries = entries.filter(entry_date__gte=start)
        if end:
            entries = entries.filter(entry_date__lte=end)
        text = params.get("q", "").strip()
        if text:
            entries = entries.filter(Q(remarks__icontains=text)
                                     | Q(suspected_orders__order_no__icontains=text)).distinct()
        # Status tabs, like the Requests page (user, 18 Dec 2026): each counts
        # what the other filters leave.
        by_status = dict(entries.order_by().values_list("status").annotate(n=Count("pk", distinct=True)))
        tabs = [{"value": value, "label": label, "count": by_status.get(value, 0)}
                for value, label in SuspenseStatus.choices]
        tabs.append({"value": "all", "label": "All", "count": sum(by_status.values())})
        if status != "all":
            entries = entries.filter(status=status)
        page = Paginator(entries.order_by("-entry_date", "-created_on"), SUSPENSE_PER_PAGE).get_page(
            params.get("page"))
        query = params.copy()
        query.pop("page", None)
        query["status"] = status
        filters = params.copy()
        for key in ("page", "status"):
            filters.pop(key, None)
        context.update(_suspense_drawer_lists(user))
        context.update({
            "rows": [_suspense_row(entry, zone) for entry in page.object_list],
            "page": page, "query": query.urlencode(), "params": params, "status": status,
            "status_label": "" if status == "all" else dict(SuspenseStatus.choices)[status],
            "tabs": tabs, "filter_query": filters.urlencode(), "kinds": SuspenseKind.choices,
            "branches": context["suspense_branches_list"],
            "filtered": any(params.get(k) for k in ("q", "branch", "kind", "from", "to")),
            "today": suspense.today_for(company) if company else timezone.localdate(),
        })
        return context


def _suspense_bill(entry, zone):
    """The bill made from the entry ("Add as a bill"), for its detail page."""
    order = entry.bill
    if order is None:
        return None
    item = order.items.select_related("vehicle").first()
    payment = order.payments.select_related("mode").first()
    invoice = getattr(order, "invoice", None)
    void = invoice is not None and invoice.is_void
    return {
        "no": order.order_no, "url": reverse("rental-order-detail", args=[order.pk]),
        "vehicle": f"{item.vehicle.identifier} · {item.vehicle.vehicle_name}" if item else "",
        "customer": order.customer_name, "mobile": order.customer_mobile, "registered": order.customer_id is not None,
        "start": timezone.localtime(order.start_time, zone),
        "end": timezone.localtime(order.completed_at, zone) if order.completed_at else None,
        "payment_mode": payment.mode.name if payment else "", "net": order.net_amount, "tax": order.tax_amount,
        "void": void, "status_label": "Cancelled" if void else "Settled",
    }


class SuspenseDetailView(RentalScreenView):
    template_name = "rental/suspense_detail.html"
    page_code = "rental.suspense"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        entry = (scoping.suspense_for(self.request.user)
                 .select_related("branch", "company", "created_by", "resolved_by", "cancelled_by", "bill")
                 .prefetch_related("suspected_orders").filter(pk=kwargs["pk"]).first())
        if entry is None:
            raise Http404
        zone = zone_for(entry.company)
        orders = order_status.with_display_status(entry.suspected_orders.all().order_by("booked_at"))
        context.update(_suspense_drawer_lists(self.request.user))
        context.update({
            "bill": _suspense_bill(entry, zone),
            "entry": entry,
            "row": _suspense_row(entry, zone),
            "orders": [{
                "no": o.order_no, "url": reverse("rental-order-detail", args=[o.pk]),
                "booked_at": timezone.localtime(o.booked_at, zone), "net_amount": o.net_amount,
                "customer": o.customer_name, "status_label": order_status.label(o.display_status),
            } for o in orders],
            "resolved_by": _user_name(entry.resolved_by),
            "cancelled_by": _user_name(entry.cancelled_by),
            "resolved_at": timezone.localtime(entry.resolved_at, zone) if entry.resolved_at else None,
            "cancelled_at": timezone.localtime(entry.cancelled_at, zone) if entry.cancelled_at else None,
            "list_url": reverse("rental-suspense-list"),
            "resolve_url": reverse("rental-suspense-resolve", args=[entry.pk]),
            "cancel_url": reverse("rental-suspense-cancel", args=[entry.pk]),
        })
        return context


def _suspense_branch(request):
    branch_id = request.GET.get("branch", "")
    return (branches_for(request.user).filter(pk=int(branch_id), is_active=True).select_related("company").first()
            if branch_id.isdigit() else None)


class SuspenseBillInfo(PagePermissionMixin, View):
    """GET ?branch= -> the drawer's Bill section for that branch: the next
    suspense bill number, its vehicles, payment modes and VAT (owner, 18 Dec 2026)."""

    page_code = "rental.suspense"

    def get(self, request, *args, **kwargs):
        branch = _suspense_branch(request)
        if branch is None:
            return JsonResponse({"ok": False})
        return JsonResponse({"ok": True, **suspense.bill_info(branch)})


class SuspenseCustomer(PagePermissionMixin, View):
    """GET ?branch=&dial=&phone= -> this company's customer with that number,
    if any: the bill then uses them (owner, 18 Dec 2026). Another company's
    customer is never reported."""

    page_code = "rental.suspense"

    def get(self, request, *args, **kwargs):
        branch = _suspense_branch(request)
        number = full_number(request.GET.get("dial"), request.GET.get("phone"))
        customer = suspense.customer_for_phone(branch.company, number) if branch is not None else None
        if customer is None:
            return JsonResponse({"ok": True, "customer": None})
        return JsonResponse({"ok": True, "customer": {
            "name": customer.full_name, "code": customer.customer_code, "is_blocked": customer.is_blocked}})


class SuspenseOrders(PagePermissionMixin, View):
    """GET ?branch=&date= -> that branch's orders on that business day, for the
    drawer's Suspected orders picker."""

    page_code = "rental.suspense"

    def get(self, request, *args, **kwargs):
        branch_id = request.GET.get("branch", "")
        branch = (branches_for(request.user).filter(pk=int(branch_id)).select_related("company").first()
                  if branch_id.isdigit() else None)
        day = suspense._parse_date(request.GET.get("date"))
        if branch is None or day is None:
            return JsonResponse({"ok": True, "orders": []})
        zone, places = suspense.zone_and_places(branch.company, branch)
        orders = [suspense.order_option(o, zone, places) for o in suspense.orders_for_day(request.user, branch, day)]
        return JsonResponse({"ok": True, "orders": orders})
