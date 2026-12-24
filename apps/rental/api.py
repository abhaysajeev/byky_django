"""The operator app's customer and order APIs -- views only translate HTTP;
the rules are in apps/rental/services.py (customer_by_phone, create_customer,
create_rental_order).

POST /api/v1/{app}/customers/lookup: given a phone, the matching customer's
data -- so the operator app can prefill a rental for a returning customer
instead of retyping their details.

POST /api/v1/{app}/customers/create: register a new customer from the till,
online or from an offline queue.

POST /api/v1/{app}/orders: book one rental -- the order, its vehicle lines
and any advance payments, in one call.

POST /api/v1/{app}/orders/detail: one order, by sync_id or order number.
"""

from django.core.paginator import Paginator
from django.utils import timezone
from drf_spectacular.utils import OpenApiExample, extend_schema
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView

from apps.company.scoping import companies_for
from apps.devices import services as devices_services
from apps.devices.models import BillKind
from apps.portal.authentication import AppJWTAuthentication
from apps.rental import credit_notes, order_status, services
from apps.rental import requests as order_requests
from apps.rental.models import DecisionChannel, Invoice, OrderStatus
from apps.rental.serializers import (
    CreditNoteCancelRequest,
    CreditNoteRequest,
    CreditNoteStatusRequest,
    CustomerBlockedRequest,
    CustomerCreateRequest,
    CustomerLookupRequest,
    CustomerUpdateRequest,
    InvoiceDetailRequest,
    InvoiceRecentRequest,
    ManagerRequestApproveRequest,
    ManagerRequestDecisionRequest,
    ManagerRequestListRequest,
    OperatorRequestListRequest,
    OrderAddRequest,
    OrderChangesRequest,
    OrderCreateRequest,
    OrderDetailRequest,
    OrderPaymentsRequest,
    OrderRemoveRequest,
    OrderReplaceRequest,
    OrderRequestCreateRequest,
    OrderRequestStatusRequest,
    OrderRequestUsedRequest,
    OrderRequestWithdrawRequest,
    OrderReturnRequest,
    OrderSettleRequest,
)
from apps.sync import parking
from apps.sync.models import IssueKind
from core import money
from core.api import envelope, manager_only, request_parts, session_station, station_of
from core.enums import Channel
from core.schema import SERVER_ERROR, envelope_request, envelope_responses
from core.timezones import zone_for

_CUSTOMER_SAMPLE = {
    "customer_id": 4021, "customer_code": "CU014", "sync_id": None,
    "first_name": "Ahmed", "last_name": "Al Mansoori",
    "gender": "male", "date_of_birth": "1990-05-14", "nationality": "United Arab Emirates",
    "id_type": "emirates_id", "id_no": "784-1990-1234567-1",
    "mobile_country_code": "+971", "mobile_no": "501234567", "mobile_full": "971501234567",
    "email": "ahmed.almansoori@example.com",
    "address": "Dubai, UAE", "is_blocked": False, "block_reason": "", "blocked_at": None, "blocked_by": None,
    "star_rating": None,
}

_CUSTOMER_BLOCKED_SAMPLE = {
    **_CUSTOMER_SAMPLE, "customer_id": 4022, "customer_code": "CU015", "first_name": "Fatima",
    "last_name": "Hassan", "mobile_no": "501234568", "mobile_full": "971501234568", "is_blocked": True,
    "block_reason": "Repeated late returns", "blocked_at": "2026-10-10 11:20:00", "blocked_by": "Sara K", "star_rating": "2.5",
}

_CREATED_SAMPLE = {
    **_CUSTOMER_SAMPLE, "customer_id": 4023, "customer_code": "CU016",
    "sync_id": "01923f8e-5b2a-7c3d-9e4f-a1b2c3d4e5f6",
}

_INVOICE_SAMPLE = {
    "invoice_no": "DUBPP60182000231", "issued_at": "2026-10-02 17:13:30",
    "order_id": "01923e1c-0a11-7b22-8c33-d4e5f6a7b8c9", "order_no": "DUBPP60182000231",
    "station": "Abu Dhabi Corniche 1", "customer_name": "Ahmed Al Mansoori", "customer_mobile": "971501234567",
    "issued_by": "Rashed",
    "items": [
        {"vehicle": "MO 41", "identifier": "VB1241", "vehicle_type": "Monaco", "package_minutes": 60,
         "run_minutes": 72, "start_time": "2026-10-02 16:00:00", "end_time": "2026-10-02 17:12:00",
         "base_fare": "50.000", "overtime_amount": "10.000", "total_amount": "60.000",
         "package_details": None},
        {"vehicle": "DC 02", "identifier": "VB0202", "vehicle_type": "Monaco", "package_minutes": 60,
         "run_minutes": 60, "start_time": "2026-10-02 16:00:00", "end_time": "2026-10-02 17:00:00",
         "base_fare": "50.000", "overtime_amount": "0.000", "total_amount": "50.000",
         "package_details": None},
    ],
    "subtotal": "110.000", "discount_percentage": None, "discount_amount": "0.000", "discount_source": None,
    "card_discount_percentage": None, "card_discount_amount": None,
    "manager_discount_percentage": None, "manager_discount_amount": None,
    "tax_percentage": "5.00", "tax_amount": "5.238", "rounding_adjustment": "0.000", "net_amount": "110.000",
    "payments": [{"mode": "Cash", "kind": "advance", "amount": "60.000", "reference_no": ""},
                 {"mode": "Card", "kind": "settlement", "amount": "50.000", "reference_no": "448812"}],
    "star_rating": "4.5", "rating_remarks": "Bikes were clean, quick service",
    "status": "issued", "cancelled_at": None, "cancel_reason": None,
}


_PHONE_RULE = """
**Phone** -- all three required: `mobile_country_code` (`+971`), `mobile_no`
(`501234567`) and `full_number` -- the country code's digits then the number's,
digits only (`971501234567`). The three must agree; the match is on
`full_number`.
"""

_LOOKUP_DESCRIPTION = """
The customer matching a phone -- so the operator app can prefill a rental for a
returning customer instead of retyping their details.
""" + _PHONE_RULE + """
**Sent:** the customer's full record, **including a blocked one** -- `is_blocked`
and `block_reason` tell the app the state, but the lookup itself is never
refused for a blocked customer. It is scoped to this device's own company even
though a phone is globally unique, so one company's device can never reach
another company's customer by guessing a phone number.

**Invoices:** `invoice_count` is how many invoices the customer has, at every
station of your company; `invoices` are the newest 5, newest first, each whole
as `invoices/recent` sends it -- every vehicle line and the amounts.

**Blocked:** `blocked_at` (company time) and `blocked_by` say when and by whom
the block was set; empty for a customer blocked before 13 Oct 2026.

An unknown phone is `unknown_customer`.
"""

_CREATE_DESCRIPTION = """
Register a new customer from the till. The company is this device's own; the
customer code (`CU…`) is made by the server.

**sync_id** -- a **UUIDv7** made on the device for this customer and resent
**unchanged** on every retry. A second call with the same sync_id is answered
`duplicate` with the stored customer and writes nothing, so an offline queue
can resend safely.

**Required:** `sync_id`, `first_name`, and the phone. Everything else is
optional: `last_name`, `gender` (male, female, others), `date_of_birth`
(`YYYY-MM-DD`), `nationality`, `id_type` (emirates_id, passport,
driving_license, others), `id_no`, `email`, `address`, `remarks`.
""" + _PHONE_RULE + """
**A phone already registered** is `customer_exists`: to this company, with
that customer (block state included) so the app can use them; to another
company, with no details.

**Parking** -- as every recording call: with `credentials.park: true` a
refusal (or a crash) is kept for the office and answered `parked`; a resend
while it is open is answered `parked` again, and once the office replays it,
`duplicate` with the customer. **`customer_exists` is never parked** -- it is
answered as above, park or not. A booking for a parked customer names it by
`customer_sync_id` (see `/orders`).
"""


def _rating(value):
    """A star rating as text with its one decimal ("4.5", "5.0"), or None."""
    return None if value is None else str(value)


def _person(user):
    """A user by name, as the screens show them."""
    return user.display_name or user.username


def _customer_json(customer, zone=None):
    zone = zone or zone_for(customer.company)
    return {
        "customer_id": customer.pk, "customer_code": customer.customer_code,
        "sync_id": str(customer.sync_id) if customer.sync_id else None,
        "first_name": customer.first_name, "last_name": customer.last_name,
        "gender": customer.gender, "date_of_birth": customer.date_of_birth.isoformat()
        if customer.date_of_birth else None,
        "nationality": customer.nationality, "id_type": customer.id_type, "id_no": customer.id_no,
        "mobile_country_code": customer.mobile_country_code, "mobile_no": customer.mobile_no,
        "mobile_full": customer.mobile_full,
        "email": customer.email, "address": customer.address,
        "is_blocked": customer.is_blocked, "block_reason": customer.block_reason,
        "blocked_at": _local(customer.blocked_at, zone),
        "blocked_by": (customer.blocked_by.display_name or customer.blocked_by.username)
        if customer.blocked_by_id else None,
        # The latest rating from a settle, 1.0-5.0; null until rated.
        "star_rating": _rating(customer.star_rating),
    }


class _OperatorView(APIView):
    """Operator app only, signed in on a device mapped to an open station."""

    authentication_classes = [AppJWTAuthentication]
    permission_classes = [IsAuthenticated]

    def station(self, request, app):
        """(branch, None) or (None, the reply to send)."""
        if app != Channel.OPERATOR:
            return None, envelope("wrong_channel", "Not allowed on this app.", http_status=403)
        return session_station(request)

    # A recording call names its kind and keeps its rules in perform(session,
    # app, request_data, replay=...); post() hands it to parking, which may
    # park it (apps/sync/parking.py) and replays run it as the original session.
    park_kind = None

    # Refusal codes answered as they are even with park: true.
    never_park = ()

    def parked(self, request, app):
        if app != Channel.OPERATOR:
            return envelope("wrong_channel", "Not allowed on this app.", http_status=403)
        return parking.handle(request, app, self.park_kind, self.perform, never_park=self.never_park)


_COMMON = (
    (401, "not_authenticated", "Sign in first.", {}),
    (403, "wrong_channel", "Not allowed on this app.", {}),
    (409, "device_not_mapped", "This device has no station.", {}),
    (409, "branch_inactive", "This station is closed.", {}),
    SERVER_ERROR,
)

_MISMATCH = (400, "invalid_request", "full_number does not match mobile_country_code and mobile_no.",
             {"errors": {"full_number": "does not match mobile_country_code and mobile_no"}}, "invalid_request (phone)")


class CustomerLookupView(_OperatorView):
    """POST /api/v1/{app}/customers/lookup -- operator app only."""

    @extend_schema(
        tags=["Operator Customers"],
        summary="The customer matching a phone",
        description=_LOOKUP_DESCRIPTION,
        request=envelope_request("CustomerLookupEnvelope", CustomerLookupRequest),
        responses=envelope_responses(
            (200, "ok", "Customer.", {**_CUSTOMER_SAMPLE, "invoice_count": 12, "invoices": [_INVOICE_SAMPLE]}),
            (200, "ok", "Customer.", {**_CUSTOMER_BLOCKED_SAMPLE, "invoice_count": 0, "invoices": []},
             "ok (blocked)"),
            (400, "invalid_request", "full_number is required.", {"errors": {"full_number": "is required"}}),
            _MISMATCH,
            (404, "unknown_customer", "No customer with that phone number.", {}),
            *_COMMON,
        ),
    )
    def post(self, request, app):
        branch, refused = self.station(request, app)
        if refused:
            return refused

        _, request_data = request_parts(request)
        form = CustomerLookupRequest(data=request_data)
        form.is_valid(raise_exception=True)

        try:
            customer = services.customer_by_phone(branch.company, form.validated_data["full_number"])
        except services.UnknownCustomer:
            return envelope("unknown_customer", "No customer with that phone number.", http_status=404)
        zone = zone_for(branch.company)
        count, invoices = services.customer_invoices(customer)
        return envelope("ok", "Customer.", {
            **_customer_json(customer, zone),
            "invoice_count": count, "invoices": [invoice_json(invoice, zone) for invoice in invoices],
        })


class CustomerCreateView(_OperatorView):
    """POST /api/v1/{app}/customers/create -- operator app only."""

    park_kind = IssueKind.CUSTOMER_CREATE
    # Owner, 7 Nov 2026: the phone is registered -- the reply already names
    # the customer (this company) and the tablet uses it; nothing to correct.
    never_park = ("customer_exists",)

    @extend_schema(
        tags=["Operator Customers"],
        summary="Register a new customer",
        description=_CREATE_DESCRIPTION,
        request=envelope_request("CustomerCreateEnvelope", CustomerCreateRequest),
        responses=envelope_responses(
            (200, "ok", "Customer created.", _CREATED_SAMPLE),
            (200, "duplicate", "Already created.", _CREATED_SAMPLE),
            (400, "invalid_request", "sync_id must be a UUIDv7.", {"errors": {"sync_id": "must be a UUIDv7"}}),
            _MISMATCH,
            (409, "customer_exists", "A customer with this phone number already exists.",
             _CUSTOMER_BLOCKED_SAMPLE, "customer_exists (this company)"),
            (409, "customer_exists", "A customer with this phone number already exists.", {},
             "customer_exists (another company)"),
            (409, "sync_id_conflict", "That sync_id is already used.", {}),
            *parking.SCHEMA_ROWS,
            *_COMMON,
        ),
    )
    def post(self, request, app):
        return self.parked(request, app)

    def perform(self, session, app, request_data, *, replay=False):
        branch, refused = station_of(session, replay=replay)
        if refused:
            return refused
        form = CustomerCreateRequest(data=request_data)
        form.is_valid(raise_exception=True)

        try:
            customer, created = services.create_customer(session.user, branch.company, form.validated_data)
        except services.CustomerExists as exists:
            data = _customer_json(exists.customer) if exists.customer else {}
            return envelope("customer_exists", "A customer with this phone number already exists.", data,
                            http_status=409)
        except services.SyncIdConflict:
            return envelope("sync_id_conflict", "That sync_id is already used.", http_status=409)

        if not created:
            return envelope("duplicate", "Already created.", _customer_json(customer))
        return envelope("ok", "Customer created.", _customer_json(customer))


class CustomerUpdateView(_OperatorView):
    """POST /api/v1/{app}/customers/update-name -- operator app only."""

    @extend_schema(
        tags=["Operator Customers"],
        summary="Change a customer's details",
        description="""
Changes an existing customer's details (owner, 10 Dec 2026 for the name, 15 Dec
2026 for every field). The path keeps its first name, `update-name`.
`customer_id` is the one `customers/lookup` returned. Any signed-in operator may
do it; the customer must belong to the station's company.

* **Send only what changes.** Any of `first_name`, `last_name`, `gender`,
  `date_of_birth`, `nationality`, `id_type`, `id_no`, `email`, `address`,
  `remarks` -- a field left out keeps its value; `""` clears it (`null` clears
  `date_of_birth`). `first_name`, when sent, may not be empty.
* Same rules as `customers/create` (lengths, `gender` / `id_type` choices,
  `date_of_birth` YYYY-MM-DD, a valid `email`). Spaces around are trimmed.
* **The phone cannot be changed** -- it is how a customer is found.
* **Only the customer record changes.** Orders and invoices already made keep
  the name they were saved with (on screens, printouts and reprints); new
  orders and invoices use the new details.
* Every real change is logged (who, when, the tablet, each field's old and new
  value). Sending the current values again is `ok` with `changed: false`.
* Online only -- not parked.

The reply is the customer, as `customers/lookup` returns it (without the
invoices), plus `changed` and `changed_fields` (the fields that changed, in the
order above).
""",
        request=envelope_request("CustomerUpdateEnvelope", CustomerUpdateRequest),
        responses=envelope_responses(
            (200, "ok", "Customer updated.",
             {**_CUSTOMER_SAMPLE, "changed": True, "changed_fields": ["first_name", "id_no"]}),
            (400, "invalid_request", "first_name is required.", {"errors": {"first_name": "is required"}}),
            (404, "unknown_customer", "No customer with that id.", {}),
            *_COMMON,
        ),
    )
    def post(self, request, app):
        branch, refused = self.station(request, app)
        if refused:
            return refused
        _, request_data = request_parts(request)
        form = CustomerUpdateRequest(data=request_data)
        form.is_valid(raise_exception=True)
        values = dict(form.validated_data)
        customer_id = values.pop("customer_id")
        session = request.auth
        try:
            customer, changed = services.update_customer(
                request.user, branch.company, customer_id, values,
                device=session.device if session.device_id else None, branch=branch)
        except services.UnknownCustomer:
            return envelope("unknown_customer", "No customer with that id.", http_status=404)
        return envelope("ok", "Customer updated." if changed else "Customer unchanged.",
                        {**_customer_json(customer), "changed": bool(changed), "changed_fields": changed})


TIME_FORMAT = "%Y-%m-%d %H:%M:%S"


def _local(moment, zone):
    return timezone.localtime(moment, zone).strftime(TIME_FORMAT) if moment else None


def _money(value):
    """Money as text with the company's decimals (core/money.py, CR1)."""
    return money.fmt(value)


def _percent(value):
    """A percentage as stored (2 decimals): not money, so not the company's decimals."""
    return str(value) if value is not None else None


BLOCKED_PAGE = 50


def invoice_json(invoice, zone):
    """One invoice, whole, as printed: the bill, every vehicle line, and the
    payments taken when it was issued."""
    return {
        "invoice_no": invoice.invoice_no, "issued_at": _local(invoice.issued_at, zone),
        "order_id": str(invoice.order_id), "order_no": invoice.order.order_no,
        "station": invoice.branch_name, "customer_name": invoice.customer_name,
        "customer_mobile": invoice.customer_mobile,
        "issued_by": (invoice.issued_by.display_name or invoice.issued_by.username),
        "items": [
            {"vehicle": item.vehicle_name, "identifier": item.vehicle_identifier,
             "vehicle_type": item.vehicle_type, "package_minutes": item.package_minutes,
             "run_minutes": item.run_minutes, "start_time": _local(item.start_time, zone),
             "end_time": _local(item.end_time, zone), "base_fare": _money(item.base_fare),
             "overtime_amount": _money(item.overtime_amount), "total_amount": _money(item.total_amount),
             # the package applied to this vehicle, as the tablet sent it at booking; null if none
             "package_details": item.order_item.package_details}
            for item in sorted(invoice.items.all(), key=lambda line: line.start_time)
        ],
        "subtotal": _money(invoice.subtotal),
        "discount_percentage": _percent(invoice.discount_percentage),
        "discount_amount": _money(invoice.discount_amount),
        "discount_source": invoice.discount_source or None,
        # Each discount as sent and approved (owner, 13 Nov 2026); discount_amount
        # is what the bill took off in all, never more than the subtotal.
        "card_discount_percentage": _percent(invoice.card_discount_percentage),
        "card_discount_amount": _money(invoice.card_discount_amount),
        "manager_discount_percentage": _percent(invoice.manager_discount_percentage),
        "manager_discount_amount": _money(invoice.manager_discount_amount),
        "tax_percentage": _percent(invoice.tax_percentage), "tax_amount": _money(invoice.tax_amount),
        "rounding_adjustment": _money(invoice.rounding_adjustment),
        "net_amount": _money(invoice.net_amount),
        "payments": invoice.payments,
        "star_rating": _rating(invoice.star_rating),
        "rating_remarks": invoice.rating_remarks or None,
        **_invoice_status(invoice, zone),
    }


def _invoice_status(invoice, zone):
    """`issued`, or `cancelled` once a system administrator cancelled it after
    settle (requests.cancel_settled) -- kept for the record, its money counted
    nowhere -- with when and why."""
    return {
        "status": "cancelled" if invoice.is_void else "issued",
        "cancelled_at": _local(invoice.voided_at, zone),
        "cancel_reason": invoice.void_reason or None,
    }


def _applied_request(order):
    """The approval the settle applied -- manager discount or complimentary --
    read from the loaded requests (a list page prefetches them)."""
    return next((r for r in order.requests.all() if r.applied_at is not None), None)


def _discount_json(order):
    """What the settle took off: a card discount (its approved request, or none
    for an automatic one), a manager's approved discount, both (`card_manager`,
    owner 13 Nov 2026: the two are in card_discount / manager_discount) or an
    approved complimentary ride -- null without one. The amount is the total
    taken off."""
    applied = _applied_request(order)
    manager = applied is not None and applied.kind == "discount"
    if order.discount_claim_id and manager:
        source, request_id = "card_manager", None
    elif order.discount_claim_id:
        claim = order.discount_claim
        source, request_id = "card", str(claim.pk) if claim.requires_approval else None
    elif applied is not None:
        source = "complimentary" if applied.kind == "complimentary" else "manager"
        request_id = str(applied.pk)
    else:
        return None
    return {
        "source": source, "request_sync_id": request_id,
        "discount_percentage": _percent(order.discount_percentage), "discount_amount": _money(order.discount_amount),
    }


def _card_discount_json(order):
    """The card discount on the bill, as sent (owner, 13 Nov 2026) -- null without one."""
    if not order.discount_claim_id:
        return None
    claim = order.discount_claim
    return {"request_sync_id": str(claim.pk) if claim.requires_approval else None,
            "discount_percentage": _percent(order.card_discount_percentage),
            "discount_amount": _money(order.card_discount_amount)}


def _manager_discount_json(order):
    """The manager's approved discount on the bill, as sent -- null without one."""
    applied = _applied_request(order)
    if applied is None or applied.kind != "discount":
        return None
    return {"request_sync_id": str(applied.pk),
            "discount_percentage": _percent(order.manager_discount_percentage),
            "discount_amount": _money(order.manager_discount_amount)}


def _test_ride_json(order):
    ride = next(iter(order.test_rides.all()), None)
    return None if ride is None else {"test_ride_id": str(ride.pk), "test_no": ride.test_no}


def _display(order, items=None):
    value = order_status.display_status(order, items)
    return {"order_status": value, "order_status_label": order_status.label(value)}


def order_json(order, *, zone, next_order_number):
    """The one shape every order call answers with (order_lifecycle_design.md
    3): the order, its customer, its totals, every item and every payment.
    Times are company time, `YYYY-MM-DD HH:MM:SS`, as the tablet sends them.
    `next_order_number` is the asking tablet's receipt counter after the call."""
    items = list(order.items.select_related("vehicle").order_by("start_time", "created_on"))
    payments = list(order.payments.select_related("mode").order_by("paid_at", "created_on"))
    invoice = Invoice.objects.select_related("issued_by").filter(order_id=order.pk).first()
    return {**_order_body(order, zone, items, payments, invoice), "next_order_number": next_order_number}


def order_details_for(order_ids, zone):
    """{order_id: the orders/detail body} for many orders at once -- the
    operator's request list (owner, 3 Nov 2026). One query for the orders and
    one per related table, however many orders: no next_order_number (that is
    the asking tablet's counter, not the order's)."""
    from django.db.models import Prefetch

    from apps.rental.models import Order, OrderItem, Payment

    orders = (
        Order.objects.filter(pk__in=set(order_ids), is_suspense_bill=False)   # web-only bills never reach a tablet
        .select_related("created_by", "discount_claim", "invoice__issued_by")
        .prefetch_related(
            Prefetch("items", queryset=OrderItem.objects.select_related("vehicle").order_by("start_time",
                                                                                              "created_on")),
            Prefetch("payments", queryset=Payment.objects.select_related("mode").order_by("paid_at", "created_on")),
            "requests", "test_rides",
        )
    )
    details = {}
    for order in orders:
        try:
            invoice = order.invoice
        except Invoice.DoesNotExist:
            invoice = None
        details[str(order.pk)] = _order_body(order, zone, list(order.items.all()), list(order.payments.all()),
                                             invoice)
    return details


def _order_body(order, zone, items, payments, invoice):
    """Everything order_json answers with but the tablet's receipt counter."""
    return {
        "sync_id": str(order.pk), "order_no": order.order_no, "transaction_no": order.transaction_no,
        "status": order.status, "payment_status": order.payment_status,
        # What to show (8 values, owner 3 Nov 2026); `status` still drives the flow.
        **_display(order, items),
        # Who booked it and who settled it (null until settled), by name -- as
        # Live Monitoring shows them (owner, 29 Oct 2026).
        "open_by": _person(order.created_by) if order.created_by_id else None,
        "close_by": _person(invoice.issued_by) if invoice else None,
        "booked_at": _local(order.booked_at, zone), "start_time": _local(order.start_time, zone),
        "completed_at": _local(order.completed_at, zone), "cancelled_at": _local(order.cancelled_at, zone),
        "is_direct_bill": order.is_direct_bill, "is_hotel_order": order.is_hotel_order,
        "hotel_commission": _money(order.hotel_commission),
        "customer": {"id": order.customer_id, "name": order.customer_name, "mobile": order.customer_mobile},
        # The test ride this rental came from, if the booking named one.
        "test_ride": _test_ride_json(order),
        # The bill: null until settle.
        "subtotal": _money(order.subtotal),
        "discount": _discount_json(order),
        # Each one on its own (both may apply, owner 13 Nov 2026); null when not on the bill.
        "card_discount": _card_discount_json(order), "manager_discount": _manager_discount_json(order),
        "tax_percentage": _percent(order.tax_percentage), "tax_amount": _money(order.tax_amount),
        "rounding_adjustment": _money(order.rounding_adjustment), "net_amount": _money(order.net_amount),
        # Money collected, from booking on; balance_due null until settle.
        "amount_received": _money(order.amount_received), "amount_refunded": _money(order.amount_refunded),
        "paid_amount": _money(order.paid_amount), "balance_due": _money(order.balance_due),
        "items_out": sum(1 for item in items if order_status.is_out(item)),   # a parked return is back
        "items": [
            {
                "sync_id": str(item.pk), "status": item.status,
                "vehicle": {"id": item.vehicle_id, "name": item.vehicle.vehicle_name,
                            "identifier": item.vehicle.identifier},
                "fare_id": item.fare_id, "offer_id": item.offer_id, "package_minutes": item.package_minutes,
                "run_minutes": item.run_minutes,                       # null until returned
                "start_time": _local(item.start_time, zone),
                "expected_end_time": _local(item.expected_end_time, zone),
                "end_time": _local(item.end_time, zone),
                "base_fare": _money(item.base_fare),
                "overtime_amount": _money(item.overtime_amount),       # null until returned
                "total_amount": _money(item.total_amount),             # null until returned
                "replaced_item_id": str(item.replaced_item_id) if item.replaced_item_id else None,
                "reason": item.reason,
                # The fare terms the line was priced on, as the tablet sent them; null if none were.
                "fare_details": item.fare_details,
                # The package applied to this vehicle, as sent; null if none.
                "package_details": item.package_details,
            }
            for item in items
        ],
        "payments": [
            {
                "sync_id": str(payment.pk), "kind": payment.kind,
                "payment_mode": {"id": payment.mode_id, "name": payment.mode.name},
                "amount": _money(payment.amount), "reference_no": payment.reference_no,
                "reference_date": payment.reference_date.isoformat() if payment.reference_date else None,
                "paid_at": _local(payment.paid_at, zone),
            }
            for payment in payments
        ],
        "invoice": {
            "invoice_no": invoice.invoice_no, "issued_at": _local(invoice.issued_at, zone),
            "net_amount": _money(invoice.net_amount), **_invoice_status(invoice, zone),
        } if invoice else None,
        # The customer's rating at settle and what they said; null while running.
        "star_rating": _rating(invoice.star_rating) if invoice else None,
        "rating_remarks": (invoice.rating_remarks or None) if invoice else None,
    }


def _refused(refusal):
    return envelope(refusal.code, refusal.message, {"retry": refusal.retry, **refusal.data},
                    http_status=refusal.status)


def _error_rows(*codes):
    """Swagger rows for these ORDER_ERRORS codes -- status, message and the
    retry flag exactly as sent."""
    return tuple(
        (status, code, message, {"retry": retry})
        for code in codes
        for status, message, retry in [services.ORDER_ERRORS[code]]
    )


def _error_table(*codes):
    rows = "\n".join(
        f"| `{code}` | {services.ORDER_ERRORS[code][0]} | "
        f"{'retry' if services.ORDER_ERRORS[code][2] else 'final'} | {services.ORDER_ERRORS[code][1]} |"
        for code in codes
    )
    return "| Code | HTTP | Retry or final | Meaning |\n|---|---|---|---|\n" + rows


def _counter_number(session):
    return devices_services.counter_for(session.device, session.branch, BillKind.ORDER).next_number


# The fare terms a line was priced on (owner, 29 Oct 2026): the tablet sends
# them with the line on book / add / replace, and every reply returns them.
# `applied` is base, season or special_price; special_price_id is the special
# price (time window) that set the price, season_id its season if any.
_FARE_DETAILS_SAMPLE = {
    "fare_id": 88, "applied": "special_price", "season_id": None, "special_price_id": 31,
    "package_minutes": 60, "base_fare": "50.00", "grace_minutes": 5,
    "concurrent_interval_minutes": 15, "concurrent_fare": "15.00", "concurrent_grace_minutes": 3,
}

_ORDER_SAMPLE = {
    "sync_id": "01923e1c-0a11-7b22-8c33-d4e5f6a7b8c9", "order_no": "DUBPP60182000231",
    "transaction_no": "DUBPP-A-12",
    "status": "active", "payment_status": "pending",
    "order_status": "running", "order_status_label": "Running",
    "open_by": "Rashed K", "close_by": None,
    "booked_at": "2026-10-02 16:00:05", "start_time": "2026-10-02 16:00:00",
    "completed_at": None, "cancelled_at": None,
    "is_direct_bill": False, "is_hotel_order": False, "hotel_commission": "0.00",
    "customer": {"id": 5512, "name": "Ahmed Al Mansoori", "mobile": "971501234567"},
    "test_ride": None,
    "subtotal": None, "discount": None, "card_discount": None, "manager_discount": None,
    "tax_percentage": None, "tax_amount": None,
    "rounding_adjustment": None, "net_amount": None,
    "amount_received": "100.00", "amount_refunded": "0.00", "paid_amount": "100.00", "balance_due": None,
    "items_out": 2,
    "items": [
        {"sync_id": "01923e1c-0a12-7b22-8c33-d4e5f6a7b8c9", "status": "active",
         "vehicle": {"id": 1041, "name": "MO 41", "identifier": "VB1241"},
         "fare_id": 88, "offer_id": None, "package_minutes": 60, "run_minutes": None,
         "start_time": "2026-10-02 16:00:00", "expected_end_time": "2026-10-02 17:00:00", "end_time": None,
         "base_fare": "50.00", "overtime_amount": None, "total_amount": None,
         "replaced_item_id": None, "reason": "", "fare_details": _FARE_DETAILS_SAMPLE,
         "package_details": None},
        {"sync_id": "01923e1c-0a13-7b22-8c33-d4e5f6a7b8c9", "status": "active",
         "vehicle": {"id": 3102, "name": "DC 02", "identifier": "VB0874"},
         "fare_id": 88, "offer_id": None, "package_minutes": 60, "run_minutes": None,
         "start_time": "2026-10-02 16:00:00", "expected_end_time": "2026-10-02 17:00:00", "end_time": None,
         "base_fare": "50.00", "overtime_amount": None, "total_amount": None,
         "replaced_item_id": None, "reason": "", "fare_details": _FARE_DETAILS_SAMPLE,
         "package_details": None},
    ],
    "payments": [
        {"sync_id": "01923e1c-0a14-7b22-8c33-d4e5f6a7b8c9", "kind": "advance",
         "payment_mode": {"id": 1, "name": "Cash"}, "amount": "60.00", "reference_no": "",
         "reference_date": None, "paid_at": "2026-10-02 16:00:05"},
        {"sync_id": "01923e1c-0a15-7b22-8c33-d4e5f6a7b8c9", "kind": "advance",
         "payment_mode": {"id": 2, "name": "Card"}, "amount": "40.00", "reference_no": "448812",
         "reference_date": "2026-10-02", "paid_at": "2026-10-02 16:00:05"},
    ],
    "invoice": None,
    "star_rating": None, "rating_remarks": None,
    "next_order_number": 232,
}

# The same order once both bikes are back -- DC 02 on time, MO 41 twelve
# minutes late -- and the bill settled: 5% card discount, VAT included in the
# fares (4.98 of the 104.50), the balance by card (order_lifecycle_design.md
# 3.3, 3.4).
_RETURNED_ITEMS = [
    {**_ORDER_SAMPLE["items"][0], "status": "returned", "run_minutes": 72, "end_time": "2026-10-02 17:12:00",
     "overtime_amount": "10.00", "total_amount": "60.00"},
    {**_ORDER_SAMPLE["items"][1], "status": "returned", "run_minutes": 60, "end_time": "2026-10-02 17:00:00",
     "overtime_amount": "0.00", "total_amount": "50.00"},
]
_RETURNED_SAMPLE = {**_ORDER_SAMPLE, "items_out": 0, "items": _RETURNED_ITEMS,
                    "order_status": "awaiting_settlement", "order_status_label": "Awaiting Settlement"}
_SETTLED_SAMPLE = {
    **_RETURNED_SAMPLE, "status": "completed", "payment_status": "paid", "completed_at": "2026-10-02 17:13:30",
    "order_status": "received", "order_status_label": "Received",
    "close_by": "Rashed K", "star_rating": "4.5", "rating_remarks": "Bikes were clean, quick service",
    "subtotal": "110.00",
    "discount": {"source": "card", "request_sync_id": "01923e2a-11aa-7b22-8c33-d4e5f6a7b8c9",
                 "discount_percentage": "5.00", "discount_amount": "5.50"},
    "card_discount": {"request_sync_id": "01923e2a-11aa-7b22-8c33-d4e5f6a7b8c9",
                      "discount_percentage": "5.00", "discount_amount": "5.50"},
    "manager_discount": None,
    "tax_percentage": "5.00", "tax_amount": "4.98", "rounding_adjustment": "0.00", "net_amount": "104.50",
    "amount_received": "104.50", "paid_amount": "104.50", "balance_due": "0.00",
    "payments": [
        *_ORDER_SAMPLE["payments"],
        {"sync_id": "01923e1c-0a16-7b22-8c33-d4e5f6a7b8c9", "kind": "settlement",
         "payment_mode": {"id": 2, "name": "Card"}, "amount": "4.50", "reference_no": "4421",
         "reference_date": "2026-10-02", "paid_at": "2026-10-02 17:13:30"},
    ],
    "invoice": {"invoice_no": "DUBPP60182000231", "issued_at": "2026-10-02 17:13:30", "net_amount": "104.50",
                "status": "issued", "cancelled_at": None, "cancel_reason": None},
}

_BOOK_ERRORS = (
    "sync_id_conflict", "order_no_used", "vehicle_already_rented", "vehicle_repeated", "item_id_used",
    "payment_id_used", "unknown_customer", "customer_not_synced", "unknown_payment_mode", "unknown_vehicle",
    "vehicle_not_at_station", "unknown_fare", "unknown_offer", "package_not_available",
    "vehicle_on_test_ride", "vehicle_in_warehouse_service", "unknown_test_ride", "test_ride_closed",
    "vehicle_in_other_cart",
)

_ORDER_DESCRIPTION = """
One rental booking -- the order, its vehicles and any advance payments, in one
call (order_lifecycle_design.md 3.1).

**Ids -- all UUIDv7, all made on the tablet, all resent unchanged on a retry:**
- `sync_id` -- the order's id, and this call's;
- `items[].sync_id` -- each vehicle line's id, used later to return or replace it;
- `payments[].sync_id` -- each payment's id.

**Resending is safe.** The same call again (same `sync_id`, same body) is
answered `duplicate` with the reply first given, and writes nothing. The same
`sync_id` with a *different* body is `sync_id_conflict` -- a bug in the app,
never silently one version or the other. Keys may come in any order.

**`customer_id`, `vehicle_id`, `fare_id`, `offer_id`, `payment_mode_id`** are
ids the tablet already holds from `/customers/lookup`, `/vehicles`, `/fares`
and `/payment-modes`.

**`customer_sync_id`** -- instead of `customer_id`, for a customer this tablet
created and has no server id for yet: the `sync_id` of its `/customers/create`
call. Send **exactly one** of the two. If that create is parked, the booking
is parked behind it (`waiting_on` is the customer's issue) and runs once the
office replays the customer. If the server has never seen it, the booking is
refused `customer_not_synced` (retry: send the create first).

**`order_no`** is the printed receipt number, unique in the company, built
from the top-level `order_no_prefix` that login and `/device/settings` give.
The server reads the running number back out of it (this tablet's prefix and
registration id, then the digits) and raises the tablet's receipt counter to
it -- **even when the booking is refused**, because the receipt was already
printed. `next_order_number` in the reply is the counter after that.

**`transaction_no`** (optional) -- the tablet's count of the day's bookings
with its prefix, as printed: `<transaction_no_prefix>-<n>` from login, e.g.
`DUBPP-12` or `DUBPP-A-12` at a multi-device station. Restarting at 1 each day
is the tablet's job; the server stores it as sent, with no check.

**`payments`** (may be empty or left out) -- the money taken at booking,
one entry per payment mode (cash and card are two entries). Only `advance`
at booking. `amount` more than 0; `reference_no` / `reference_date` for a
card slip or cheque.

**No bill yet.** Each item carries only its `package_minutes` and the
`base_fare` agreed for it. The rest is filled later, never guessed:

| Amount | Filled when |
|---|---|
| item `base_fare` | booking |
| item `run_minutes`, `overtime_amount`, `total_amount` (= base fare + overtime) | that vehicle is returned |
| order `subtotal`, `discount`, `rounding_adjustment`, `net_amount`, `balance_due`; `tax_percentage`, `tax_amount` (the VAT included -- fares include VAT) | the order is settled |
| order `amount_received`, `amount_refunded`, `paid_amount` | each payment, from booking on |

Until then they are `null`. `payment_status` is `pending` while the order is
active, `paid` once it is settled and paid in full, and `balance_due` once it is
settled with part of the bill unpaid -- `balance_due` then says how much (blank
for a cancelled order).

**`fare_details`** (optional per item, for now) -- the fare terms the tablet
priced that line on, sent as one object: `fare_id`, `applied` (`base`,
`season` or `special_price`), `season_id`, `special_price_id` (the special
price -- time window -- that set the price), `package_minutes`, `base_fare`,
`grace_minutes`, `concurrent_interval_minutes`, `concurrent_fare`,
`concurrent_grace_minutes`. Stored exactly as sent and never changed, so the
order keeps the terms it was booked on even if the fare is edited later. The
same on add-vehicle (`item`) and replace (`new_item`). Every order reply
returns it per item (`null` when not sent).

**`package_details`** (optional per item) -- the package the tablet applied
to that vehicle, as one object. The app does all package pricing: the line's
`base_fare` is **already after** the package, and `fare_details` stays the
fare **before** it. Stored exactly as sent, never checked and never used in
any amount; send whatever keys you need. The web shows three of them, so use
these names: `name` (the package's name), `amount_off` (AED taken off this
vehicle, a 3-decimal string) and `is_free_item` (`true` for a free vehicle).
Suggested also: `package_id`, `code`, `promotion_type`, from `packages`.
Leave it out for a vehicle with no package. The same on add-vehicle (`item`)
and replace (`new_item`); every order reply returns it per item and every
invoice per line (`null` when not sent).

**In every order reply**: `open_by` -- who booked the order; `close_by` -- who
settled it (`null` until then); `star_rating` and `rating_remarks` -- the
customer's rating at settle (`null` while running).

**Times** are `YYYY-MM-DD HH:MM:SS` in company time, no offset: `booked_at`
is when the booking happened on the tablet (earlier if it was offline),
`start_time` the rental's own start.

**After a test ride** (optional `test_ride_id`, from `test-rides`): the ride
must be this station's and still on test (`unknown_test_ride`,
`test_ride_closed`). The booking closes it as `rented` and links it to the
order (`test_ride` in the reply); its vehicle may then be booked -- or another
one, if the customer chose differently. Test minutes are not charged: the
fare runs from `start_time`. A vehicle on someone else's test ride is
refused `vehicle_on_test_ride`.

**Errors** carry `data.retry`: `true` -- keep the call queued and send it
again; `false` -- stop and show the operator.

""" + _error_table(*_BOOK_ERRORS)


class OrderCreateView(_OperatorView):
    """POST /api/v1/{app}/orders -- operator app only."""

    park_kind = IssueKind.BOOKING

    @extend_schema(
        tags=["Operator Orders"],
        summary="Book a rental",
        description=_ORDER_DESCRIPTION,
        request=envelope_request("OrderCreateEnvelope", OrderCreateRequest),
        responses=envelope_responses(
            (200, "ok", "Order created.", _ORDER_SAMPLE),
            (200, "duplicate", "Already recorded.", _ORDER_SAMPLE),
            (400, "invalid_request", "sync_id must be a UUIDv7.", {"errors": {"sync_id": "must be a UUIDv7"}}),
            *_error_rows(*_BOOK_ERRORS),
            *parking.SCHEMA_ROWS,
            *_COMMON,
        ),
    )
    def post(self, request, app):
        return self.parked(request, app)

    def perform(self, session, app, request_data, *, replay=False):
        branch, refused = station_of(session, replay=replay)
        if refused:
            return refused
        form = OrderCreateRequest(data=request_data)
        if not form.is_valid():
            # Refused, but the receipt was printed: its number still counts.
            services.count_receipt(session, request_data.get("order_no"))
            raise ValidationError(form.errors)
        values = form.validated_data
        money.refuse_too_precise(form)

        zone = zone_for(branch.company)
        for key in ("booked_at", "start_time"):
            values[key] = timezone.make_aware(values[key], zone)
        for item in values["items"]:
            for key in ("start_time", "expected_end_time"):
                item[key] = timezone.make_aware(item[key], zone)
        for payment in values.get("payments") or []:
            payment["paid_at"] = timezone.make_aware(payment["paid_at"], zone)

        try:
            data, created = services.create_rental_order(
                session, values, request_data,
                lambda order: order_json(order, zone=zone, next_order_number=_counter_number(session)),
                replay=replay,
            )
        except services.OrderRefused as refusal:
            return _refused(refusal)

        if not created:
            return envelope("duplicate", "Already recorded.", data)
        return envelope("ok", "Order created.", data)


_DETAIL_DESCRIPTION = """
One order, whole -- in the same shape every order call answers with. Look it
up by `sync_id` **or** `order_no`, not both. A station-sync push
(`type: order_changed`) carries the `order_id` to send as `sync_id`.

Any tablet at the order's station can read it, so a rental is never stuck on
a dead tablet. An order at another station is `unknown_order`, the same as
one that does not exist.

**`has_device_requests`** (this call only, 4 Dec 2026): `true` when **another**
tablet -- not the one calling -- sent this order a request that still counts: an
order request (discount, complimentary, invoice or receipt reprint, cancel), a
credit-note request or a card-discount request, pending, approved (also later
revoked, used or redeemed), or a mix of approved and rejected. The calling
tablet's own requests never count (owner, 7 Dec 2026). `false` when no other
tablet sent one, or every one was rejected, withdrawn, closed at settle or
cancelled. A request with no tablet recorded counts as another tablet's.
"""


# Request states that no longer count for has_device_requests (owner, 4 Dec 2026):
# turned down, taken back by the operator, or closed unanswered at settle.
_DEAD_ORDER_REQUEST = ("rejected", "withdrawn", "closed")
_DEAD_CREDIT_NOTE = ("rejected", "cancelled")
_DEAD_CARD_CLAIM = ("rejected", "cancelled")


def has_device_requests(order, caller=None):
    """True when another tablet sent this order a request that still counts: an
    order request (discount, complimentary, reprints, cancel), a credit-note
    request or a card-discount request -- pending or decided, anything but
    rejected / withdrawn / closed / cancelled (owner, 4 Dec 2026). Approved,
    revoked, used and redeemed count: something did happen on the order.

    `caller` is the tablet asking: its own requests never count (owner, 7 Dec
    2026). A request with no tablet recorded counts as another tablet's --
    nothing proves the caller sent it (exclude(device=...) keeps NULLs)."""
    from apps.rental.models import CreditNoteSource

    def others(qs):
        return qs.exclude(device=caller) if caller is not None else qs

    return (others(order.requests.exclude(status__in=_DEAD_ORDER_REQUEST)).exists()
            or others(order.credit_notes.filter(source=CreditNoteSource.DEVICE)
                      .exclude(status__in=_DEAD_CREDIT_NOTE)).exists()
            or others(order.card_claims.exclude(status__in=_DEAD_CARD_CLAIM)).exists())


class OrderDetailView(_OperatorView):
    """POST /api/v1/{app}/orders/detail -- operator app only."""

    @extend_schema(
        tags=["Operator Orders"],
        summary="One order, with its items and payments",
        description=_DETAIL_DESCRIPTION,
        request=envelope_request("OrderDetailEnvelope", OrderDetailRequest),
        responses=envelope_responses(
            (200, "ok", "Order.", {**_ORDER_SAMPLE, "has_device_requests": False}),
            (400, "invalid_request", "sync_id or order_no is required.",
             {"errors": {"sync_id": "or order_no is required"}}),
            *_error_rows("unknown_order"),
            *_COMMON,
        ),
    )
    def post(self, request, app):
        branch, refused = self.station(request, app)
        if refused:
            return refused

        _, request_data = request_parts(request)
        form = OrderDetailRequest(data=request_data)
        form.is_valid(raise_exception=True)

        try:
            order = services.order_at_station(
                branch, sync_id=form.validated_data.get("sync_id"), order_no=form.validated_data.get("order_no"),
            )
        except services.OrderRefused as refusal:
            return _refused(refusal)
        data = order_json(order, zone=zone_for(branch.company), next_order_number=_counter_number(request.auth))
        # orders/detail only (4 Dec 2026); the calling tablet's own requests never count (7 Dec 2026)
        data["has_device_requests"] = has_device_requests(order, caller=request.auth.device)
        return envelope("ok", "Order.", data)


_CHANGES_DESCRIPTION = """
**Catch up** with what the station's other tablets did -- for the pushes this
tablet missed (offline, app closed, notification swiped away). Call it at
**login**, on **resume** and on **reconnect**.

* **No `since`** (login, or nothing saved): every order **still running** at
  this station, whatever day it was booked, **and** every order booked or
  changed **today** (company day).
* **`since`** = the `synced_at` of the last answer, sent back unchanged: the
  orders changed after it -- never further back than **24 hours**; older
  than that, call again without `since`.

Save each answer's `synced_at` (the **server's** time -- never use the
tablet's clock) for the next call. Orders come whole, in the shape of
`orders/detail`, most recently changed first; one may come twice across two
calls (a short overlap so none is missed) -- just replace it. At most 500;
`truncated: true` means more changed than that: call again without `since`.

**Station-sync pushes** (sent to the station's *other* operator tablets on
each order change -- not to the tablet that made it): a visible notification
on the Android channel **`station_activity`** (create it, low importance),
`tag` = `order:<order_id>` (one tray entry per order), with data
`type: order_changed`, `order_id`, `order_no`, `action` (book, add, replace,
remove, return, payment, settle, cancel), `branch_id`, `at`. On it, call
`orders/detail` with that `order_id`.

**Requests on an order** are pushed the same way (same channel, same `tag`):
`type: request_changed`, `order_id`, `order_no`, `request_type`
(`order_request`, `credit_note`, `card_discount`), `request_id`, `kind` (an
order request's kind, else empty), `status`, `action` (raised, withdrawn,
cancelled, approved, rejected, revoked, used), `branch_id`, `at`. Never to the
tablet that acted; a decision never to the asking tablet either (it has its own
alert). On it, refresh the request: `orders/requests/status` or
`orders/credit-notes/status` with `order_ids: [order_id]`, or
`card-discounts/approval/status` with `order_id` and `sync_id` = `request_id`.

An order whose requests changed also comes back here (a manager's decision
included): refresh the order requests and credit notes of the orders you
receive (`order_ids`, as above); card discounts from `orders/requests/list`
with `kind: card_discount` (its rows carry `order_id` and `request_sync_id`).
"""


class OrderChangesView(_OperatorView):
    """POST /api/v1/{app}/orders/changes -- operator app only."""

    @extend_schema(
        tags=["Operator Orders"],
        summary="Orders changed at this station since the last call (catch-up)",
        description=_CHANGES_DESCRIPTION,
        request=envelope_request("OrderChangesEnvelope", OrderChangesRequest, request_data_required=False),
        responses=envelope_responses(
            (200, "ok", "Changes.", {"synced_at": "2026-10-26 15:47:12", "orders": [_ORDER_SAMPLE], "total": 1,
                                     "truncated": False}),
            (400, "invalid_request", "since must be YYYY-MM-DD HH:MM:SS.",
             {"errors": {"since": "must be YYYY-MM-DD HH:MM:SS"}}),
            *_COMMON,
        ),
    )
    def post(self, request, app):
        branch, refused = self.station(request, app)
        if refused:
            return refused
        _, request_data = request_parts(request)
        form = OrderChangesRequest(data=request_data)
        form.is_valid(raise_exception=True)
        zone = zone_for(branch.company)
        since = form.validated_data.get("since")
        since = timezone.make_aware(since, zone) if since else None
        now = timezone.now()
        orders, truncated = services.station_changes(branch, since, now=now)
        counter = _counter_number(request.auth)
        return envelope("ok", "Changes.", {
            "synced_at": now.astimezone(zone).strftime("%Y-%m-%d %H:%M:%S"),
            "orders": [order_json(order, zone=zone, next_order_number=counter) for order in orders],
            "total": len(orders), "truncated": truncated,
        })


_RECENT_DESCRIPTION = f"""
The station's **{services.RECENT_STATION_INVOICES} newest invoices**, issued on any tablet at this
station -- newest first by `issued_at` (when the order was settled on the
tablet, so one uploaded late from offline sits where it happened).

Each invoice is whole, as printed: its number and time, the order it bills,
the customer, every vehicle line (package, minutes run, base fare, overtime,
total), the subtotal, discount (and where it came from), VAT inside the net,
rounding, the net amount, and the payments taken. Money is 3-decimal strings.

Send `request_data: {{}}`. The station is this tablet's own. A station with no
invoices yet answers `invoices: []`. A settle still queued or parked on a
tablet is not on the server, so its invoice is not listed.
"""


class InvoiceRecentView(_OperatorView):
    """POST /api/v1/{app}/invoices/recent -- operator app only."""

    @extend_schema(
        tags=["Operator Invoices"],
        summary=f"The station's last {services.RECENT_STATION_INVOICES} invoices",
        description=_RECENT_DESCRIPTION,
        request=envelope_request("InvoiceRecentEnvelope", InvoiceRecentRequest, request_data_required=False),
        responses=envelope_responses(
            (200, "ok", "Recent invoices.", {"invoices": [_INVOICE_SAMPLE]}),
            *_COMMON,
        ),
    )
    def post(self, request, app):
        branch, refused = self.station(request, app)
        if refused:
            return refused
        _, request_data = request_parts(request)
        InvoiceRecentRequest(data=request_data).is_valid(raise_exception=True)

        zone = zone_for(branch.company)
        invoices = [invoice_json(invoice, zone) for invoice in services.recent_invoices(branch)]
        return envelope("ok", "Recent invoices.", {"invoices": invoices})


_INVOICE_DETAIL_DESCRIPTION = """
One invoice of this station, whole -- the same shape as each entry of
`invoices/recent`: number and time, the order, the customer, every vehicle
line, subtotal, discount, VAT, rounding, net and the payments. For printing an
invoice again after an approved **`reprint`** (then report it with
`orders/requests/used`), or for a tablet that lost its own copy.

Send **exactly one** of `order_id` (the order the invoice bills) or
`invoice_no` (the same as the order number). An order not settled yet has no
invoice; an invoice at another station is answered the same:
`unknown_invoice`.
"""


class InvoiceDetailView(_OperatorView):
    """POST /api/v1/{app}/invoices/detail -- operator app only."""

    @extend_schema(
        tags=["Operator Invoices"],
        summary="One invoice, by its order or its number",
        description=_INVOICE_DETAIL_DESCRIPTION,
        request=envelope_request("InvoiceDetailEnvelope", InvoiceDetailRequest),
        responses=envelope_responses(
            (200, "ok", "Invoice.", _INVOICE_SAMPLE),
            (400, "invalid_request", "order_id or invoice_no is required.",
             {"errors": {"order_id": "or invoice_no is required"}}),
            *_error_rows("unknown_invoice", "invoice_void"),
            *_COMMON,
        ),
    )
    def post(self, request, app):
        branch, refused = self.station(request, app)
        if refused:
            return refused
        _, request_data = request_parts(request)
        form = InvoiceDetailRequest(data=request_data)
        form.is_valid(raise_exception=True)
        values = form.validated_data
        money.refuse_too_precise(form)
        invoice = services.invoice_at_station(branch, order_id=values.get("order_id"),
                                              invoice_no=values.get("invoice_no"))
        if invoice is None:
            return _refused(services.OrderRefused("unknown_invoice"))
        if invoice.order.status == OrderStatus.CANCELLED:       # cancelled after settle: void
            return _refused(services.OrderRefused("invoice_void"))
        return envelope("ok", "Invoice.", invoice_json(invoice, zone_for(branch.company)))


_BLOCKED_DESCRIPTION = """
Your company's **blocked customers**, most recently blocked first, 50 a page
(`page`, from 1). Each is the customer's full record, as `customers/lookup`
sends it, with `block_reason`, `blocked_at` (company time) and `blocked_by`.
A customer blocked before 13 Oct 2026 has no `blocked_at` / `blocked_by` and
comes last. Blocking and unblocking are done on the web.
"""


class CustomerBlockedView(_OperatorView):
    """POST /api/v1/{app}/customers/blocked -- operator app only."""

    @extend_schema(
        tags=["Operator Customers"],
        summary="Your company's blocked customers",
        description=_BLOCKED_DESCRIPTION,
        request=envelope_request("CustomerBlockedEnvelope", CustomerBlockedRequest, request_data_required=False),
        responses=envelope_responses(
            (200, "ok", "Blocked customers.",
             {"customers": [_CUSTOMER_BLOCKED_SAMPLE], "page": 1, "pages": 1, "total": 1}),
            (400, "invalid_request", "page must be 1 or more.", {"errors": {"page": "must be 1 or more"}}),
            *_COMMON,
        ),
    )
    def post(self, request, app):
        branch, refused = self.station(request, app)
        if refused:
            return refused
        _, request_data = request_parts(request)
        form = CustomerBlockedRequest(data=request_data)
        form.is_valid(raise_exception=True)

        page = Paginator(services.blocked_customers(branch.company), BLOCKED_PAGE).get_page(
            form.validated_data["page"])
        zone = zone_for(branch.company)
        return envelope("ok", "Blocked customers.", {
            "customers": [_customer_json(c, zone) for c in page.object_list],
            "page": page.number, "pages": page.paginator.num_pages, "total": page.paginator.count,
        })


_FLOW = """
**Every rental, direct ones too:** book → return each vehicle → settle. A direct
rental is returned like any other (overtime 0, so total = base fare), and its
payment may be taken at settle instead of up front.
"""

_RETURN_ERRORS = (
    "order_not_synced", "sync_id_conflict", "order_closed", "unknown_item", "item_not_active",
    "invalid_return_time", "amount_mismatch",
)

_RETURN_DESCRIPTION = """
One vehicle back (order_lifecycle_design.md 3.3). The line closes as `returned`
and the vehicle can be rented again at once.

**`sync_id`** is this call's own id (UUIDv7, made on the tablet, resent
unchanged); `order_id` and `item_id` are the order's and the line's.

**The tablet works out the amounts:** `run_minutes` (how long it ran),
`overtime_amount` (0 if on time) and `total_amount`. The server stores them as
sent, checking only that `total_amount` = the line's `base_fare` +
`overtime_amount` (`amount_mismatch`).

Any tablet at the order's station can return it. A return that reaches the
server before its booking is `order_not_synced` -- keep it queued and retry.
""" + _FLOW + """
""" + _error_table(*_RETURN_ERRORS)


class OrderReturnView(_OperatorView):
    """POST /api/v1/{app}/orders/return -- operator app only."""

    park_kind = IssueKind.RETURN

    @extend_schema(
        tags=["Operator Orders"],
        summary="Return one vehicle",
        description=_RETURN_DESCRIPTION,
        request=envelope_request("OrderReturnEnvelope", OrderReturnRequest),
        responses=envelope_responses(
            (200, "ok", "Vehicle returned.", _RETURNED_SAMPLE),
            (200, "duplicate", "Already recorded.", _RETURNED_SAMPLE),
            (400, "invalid_request", "run_minutes is required.", {"errors": {"run_minutes": "is required"}}),
            *_error_rows(*_RETURN_ERRORS),
            *parking.SCHEMA_ROWS,
            *_COMMON,
        ),
    )
    def post(self, request, app):
        return self.parked(request, app)

    def perform(self, session, app, request_data, *, replay=False):
        branch, refused = station_of(session, replay=replay)
        if refused:
            return refused
        form = OrderReturnRequest(data=request_data)
        form.is_valid(raise_exception=True)
        values = form.validated_data
        money.refuse_too_precise(form)
        zone = zone_for(branch.company)
        values["returned_at"] = timezone.make_aware(values["returned_at"], zone)

        try:
            data, done = services.return_item(
                session, values, request_data,
                lambda order: order_json(order, zone=zone, next_order_number=_counter_number(session)),
            )
        except services.OrderRefused as refusal:
            return _refused(refusal)
        return envelope("ok", "Vehicle returned.", data) if done else envelope("duplicate", "Already recorded.", data)


_SETTLE_ERRORS = (
    "order_not_synced", "sync_id_conflict", "order_closed", "items_still_out", "amount_mismatch",
    "rounding_mismatch",
    "overpaid", "refund_exceeds_received", "unknown_card_claim", "card_discount_revoked", "card_claim_not_approved",
    "unknown_card_discount",
    "unknown_discount_request", "discount_request_not_approved", "discount_mismatch",
    "unknown_complimentary_request", "complimentary_request_not_approved", "unknown_payment_mode",
    "payment_id_used",
)

_SETTLE_DESCRIPTION = """
Close the bill (order_lifecycle_design.md 3.4). Every vehicle must already be
returned (`items_still_out`). In one step: the bill is stored, the card
discount redeemed, the payments recorded, the order **completed** (payment
status `paid`) and the **invoice** issued -- numbered by the order number.

**The tablet works out the whole bill and sends it:** `subtotal`, the discount,
`rounding_adjustment` (may be negative), `net_amount`, and the VAT figures.
The server only checks that the figures agree (`amount_mismatch`):
- `subtotal` = the returned vehicles' `total_amount`s (replaced or removed
  vehicles are not billed);
- `net_amount` = `subtotal` − `discount_amount` + `rounding_adjustment`.

**VAT is included in the fares** -- nothing is added for it.
`tax_percentage` and `tax_amount` are the VAT *contained* in `net_amount`
(`net_amount` × rate / (100 + rate), to 2 places: 104.50 at 5% → 4.98); they
are stored as sent and printed on the tax invoice, never part of the sum.

**The discount** (optional): `card_discount`, `manager_discount`, **both**
(owner, 13 Nov 2026), or `complimentary` **alone** (with either of the others it
is `invalid_request`). A card and a manager discount are each worked out on the
**full subtotal** and checked against their own approval; the net check uses
their sum, **never more than the subtotal**: when they add up to more, the bill
is **net 0** -- send `net_amount` 0, `rounding_adjustment` 0 and `tax_amount` 0
(else `amount_mismatch`), with each discount's own amount as it is. The reply
and the invoice keep both (`card_discount`, `manager_discount`;
`discount_source` `card_manager`), and `discount_amount` is what the bill took
off in all.

**`card_discount`** -- a card discount, one of:
- `{request_sync_id, discount_percentage, discount_amount}` -- an approved
  card-discount request (`request_sync_id` = the `sync_id` you sent to
  `card-discounts/approval`): it becomes redeemed;
- `{card_discount_id, card_number, discount_percentage, discount_amount}` -- an
  automatic discount: recorded as a new redemption. Add
  `card_discount_window_id` (optional) when the % came from one of the
  discount's `time_windows`; an id not of this discount is ignored.

Every other card-discount request on the order still pending, or approved but
not applied, is cancelled.

**An approval the bill leaves out does not stop the settle** (owner, 24 Dec
2026) -- a card discount, a manager discount or a complimentary approved while
the tablet was offline, or for another tablet. The bill is saved as sent and the
approval is closed: a card-discount request becomes `cancelled`, a manager
discount or complimentary `revoked` with `revoke_note` "Not applied: settled
without it". There is **no error**, so when online read
`card-discounts/approval/status` and `orders/requests/status` just before making
the bill, and apply what is approved. The manager who approved it is told.

A complimentary's approval revokes the order's card and manager discounts
(`revoke_note` "Replaced by complimentary"). A bill the tablet already made with
one of them is still **accepted**; a discount a manager revoked is not.

**`manager_discount`** -- a manager's approved discount
(`orders/requests`, kind `discount`):
`{request_sync_id, discount_percentage, discount_amount}` --
`request_sync_id` = the `sync_id` you sent to `orders/requests`. It must be
this order's request and **approved** (`unknown_discount_request`,
`discount_request_not_approved` -- a revoked one too). It must match the
approval (`discount_mismatch`, the expected figures in `data`):
- a **percent** approval: `discount_percentage` = the approved %;
  `discount_amount` is yours, worked out on the bill;
- an **amount** approval: leave `discount_percentage` out; `discount_amount` =
  the approved AED, or the `subtotal` if the bill is smaller (net 0).

A request still pending at settle is closed.

**`complimentary`** -- an approved complimentary ride (`orders/requests`, kind
`complimentary`): `{request_sync_id}`. The **whole subtotal** is the discount:
send `net_amount` 0, `tax_amount` 0 and `rounding_adjustment` 0
(`amount_mismatch`). Any advance taken goes back as **`refund`** entries in
`payments`, so the bill ends paid 0 and the payment history keeps them. It must
be this order's approved complimentary request
(`unknown_complimentary_request`, `complimentary_request_not_approved`). The invoice prints as usual, marked
COMPLIMENTARY.

**`payments`** -- only the money actually taken: `settlement` for what the
customer paid now, `refund` for money handed back when they paid more than the
bill. After them, what was received minus refunded may be **less** than
`net_amount` (owner, 27 Nov 2026): the customer left a balance, the bill still
settles at its real `net_amount`, and the reply's `balance_due` /
`payment_status: "balance_due"` show what is unpaid (the field staff makes it
good outside the books; it is never collected through this API). It may never
be **more** (`overpaid`: refund the extra), and the refunds may never exceed
what was received (`refund_exceeds_received`); either way nothing is written. A
bill of 0 settles too, so a complimentary ride must refund its advance.

**`star_rating`** (optional) -- the customer's rating of this rental, 1 to 5
with at most one decimal (`4.5`, `5`, `2.5`); leave it out or send null when
none was given. Stored on the invoice and returned as the customer's
`star_rating` until a later settle rates them again. A settle that arrives late
(parked offline) never replaces a rating from a later `settled_at`.
**A rating of 1 blocks the customer** (as a block from the Blocked Customers
screen): the reason is `rating_remarks`, or "1 star rated for Invoice
<order_no>" when none is sent. An already-blocked customer is left as is.

**`rating_remarks`** (optional, up to 500 characters) -- what the customer said
with the rating. Kept on this order's invoice only (not on the customer), and
returned as the order's and the invoice's `rating_remarks`. On a 1-star
rating it is also the block reason (its first 255 characters).
""" + _FLOW + """
""" + _error_table(*_SETTLE_ERRORS)


def _settle_example(name, discount, **bill):
    body = {
        "sync_id": "01923e1c-0a15-7b22-8c33-d4e5f6a7b8c9", "order_id": "01923e1c-0a11-7b22-8c33-d4e5f6a7b8c9",
        "settled_at": "2026-10-02 17:13:30", "subtotal": "110.000", **discount,
        "tax_percentage": "5.00", "tax_amount": "4.976", "rounding_adjustment": "0.000",
        "net_amount": "104.500",
        "payments": [{"sync_id": "01923e1c-0a16-7b22-8c33-d4e5f6a7b8c9", "kind": "settlement",
                      "payment_mode_id": 2, "amount": "4.500", "reference_no": "4421",
                      "reference_date": "2026-10-02", "paid_at": "2026-10-02 17:13:30"}],
        "star_rating": "4.5", "rating_remarks": "Bikes were clean, quick service",
        **bill,
    }
    return OpenApiExample(name, request_only=True, value={"credentials": {}, "request_data": body})


_SETTLE_EXAMPLES = [
    _settle_example("manager discount, approved as percent", {"manager_discount": {
        "request_sync_id": "01923e2b-77aa-7b22-8c33-d4e5f6a7b8c9", "discount_percentage": "5.00",
        "discount_amount": "5.500"}}),
    _settle_example("manager discount, approved as AED amount", {"manager_discount": {
        "request_sync_id": "01923e2b-77aa-7b22-8c33-d4e5f6a7b8c9", "discount_amount": "5.500"}}),
    _settle_example("approved card-discount request", {"card_discount": {
        "request_sync_id": "01923e2a-11aa-7b22-8c33-d4e5f6a7b8c9", "discount_percentage": "5.00",
        "discount_amount": "5.500"}}),
    _settle_example("automatic card discount", {"card_discount": {
        "card_discount_id": 7, "card_discount_window_id": 4, "card_number": "4111 22** **** 3344",
        "discount_percentage": "5.00", "discount_amount": "5.500"}}),
    _settle_example(
        "card + manager discount, both on the full 110.000",
        {"card_discount": {"request_sync_id": "01923e2a-11aa-7b22-8c33-d4e5f6a7b8c9", "discount_percentage": "5.00",
                           "discount_amount": "5.500"},
         "manager_discount": {"request_sync_id": "01923e2b-77aa-7b22-8c33-d4e5f6a7b8c9",
                              "discount_percentage": "10.00", "discount_amount": "11.000"}},
        tax_amount="4.452", net_amount="93.500",
        payments=[{"sync_id": "01923e1c-0a16-7b22-8c33-d4e5f6a7b8c9", "kind": "refund", "payment_mode_id": 1,
                   "amount": "6.500", "reference_no": "", "paid_at": "2026-10-02 17:13:30"}],
    ),
    _settle_example("customer left a balance: only the AED 100 advance paid, 4.500 due", {}, payments=[]),
    _settle_example(
        "complimentary, the AED 100 advance refunded",
        {"complimentary": {"request_sync_id": "01923e2b-99cc-7b22-8c33-d4e5f6a7b8c9"}},
        tax_amount="0.000", net_amount="0.000",
        payments=[{"sync_id": "01923e1c-0a16-7b22-8c33-d4e5f6a7b8c9", "kind": "refund", "payment_mode_id": 1,
                   "amount": "100.000", "reference_no": "", "paid_at": "2026-10-02 17:13:30"}],
    ),
]


class OrderSettleView(_OperatorView):
    """POST /api/v1/{app}/orders/settle -- operator app only."""

    park_kind = IssueKind.SETTLE

    @extend_schema(
        tags=["Operator Orders"],
        summary="Settle an order and issue its invoice",
        description=_SETTLE_DESCRIPTION,
        request=envelope_request("OrderSettleEnvelope", OrderSettleRequest),
        examples=_SETTLE_EXAMPLES,
        responses=envelope_responses(
            (200, "ok", "Order settled.", _SETTLED_SAMPLE),
            (200, "duplicate", "Already recorded.", _SETTLED_SAMPLE),
            (400, "invalid_request", "net_amount is required.", {"errors": {"net_amount": "is required"}}),
            *_error_rows(*_SETTLE_ERRORS),
            *parking.SCHEMA_ROWS,
            *_COMMON,
        ),
    )
    def post(self, request, app):
        return self.parked(request, app)

    def perform(self, session, app, request_data, *, replay=False):
        branch, refused = station_of(session, replay=replay)
        if refused:
            return refused
        form = OrderSettleRequest(data=request_data)
        form.is_valid(raise_exception=True)
        values = form.validated_data
        money.refuse_too_precise(form)
        zone = zone_for(branch.company)
        values["settled_at"] = timezone.make_aware(values["settled_at"], zone)
        for payment in values.get("payments") or []:
            payment["paid_at"] = timezone.make_aware(payment["paid_at"], zone)

        try:
            data, done = services.settle_order(
                session, values, request_data,
                lambda order: order_json(order, zone=zone, next_order_number=_counter_number(session)),
            )
        except services.OrderRefused as refusal:
            return _refused(refusal)
        return envelope("ok", "Order settled.", data) if done else envelope("duplicate", "Already recorded.", data)


# -- Add, replace, remove a vehicle ---------------------------------------------------

_ADDED_ITEM = {
    **_ORDER_SAMPLE["items"][1], "sync_id": "01923e1c-0a17-7b22-8c33-d4e5f6a7b8c9",
    "vehicle": {"id": 1050, "name": "MO 50", "identifier": "VB1250"}, "package_minutes": 30,
    "start_time": "2026-10-02 16:30:00", "expected_end_time": "2026-10-02 17:00:00", "base_fare": "30.00",
}
_ADDED_SAMPLE = {
    **_ORDER_SAMPLE, "items_out": 3, "items": [*_ORDER_SAMPLE["items"], _ADDED_ITEM],
    "amount_received": "130.00", "paid_amount": "130.00",
    "payments": [
        *_ORDER_SAMPLE["payments"],
        {"sync_id": "01923e1c-0a18-7b22-8c33-d4e5f6a7b8c9", "kind": "advance",
         "payment_mode": {"id": 1, "name": "Cash"}, "amount": "30.00", "reference_no": "",
         "reference_date": None, "paid_at": "2026-10-02 16:30:00"},
    ],
}
_REPLACED_SAMPLE = {
    **_ORDER_SAMPLE,
    "items": [
        {**_ORDER_SAMPLE["items"][0], "status": "replaced", "end_time": "2026-10-02 16:20:00",
         "reason": "Chain broken"},
        _ORDER_SAMPLE["items"][1],
        {**_ORDER_SAMPLE["items"][0], "sync_id": "01923e1c-0a19-7b22-8c33-d4e5f6a7b8c9",
         "vehicle": {"id": 1042, "name": "MO 42", "identifier": "VB1242"},
         "start_time": "2026-10-02 16:20:00",
         "replaced_item_id": _ORDER_SAMPLE["items"][0]["sync_id"]},
    ],
}
_REMOVED_SAMPLE = {
    **_ORDER_SAMPLE, "items_out": 1,
    "items": [
        _ORDER_SAMPLE["items"][0],
        {**_ORDER_SAMPLE["items"][1], "status": "removed", "end_time": "2026-10-02 16:05:00",
         "reason": "Booked by mistake"},
    ],
}

_CHANGE_ERRORS = ("order_not_synced", "sync_id_conflict", "order_closed")
_NEW_LINE_ERRORS = (
    "vehicle_already_rented", "vehicle_not_at_station", "unknown_vehicle", "unknown_fare", "unknown_offer",
    "package_not_available", "item_id_used", "vehicle_on_test_ride", "vehicle_in_warehouse_service",
    "vehicle_in_other_cart",
)
_ADD_ERRORS = (*_CHANGE_ERRORS, *_NEW_LINE_ERRORS, "unknown_payment_mode", "payment_id_used")
_REPLACE_ERRORS = (*_CHANGE_ERRORS, "unknown_item", "item_not_active", "invalid_time", "vehicle_repeated",
                   *_NEW_LINE_ERRORS)
_REMOVE_ERRORS = (*_CHANGE_ERRORS, "unknown_item", "item_not_active", "invalid_time")

_CHANGE_RULES = """
**`sync_id`** is this call's own id (UUIDv7, made on the tablet, resent
unchanged); a new line has its own `sync_id` too. Any tablet at the order's
station can make the change, while the order is still active (`order_closed`
once it is settled or cancelled). A call that reaches the server before its
booking is `order_not_synced` -- keep it queued and retry.
"""

_ADD_DESCRIPTION = """
Another vehicle joins an active order. The new `item` is checked as at
booking: this company's, at this station, not already out. It carries only
its package and agreed `base_fare`; its final amount comes at return.

**`payments`** (optional, `advance` only) -- money taken for the added vehicle,
recorded in this same call. Send each payment once: here, or alone through
the payments call -- never both.
""" + _CHANGE_RULES + """
""" + _error_table(*_ADD_ERRORS)

_REPLACE_DESCRIPTION = """
A vehicle swapped for another (order_lifecycle_design.md 3.2), in one step:
- the old line (`old_item_id`) closes as **`replaced`** at `replaced_at`, with
  the `reason` (required) -- it is **never billed**, and its vehicle is free
  at once;
- the `new_item` starts, with `replaced_item_id` pointing back at the old line,
  carrying the package's `base_fare` (the customer pays for one package).

The replacement must be another vehicle (`vehicle_repeated`), checked as at
booking; `replaced_at` cannot be before the old line's start (`invalid_time`).
""" + _CHANGE_RULES + """
""" + _error_table(*_REPLACE_ERRORS)

_REMOVE_DESCRIPTION = """
A vehicle taken off the order with no replacement. The line stays on the
order as **`removed`**, with `removed_at` and the `reason` (required) -- it is
**never billed** nor invoiced, `items_out` no longer counts it, and the
vehicle is free at once. A vehicle the customer rode is **returned**, not
removed.
""" + _CHANGE_RULES + """
""" + _error_table(*_REMOVE_ERRORS)


class _ChangeView(_OperatorView):
    """One change to an active order: validate, make the times company-aware,
    run the service, answer ok / duplicate / the refusal."""

    form_class = None
    times = ()
    item_keys = ()
    done_message = ""

    def change(self, session, values, request_data, reply_for, *, replay=False):
        raise NotImplementedError

    def post(self, request, app):
        return self.parked(request, app)

    def perform(self, session, app, request_data, *, replay=False):
        branch, refused = station_of(session, replay=replay)
        if refused:
            return refused
        form = self.form_class(data=request_data)
        form.is_valid(raise_exception=True)
        values = form.validated_data
        money.refuse_too_precise(form)
        zone = zone_for(branch.company)
        for key in self.times:
            values[key] = timezone.make_aware(values[key], zone)
        for key in self.item_keys:
            for time_key in ("start_time", "expected_end_time"):
                values[key][time_key] = timezone.make_aware(values[key][time_key], zone)
        for payment in values.get("payments") or []:
            payment["paid_at"] = timezone.make_aware(payment["paid_at"], zone)

        try:
            data, done = self.change(
                session, values, request_data,
                lambda order: order_json(order, zone=zone, next_order_number=_counter_number(session)),
                replay=replay,
            )
        except services.OrderRefused as refusal:
            return _refused(refusal)
        return envelope("ok", self.done_message, data) if done else envelope("duplicate", "Already recorded.", data)


class OrderAddView(_ChangeView):
    """POST /api/v1/{app}/orders/add -- operator app only."""

    park_kind = IssueKind.ADD

    form_class, times, item_keys, done_message = OrderAddRequest, ("added_at",), ("item",), "Vehicle added."

    @extend_schema(
        tags=["Operator Orders"],
        summary="Add a vehicle to an order",
        description=_ADD_DESCRIPTION,
        request=envelope_request("OrderAddEnvelope", OrderAddRequest),
        responses=envelope_responses(
            (200, "ok", "Vehicle added.", _ADDED_SAMPLE),
            (200, "duplicate", "Already recorded.", _ADDED_SAMPLE),
            (400, "invalid_request", "item is required.", {"errors": {"item": "is required"}}),
            *_error_rows(*_ADD_ERRORS),
            *parking.SCHEMA_ROWS,
            *_COMMON,
        ),
    )
    def post(self, request, app):
        return super().post(request, app)

    def change(self, *args, replay=False):
        return services.add_item(*args, replay=replay)


class OrderReplaceView(_ChangeView):
    """POST /api/v1/{app}/orders/replace -- operator app only."""

    park_kind = IssueKind.REPLACE

    form_class, times, item_keys = OrderReplaceRequest, ("replaced_at",), ("new_item",)
    done_message = "Vehicle replaced."

    @extend_schema(
        tags=["Operator Orders"],
        summary="Replace a vehicle on an order",
        description=_REPLACE_DESCRIPTION,
        request=envelope_request("OrderReplaceEnvelope", OrderReplaceRequest),
        responses=envelope_responses(
            (200, "ok", "Vehicle replaced.", _REPLACED_SAMPLE),
            (200, "duplicate", "Already recorded.", _REPLACED_SAMPLE),
            (400, "invalid_request", "reason is required.", {"errors": {"reason": "is required"}}),
            *_error_rows(*_REPLACE_ERRORS),
            *parking.SCHEMA_ROWS,
            *_COMMON,
        ),
    )
    def post(self, request, app):
        return super().post(request, app)

    def change(self, *args, replay=False):
        return services.replace_item(*args, replay=replay)


class OrderRemoveView(_ChangeView):
    """POST /api/v1/{app}/orders/remove -- operator app only."""

    park_kind = IssueKind.REMOVE

    form_class, times, done_message = OrderRemoveRequest, ("removed_at",), "Vehicle removed."

    @extend_schema(
        tags=["Operator Orders"],
        summary="Remove a vehicle from an order",
        description=_REMOVE_DESCRIPTION,
        request=envelope_request("OrderRemoveEnvelope", OrderRemoveRequest),
        responses=envelope_responses(
            (200, "ok", "Vehicle removed.", _REMOVED_SAMPLE),
            (200, "duplicate", "Already recorded.", _REMOVED_SAMPLE),
            (400, "invalid_request", "reason is required.", {"errors": {"reason": "is required"}}),
            *_error_rows(*_REMOVE_ERRORS),
            *parking.SCHEMA_ROWS,
            *_COMMON,
        ),
    )
    def post(self, request, app):
        return super().post(request, app)

    def change(self, *args, replay=False):
        return services.remove_item(*args)


# -- Standalone payments ----------------------------------------------------------------

_ADVANCE_ENTRIES = [
    {"sync_id": "01923e1c-0a20-7b22-8c33-d4e5f6a7b8c9", "kind": "advance",
     "payment_mode": {"id": 1, "name": "Cash"}, "amount": "50.00", "reference_no": "",
     "reference_date": None, "paid_at": "2026-10-02 16:40:00"},
    {"sync_id": "01923e1c-0a21-7b22-8c33-d4e5f6a7b8c9", "kind": "advance",
     "payment_mode": {"id": 2, "name": "Card"}, "amount": "20.00", "reference_no": "448901",
     "reference_date": "2026-10-02", "paid_at": "2026-10-02 16:40:00"},
]
_ADVANCE_SAMPLE = {
    **_ORDER_SAMPLE, "amount_received": "170.00", "paid_amount": "170.00",
    "payments": [*_ORDER_SAMPLE["payments"], *_ADVANCE_ENTRIES],
}
_REFUND_SAMPLE = {
    **_ORDER_SAMPLE, "amount_refunded": "40.00", "paid_amount": "60.00",
    "payments": [
        *_ORDER_SAMPLE["payments"],
        {"sync_id": "01923e1c-0a22-7b22-8c33-d4e5f6a7b8c9", "kind": "refund",
         "payment_mode": {"id": 1, "name": "Cash"}, "amount": "40.00", "reference_no": "R-17",
         "reference_date": "2026-10-02", "paid_at": "2026-10-02 16:45:00"},
    ],
}

_PAYMENTS_ERRORS = ("order_not_synced", "sync_id_conflict", "order_closed", "unknown_payment_mode",
                    "payment_id_used")

_PAYMENTS_DESCRIPTION = """
Money moving on its own: an **extra advance** mid-rental, or a **refund** --
part of an advance handed back, or money returned after a cancel is approved.

**One `kind` for the whole call** -- `advance` or `refund` -- and a list of
`payments` (cash and card together are two entries, recorded together or not
at all). Each entry has its own `sync_id` (UUIDv7); `amount` is more than 0;
`reference_no` / `reference_date` for a card slip or cheque.

| Order is | `advance` | `refund` |
|---|---|---|
| active | yes | yes |
| cancelled | no | yes |
| completed | no | no -- the bill is invoiced |

Anything else is `order_closed`.

**Send each payment once.** Money that belongs to a booking, an added vehicle
or a settlement goes in that call's own `payments` -- never again here; the
same payment `sync_id` twice is `payment_id_used`.
""" + _CHANGE_RULES + """
""" + _error_table(*_PAYMENTS_ERRORS)


class OrderPaymentsView(_ChangeView):
    """POST /api/v1/{app}/orders/payments -- operator app only."""

    park_kind = IssueKind.PAYMENTS

    form_class, done_message = OrderPaymentsRequest, "Payment recorded."

    @extend_schema(
        tags=["Operator Orders"],
        summary="Take an extra advance, or record a refund",
        description=_PAYMENTS_DESCRIPTION,
        request=envelope_request("OrderPaymentsEnvelope", OrderPaymentsRequest),
        responses=envelope_responses(
            (200, "ok", "Payment recorded.", _ADVANCE_SAMPLE, "ok (advance)"),
            (200, "ok", "Payment recorded.", _REFUND_SAMPLE, "ok (refund)"),
            (200, "duplicate", "Already recorded.", _ADVANCE_SAMPLE),
            (400, "invalid_request", "kind must be advance or refund.",
             {"errors": {"kind": "must be advance or refund"}}),
            *_error_rows(*_PAYMENTS_ERRORS),
            *parking.SCHEMA_ROWS,
            *_COMMON,
        ),
    )
    def post(self, request, app):
        return super().post(request, app)

    def change(self, *args, replay=False):
        return services.record_payments(*args)


# -- Credit notes ---------------------------------------------------------------------

_CREDIT_NOTE_PENDING_SAMPLE = {
    "credit_note_id": "01a1013d-fa97-7179-93ae-3ae25842f1ce", "order_id": "01a0fbf0-cd1e-7002-a9e6-6c4c162129a7",
    "order_no": "CF0011017000003", "source": "device", "status": "pending", "credit_note_no": None,
    "net_amount": None, "tax_amount": None, "taxable_amount": None, "reason": "Bike chain broke after 10 minutes",
    "decision_remark": "", "decided_at": None,
}
_CREDIT_NOTE_APPROVED_SAMPLE = {
    **_CREDIT_NOTE_PENDING_SAMPLE, "status": "approved", "credit_note_no": "CF0011017000003CN",
    "net_amount": "21.00", "tax_amount": "1.00", "taxable_amount": "20.00",
    "decision_remark": "Half refund agreed", "decided_at": "2026-10-06T10:42:00+00:00",
}
_CREDIT_NOTE_WEB_SAMPLE = {
    **_CREDIT_NOTE_APPROVED_SAMPLE, "credit_note_id": "01a1020a-1b2c-7d3e-8f40-5a6b7c8d9e0f",
    "order_id": "01a0fbf1-0000-7000-8000-000000000001", "order_no": "CF0011017000004",
    "credit_note_no": "CF0011017000004CN", "source": "web", "reason": "Complaint by phone",
    "decision_remark": "",
}

_CREDIT_NOTE_REQUEST_ERRORS = (
    "order_not_synced", "sync_id_conflict", "order_not_settled", "credit_note_pending", "credit_note_issued",
)
_CREDIT_NOTE_CANCEL_ERRORS = ("sync_id_conflict", "unknown_credit_note", "credit_note_closed")

_CREDIT_NOTE_RULES = """
**A credit note** is a partial refund on a **settled** order, issued against its
invoice. The tablet only **asks**: the back office sets the amount when it
approves, or rejects. The back office can also issue one directly on the web
(`source: web`) -- the tablet sees those through `credit-notes/status`.
Nothing here changes the order, its invoice or its payments.

`status`: `pending` (waiting) · `approved` (issued: `credit_note_no` and the
amounts are filled -- `net_amount` is given back, VAT included, `tax_amount` the
VAT inside it) · `rejected` (see `decision_remark`) · `cancelled` (the tablet
withdrew it). After a rejection or a cancel the order may be asked again; while
one is pending, or once one is approved, it may not.
"""

_CREDIT_NOTE_REQUEST_DESCRIPTION = _CREDIT_NOTE_RULES + """
**This call** asks for one. `sync_id` is a UUIDv7 made on the tablet and resent
unchanged on retry -- it **becomes the credit note's id** (`credit_note_id`).
`order_id` is the settled order's sync_id; `requested_at` the tablet's time;
`reason` optional free text. Any tablet of the company may ask, for any order.
""" + _error_table(*_CREDIT_NOTE_REQUEST_ERRORS)

_CREDIT_NOTE_CANCEL_DESCRIPTION = _CREDIT_NOTE_RULES + """
**This call** withdraws a request that is still `pending`. `sync_id` is this
call's own UUIDv7; `credit_note_id` the request's. Cancelling one already
cancelled answers the same; an approved or rejected one is `credit_note_closed`.
""" + _error_table(*_CREDIT_NOTE_CANCEL_ERRORS)

_CREDIT_NOTE_STATUS_DESCRIPTION = _CREDIT_NOTE_RULES + """
**This call** reads where they stand: send the `order_ids` (1-100) and get every
credit note on those orders, newest first -- the tablet's own requests and those
issued on the web. Orders with none are simply absent. Read-only.
"""


class CreditNoteRequestView(_OperatorView):
    """POST /api/v1/{app}/orders/credit-notes -- operator app only."""

    park_kind = IssueKind.CREDIT_NOTE

    @extend_schema(
        tags=["Operator Credit Notes"],
        summary="Ask for a credit note on a settled order",
        description=_CREDIT_NOTE_REQUEST_DESCRIPTION,
        request=envelope_request("CreditNoteRequestEnvelope", CreditNoteRequest),
        responses=envelope_responses(
            (200, "ok", "Credit note requested.", _CREDIT_NOTE_PENDING_SAMPLE),
            (200, "duplicate", "Already recorded.", _CREDIT_NOTE_PENDING_SAMPLE),
            (400, "invalid_request", "order_id is required.", {"errors": {"order_id": "is required"}}),
            *_error_rows(*_CREDIT_NOTE_REQUEST_ERRORS),
            *parking.SCHEMA_ROWS,
            *_COMMON,
        ),
    )
    def post(self, request, app):
        return self.parked(request, app)

    def perform(self, session, app, request_data, *, replay=False):
        branch, refused = station_of(session, replay=replay)
        if refused:
            return refused
        form = CreditNoteRequest(data=request_data)
        form.is_valid(raise_exception=True)
        values = form.validated_data
        money.refuse_too_precise(form)
        values["requested_at"] = timezone.make_aware(values["requested_at"], zone_for(branch.company))
        try:
            data, done = credit_notes.request_credit_note(session, values, request_data)
        except services.OrderRefused as refusal:
            return _refused(refusal)
        return (envelope("ok", "Credit note requested.", data) if done
                else envelope("duplicate", "Already recorded.", data))


class CreditNoteCancelView(_OperatorView):
    """POST /api/v1/{app}/orders/credit-notes/cancel -- operator app only."""

    park_kind = IssueKind.CREDIT_NOTE_CANCEL

    @extend_schema(
        tags=["Operator Credit Notes"],
        summary="Withdraw a credit note request still waiting",
        description=_CREDIT_NOTE_CANCEL_DESCRIPTION,
        request=envelope_request("CreditNoteCancelEnvelope", CreditNoteCancelRequest),
        responses=envelope_responses(
            (200, "ok", "Credit note request cancelled.", {**_CREDIT_NOTE_PENDING_SAMPLE, "status": "cancelled",
                                                          "decided_at": "2026-10-06T09:15:00+00:00"}),
            (200, "duplicate", "Already recorded.", {**_CREDIT_NOTE_PENDING_SAMPLE, "status": "cancelled"}),
            (400, "invalid_request", "credit_note_id is required.", {"errors": {"credit_note_id": "is required"}}),
            *_error_rows(*_CREDIT_NOTE_CANCEL_ERRORS),
            *parking.SCHEMA_ROWS,
            *_COMMON,
        ),
    )
    def post(self, request, app):
        return self.parked(request, app)

    def perform(self, session, app, request_data, *, replay=False):
        branch, refused = station_of(session, replay=replay)
        if refused:
            return refused
        form = CreditNoteCancelRequest(data=request_data)
        form.is_valid(raise_exception=True)
        values = form.validated_data
        money.refuse_too_precise(form)
        values["cancelled_at"] = timezone.make_aware(values["cancelled_at"], zone_for(branch.company))
        try:
            data, done = credit_notes.cancel_credit_note(session, values, request_data)
        except services.OrderRefused as refusal:
            return _refused(refusal)
        return (envelope("ok", "Credit note request cancelled.", data) if done
                else envelope("duplicate", "Already recorded.", data))


class CreditNoteStatusView(_OperatorView):
    """POST /api/v1/{app}/orders/credit-notes/status -- operator app only."""

    @extend_schema(
        tags=["Operator Credit Notes"],
        summary="Where credit notes on these orders stand",
        description=_CREDIT_NOTE_STATUS_DESCRIPTION,
        request=envelope_request("CreditNoteStatusEnvelope", CreditNoteStatusRequest),
        responses=envelope_responses(
            (200, "ok", "Credit notes.", {"credit_notes": [_CREDIT_NOTE_APPROVED_SAMPLE, _CREDIT_NOTE_WEB_SAMPLE]}),
            (400, "invalid_request", "send at least one order_id.",
             {"errors": {"order_ids": "send at least one order_id"}}),
            *_COMMON,
        ),
    )
    def post(self, request, app):
        branch, refused = self.station(request, app)
        if refused:
            return refused
        _, request_data = request_parts(request)
        form = CreditNoteStatusRequest(data=request_data)
        form.is_valid(raise_exception=True)
        notes = credit_notes.credit_notes_for_orders(branch.company, form.validated_data["order_ids"])
        return envelope("ok", "Credit notes.", {"credit_notes": [credit_notes.note_json(note) for note in notes]})


# -- Requests: the operator asks, a manager decides (apps/rental/requests.py) ------------

_REQUEST_PENDING_SAMPLE = {
    "used_at": None,
    "request_sync_id": "01923e2b-77aa-7b22-8c33-d4e5f6a7b8c9", "order_id": "01923e1c-0a11-7b22-8c33-d4e5f6a7b8c9",
    "order_no": "DUBPP60182000231", "kind": "discount", "status": "pending", "reason": "Regular customer",
    "requested_at": "2026-10-08 16:40:00", "discount_type": None, "discount_value": None,
    "decided_by": None, "decided_channel": None, "decided_at": None, "decision_note": "",
    "revoked_by": None, "revoked_channel": None, "revoked_at": None, "revoke_note": "",
    "applied_amount": None, "applied_at": None,
}
_REQUEST_APPROVED_SAMPLE = {
    **_REQUEST_PENDING_SAMPLE, "status": "approved", "discount_type": "percent", "discount_value": "10.00",
    "decided_by": "Sara K", "decided_channel": "manager", "decided_at": "2026-10-08 16:43:12",
}
_REPRINT_USED_SAMPLE = {
    **_REQUEST_PENDING_SAMPLE, "request_sync_id": "01923e2b-aacc-7b22-8c33-d4e5f6a7b8c9", "kind": "reprint",
    "status": "used", "reason": "Customer lost the receipt", "decided_by": "Sara K", "decided_channel": "web",
    "decided_at": "2026-10-08 18:02:00", "used_at": "2026-10-08 18:03:10",
}
_REQUEST_AMOUNT_SAMPLE = {
    **_REQUEST_APPROVED_SAMPLE, "request_sync_id": "01923e2b-88bb-7b22-8c33-d4e5f6a7b8c9",
    "order_id": "01923e1c-0b22-7b22-8c33-d4e5f6a7b8c9", "order_no": "DUBPP60182000232",
    "discount_type": "amount", "discount_value": "15.000", "decided_channel": "web", "reason": "",
}

_REQUEST_RULES = """
**Requests** -- the operator asks a manager about an order; the manager
decides on the web or in the manager app. Five kinds:

- **`discount`** -- a **running** order. It carries no amount: the bill is not
  made yet. The manager approves a **rule** -- `discount_type` `percent`
  (`discount_value` e.g. `"10.00"`) or `amount` (AED, e.g. `"15.000"`) -- or
  rejects it. The tablet applies it at settle in `manager_discount`.
- **`complimentary`** -- a **running** order, the whole bill free. Approved
  with no value. The tablet settles it in `complimentary` (net 0, any advance
  refunded).
- **`reprint`** -- a **settled** order: one more print of its **invoice**. Once
  `approved`, the tablet may print it **once** (`invoices/detail` gives it the
  invoice) and then reports it with `orders/requests/used`, which makes it
  `used`. Another reprint needs a new request. Approved or rejected, never
  revoked.
- **`order_reprint`** -- one more print of the **order receipt** printed at
  booking: on a **running or settled** order, not a cancelled one
  (`order_closed`). Same as `reprint` otherwise -- printed once (from
  `orders/detail`), then `orders/requests/used`; never revoked. A `reprint` and
  an `order_reprint` may wait on the same order at once.
- **`cancel`** -- a **running** order cancelled whole, for an operator's
  mistake (wrong vehicle, wrong booking). `reason` is **required**. Approved
  (no value), the order and its vehicles still out become `cancelled` at once
  -- the vehicles can be rented again -- other requests still waiting on it
  are `closed`, and a card discount on it is cancelled. **Final:** never
  revoked. While a cancel waits, returns and changes go on, and the order
  can still be settled: settling closes the waiting cancel (`closed`), like
  every other request still waiting, and the manager is told. Money already
  taken stays recorded; a refund may be added with `orders/payments` (`kind`
  `refund`).
  A cancel can also be made straight on the web, without a request.

A discount or complimentary approval can be **revoked** while the order runs;
the server checks the settle against the approval, and an order with one
**must** apply it (see `orders/settle`).

`status`: `pending` · `approved` · `rejected` (see `decision_note`) ·
`withdrawn` (the tablet took it back) · `closed` (still pending when the order
settled or was cancelled) · `revoked` (approved, then taken back -- see `revoke_note`) · `used`
(a reprint, printed -- `used_at`). `decided_channel` / `revoked_channel`: `web`
or `manager`. One pending or approved request per order and kind; after
rejected, withdrawn, revoked or used the order may be asked again. A manager
discount and a card discount stand together on one bill (owner, 13 Nov 2026). A
complimentary may be asked for over either; once approved it revokes them (approved)
or closes them (pending), and no discount can then be asked for
(`complimentary_approved`) until it is revoked.
Times are company time.
"""

_REQUEST_CREATE_ERRORS = (
    "order_not_synced", "sync_id_conflict", "order_closed", "order_not_settled",
    "discount_request_pending", "discount_approved", "complimentary_request_pending", "complimentary_approved",
    "reprint_request_pending", "reprint_approved", "cancel_request_pending", "cancel_approved",
)
_REQUEST_USED_ERRORS = (
    "order_not_synced", "sync_id_conflict", "unknown_request", "request_not_approved", "request_used", "invoice_void",
)
_REQUEST_WITHDRAW_ERRORS = ("order_not_synced", "sync_id_conflict", "unknown_request", "request_closed")

_REQUEST_CREATE_DESCRIPTION = _REQUEST_RULES + """
**This call** asks. `sync_id` is a UUIDv7 made on the tablet and resent
unchanged on retry -- it **becomes the request's id** (`request_sync_id`).
`order_id` is the order's sync_id; `kind` is `discount`, `complimentary` or
`reprint`; `reason` optional free text; `requested_at` the tablet's time. Any
tablet at the order's station may ask. A discount or complimentary on a settled
or cancelled order is `order_closed`; a reprint of an order not settled is
`order_not_settled`.
""" + _error_table(*_REQUEST_CREATE_ERRORS)

_REQUEST_USED_DESCRIPTION = _REQUEST_RULES + """
**This call** reports that the document was printed under an approved
**`reprint`** (the invoice) or **`order_reprint`** (the order receipt): the
request becomes `used` and the approval is spent. `sync_id` is this call's
own UUIDv7; `request_sync_id` the reprint request's; `used_at` the tablet's
time. Before approval it is `request_not_approved`; a second report is
`request_used`. Any tablet at the order's station may report.
""" + _error_table(*_REQUEST_USED_ERRORS)

_REQUEST_WITHDRAW_DESCRIPTION = _REQUEST_RULES + """
**This call** takes back a request still `pending`. `sync_id` is this call's own
UUIDv7; `request_sync_id` the request's. Withdrawing one already withdrawn
answers the same; a decided or closed one is `request_closed`. Any tablet at the
order's station may withdraw.
""" + _error_table(*_REQUEST_WITHDRAW_ERRORS)

_REQUEST_STATUS_DESCRIPTION = _REQUEST_RULES + """
**This call** reads where they stand: send the `order_ids` (1-100) and get every
request on those orders, newest first, with the approved rule and who decided
where. Orders with none are simply absent. Read-only.
"""


class OrderRequestView(_OperatorView):
    """POST /api/v1/{app}/orders/requests -- operator app only."""

    park_kind = IssueKind.REQUEST

    @extend_schema(
        tags=["Operator Requests"],
        summary="Ask a manager: a discount, a complimentary or a reprint",
        description=_REQUEST_CREATE_DESCRIPTION,
        request=envelope_request("OrderRequestEnvelope", OrderRequestCreateRequest),
        responses=envelope_responses(
            (200, "ok", "Request sent.", _REQUEST_PENDING_SAMPLE),
            (200, "duplicate", "Already recorded.", _REQUEST_PENDING_SAMPLE),
            (400, "invalid_request", "kind must be one of: discount, complimentary, reprint, order_reprint, "
                                     "cancel.",
             {"errors": {"kind": "must be one of: discount, complimentary, reprint, order_reprint, cancel"}}),
            (400, "invalid_request", "reason is required for a cancel.",
             {"errors": {"reason": "is required for a cancel"}}, "invalid_request (cancel without a reason)"),
            *_error_rows(*_REQUEST_CREATE_ERRORS),
            *parking.SCHEMA_ROWS,
            *_COMMON,
        ),
    )
    def post(self, request, app):
        return self.parked(request, app)

    def perform(self, session, app, request_data, *, replay=False):
        branch, refused = station_of(session, replay=replay)
        if refused:
            return refused
        form = OrderRequestCreateRequest(data=request_data)
        form.is_valid(raise_exception=True)
        values = form.validated_data
        money.refuse_too_precise(form)
        values["requested_at"] = timezone.make_aware(values["requested_at"], zone_for(branch.company))
        try:
            data, done = order_requests.create_request(session, values, request_data)
        except services.OrderRefused as refusal:
            return _refused(refusal)
        return envelope("ok", "Request sent.", data) if done else envelope("duplicate", "Already recorded.", data)


class OrderRequestWithdrawView(_OperatorView):
    """POST /api/v1/{app}/orders/requests/withdraw -- operator app only."""

    park_kind = IssueKind.REQUEST_WITHDRAW

    @extend_schema(
        tags=["Operator Requests"],
        summary="Take back a request still waiting",
        description=_REQUEST_WITHDRAW_DESCRIPTION,
        request=envelope_request("OrderRequestWithdrawEnvelope", OrderRequestWithdrawRequest),
        responses=envelope_responses(
            (200, "ok", "Request withdrawn.", {**_REQUEST_PENDING_SAMPLE, "status": "withdrawn"}),
            (200, "duplicate", "Already recorded.", {**_REQUEST_PENDING_SAMPLE, "status": "withdrawn"}),
            (400, "invalid_request", "request_sync_id is required.",
             {"errors": {"request_sync_id": "is required"}}),
            *_error_rows(*_REQUEST_WITHDRAW_ERRORS),
            *parking.SCHEMA_ROWS,
            *_COMMON,
        ),
    )
    def post(self, request, app):
        return self.parked(request, app)

    def perform(self, session, app, request_data, *, replay=False):
        branch, refused = station_of(session, replay=replay)
        if refused:
            return refused
        form = OrderRequestWithdrawRequest(data=request_data)
        form.is_valid(raise_exception=True)
        values = form.validated_data
        money.refuse_too_precise(form)
        values["withdrawn_at"] = timezone.make_aware(values["withdrawn_at"], zone_for(branch.company))
        try:
            data, done = order_requests.withdraw(session, values, request_data)
        except services.OrderRefused as refusal:
            return _refused(refusal)
        return (envelope("ok", "Request withdrawn.", data) if done
                else envelope("duplicate", "Already recorded.", data))


class OrderRequestUsedView(_OperatorView):
    """POST /api/v1/{app}/orders/requests/used -- operator app only."""

    park_kind = IssueKind.REQUEST_USED

    @extend_schema(
        tags=["Operator Requests"],
        summary="Report an approved reprint printed",
        description=_REQUEST_USED_DESCRIPTION,
        request=envelope_request("OrderRequestUsedEnvelope", OrderRequestUsedRequest),
        responses=envelope_responses(
            (200, "ok", "Reprint recorded.", _REPRINT_USED_SAMPLE),
            (200, "duplicate", "Already recorded.", _REPRINT_USED_SAMPLE),
            (400, "invalid_request", "request_sync_id is required.",
             {"errors": {"request_sync_id": "is required"}}),
            *_error_rows(*_REQUEST_USED_ERRORS),
            *parking.SCHEMA_ROWS,
            *_COMMON,
        ),
    )
    def post(self, request, app):
        return self.parked(request, app)

    def perform(self, session, app, request_data, *, replay=False):
        branch, refused = station_of(session, replay=replay)
        if refused:
            return refused
        form = OrderRequestUsedRequest(data=request_data)
        form.is_valid(raise_exception=True)
        values = form.validated_data
        money.refuse_too_precise(form)
        values["used_at"] = timezone.make_aware(values["used_at"], zone_for(branch.company))
        try:
            data, done = order_requests.mark_used(session, values, request_data)
        except services.OrderRefused as refusal:
            return _refused(refusal)
        return (envelope("ok", "Reprint recorded.", data) if done
                else envelope("duplicate", "Already recorded.", data))


_REQUEST_LIST_DESCRIPTION = """
Everything **sent for a manager's decision** from this station, in **one
list** -- for the operator app's Requests screen. Newest first (by
`requested_at`), 50 a page. **Listing only:** to follow one request, call its
own status API (below).

### What is listed

| `kind` | What it is | Its own status call |
|---|---|---|
| `discount` | A discount asked on a running order | `orders/requests/status` |
| `complimentary` | The whole running order free | `orders/requests/status` |
| `reprint` | One more print of a settled order's bill | `orders/requests/status` |
| `credit_note` | A credit note asked on a settled order | `orders/credit-notes/status` |
| `card_discount` | A card discount that needed approval | `card-discounts/approval/status` |

Not listed: a credit note issued straight from the web, and a card discount
that needed no approval -- neither was sent for a decision.

### `request_data` -- every field optional (`{}` lists the whole station)

| Field | Type | Meaning |
|---|---|---|
| `mine` | true / false | `true`: only what **this tablet** sent. Default: every tablet at this station. |
| `pending` | true / false | `true`: only those still waiting for a decision. |
| `kind` | one of the five above | Only that kind. |
| `from_date`, `to_date` | `YYYY-MM-DD` | When they were asked, company time, both days included; either may be left out. |
| `page` | whole number, from 1 | 50 a page; `pages` and `total` in the reply. |

All filters apply to every kind together, and paging runs across them -- one
list, not three.

### Each row

Every row has the **same fields**, whatever its kind:

- `request_sync_id` -- the id its status call takes: the request's sync_id,
  the credit note's id (`credit_note_id`), or the card discount's sync_id.
- `order_id`, `order_no`, `customer_name`, `kind`, `status`, `reason`,
  `requested_at`.
- `order_details` -- right after `order_no`: **the whole order**, exactly as
  `orders/detail` returns it but without `next_order_number` (that is this
  tablet's receipt counter, not the order's). Its status and display status,
  customer, times, the bill once settled (`subtotal`, `discount`, VAT,
  `net_amount`, `invoice`, rating), money taken (`paid_amount`, `balance_due`),
  every vehicle line -- replaced and removed ones too -- with its fare
  details, and every payment. On every row, whatever its kind. Money uses the
  company's decimals.
- `decided_by`, `decided_channel` (`web` / `manager`), `decided_at`,
  `decision_note` (a credit note's decision remark, a card discount's remarks).
- Order-request fields -- `discount_type`, `discount_value`, `revoked_*`,
  `applied_*`, `used_at` -- are empty (`null` / `""`) for `credit_note` and
  `card_discount`.
- `details` -- what is a kind's own:

| `kind` | `details` |
|---|---|
| `discount`, `complimentary`, `reprint` | `null` |
| `credit_note` | `credit_note_no`, `net_amount` -- both `null` until approved |
| `card_discount` | `card_type`, `card_grade`, `card_number`, `discount_percent`, `bill_amount`, `discount_amount`, `net_amount` |

### `status`, by kind

| `kind` | Values |
|---|---|
| `discount`, `complimentary`, `reprint` | `pending`, `approved`, `rejected`, `withdrawn`, `closed`, `revoked`, `used` |
| `credit_note` | `pending`, `approved`, `rejected`, `cancelled` |
| `card_discount` | `pending`, `approved`, `rejected`, `cancelled`, `redeemed` |

`card_discount` rows match this tablet for `mine` by its installation id: after
a reinstall, the card discounts it sent before no longer count as its own.

Read-only.
"""


def with_order_details(row, details):
    """`row` with `order_details` placed right after `order_no`; nothing else moves."""
    out = {}
    for key, value in row.items():
        out[key] = value
        if key == "order_no":
            out["order_details"] = details
    return out


# The orders/detail sample without the tablet's receipt counter: what
# `order_details` carries in a request-list row.
_ORDER_DETAILS_SAMPLE = {k: v for k, v in _ORDER_SAMPLE.items() if k != "next_order_number"}

_LIST_OTHER = {
    "discount_type": None, "discount_value": None, "revoked_by": None, "revoked_channel": None,
    "revoked_at": None, "revoke_note": "", "applied_amount": None, "applied_at": None, "used_at": None,
    "customer_name": "Ahmed Al Mansoori",
}
_LIST_CREDIT_NOTE_SAMPLE = {
    "request_sync_id": "01a1013d-fa97-7179-93ae-3ae25842f1ce", "order_id": "01923e1c-0a11-7b22-8c33-d4e5f6a7b8c9",
    "order_no": "ADC1019000231", "kind": "credit_note", "status": "approved",
    "reason": "Chain broke after 10 minutes", "requested_at": "2026-10-06 10:00:00",
    "decided_by": "Sara K", "decided_channel": "manager", "decided_at": "2026-10-06 10:20:00",
    "decision_note": "Half refunded", **_LIST_OTHER,
    "details": {"credit_note_no": "ADC1019000231CN", "net_amount": "55.000"},
}
_LIST_CARD_DISCOUNT_SAMPLE = {
    "request_sync_id": "01a1013d-fa97-7179-93ae-3ae25842f1cf", "order_id": "01923e1c-0a11-7b22-8c33-d4e5f6a7b8c9",
    "order_no": "ADC1019000231", "kind": "card_discount", "status": "pending", "reason": "",
    "requested_at": "2026-10-02 16:50:00", "decided_by": None, "decided_channel": None, "decided_at": None,
    "decision_note": "", **_LIST_OTHER,
    "details": {"card_type": "Esaad", "card_grade": "Gold", "card_number": "ES-448812",
                "discount_percent": "20.00", "window_from_time": "18:00", "window_to_time": "20:00",
                "bill_amount": "100.000", "discount_amount": "20.000", "net_amount": "80.000"},
}


class OrderRequestListView(_OperatorView):
    """POST /api/v1/{app}/orders/requests/list -- operator app only."""

    @extend_schema(
        tags=["Operator Requests"],
        summary="This station's requests of every kind, newest first",
        description=_REQUEST_LIST_DESCRIPTION,
        request=envelope_request("OrderRequestListEnvelope", OperatorRequestListRequest,
                                 request_data_required=False),
        examples=[
            OpenApiExample("the whole station", request_only=True, value={"credentials": {}, "request_data": {}}),
            OpenApiExample("this tablet's, still waiting", request_only=True,
                           value={"credentials": {}, "request_data": {"mine": True, "pending": True}}),
            OpenApiExample("credit notes only, one day", request_only=True, value={"credentials": {}, "request_data": {
                "kind": "credit_note", "from_date": "2026-10-06", "to_date": "2026-10-06"}}),
            OpenApiExample("card discounts, page 2", request_only=True,
                           value={"credentials": {}, "request_data": {"kind": "card_discount", "page": 2}}),
        ],
        responses=envelope_responses(
            (200, "ok", "Requests.", {"requests": [
                with_order_details(row, _ORDER_DETAILS_SAMPLE) for row in (
                    {**_REQUEST_PENDING_SAMPLE, "customer_name": "Ahmed Al Mansoori", "details": None},
                    _LIST_CREDIT_NOTE_SAMPLE, _LIST_CARD_DISCOUNT_SAMPLE)
            ], "page": 1, "pages": 1, "total": 3}),
            (400, "invalid_request", "kind must be one of: discount, complimentary, reprint, order_reprint, "
                                     "cancel, credit_note, card_discount.",
             {"errors": {"kind": "must be one of: discount, complimentary, reprint, order_reprint, cancel, "
                                 "credit_note, card_discount"}}),
            *_COMMON,
        ),
    )
    def post(self, request, app):
        branch, refused = self.station(request, app)
        if refused:
            return refused
        _, request_data = request_parts(request)
        form = OperatorRequestListRequest(data=request_data)
        form.is_valid(raise_exception=True)
        values = form.validated_data
        money.refuse_too_precise(form)
        rows, page = order_requests.station_list(
            branch, pending_only=values["pending"], kind=values.get("kind") or None,
            from_date=values.get("from_date"), to_date=values.get("to_date"), page=values["page"],
            device=request.auth.device if values["mine"] else None)
        # The whole order beside each row (owner, 3 Nov 2026), loaded for the page at once.
        details = order_details_for([row["order_id"] for row in rows], zone_for(branch.company))
        rows = [with_order_details(row, details.get(row["order_id"])) for row in rows]
        return envelope("ok", "Requests.", {"requests": rows, "page": page.number,
                                             "pages": page.paginator.num_pages, "total": page.paginator.count})


class OrderRequestStatusView(_OperatorView):
    """POST /api/v1/{app}/orders/requests/status -- operator app only."""

    @extend_schema(
        tags=["Operator Requests"],
        summary="Where requests on these orders stand",
        description=_REQUEST_STATUS_DESCRIPTION,
        request=envelope_request("OrderRequestStatusEnvelope", OrderRequestStatusRequest),
        responses=envelope_responses(
            (200, "ok", "Requests.", {"requests": [_REQUEST_APPROVED_SAMPLE, _REQUEST_AMOUNT_SAMPLE]}),
            (400, "invalid_request", "send at least one order_id.",
             {"errors": {"order_ids": "send at least one order_id"}}),
            *_COMMON,
        ),
    )
    def post(self, request, app):
        branch, refused = self.station(request, app)
        if refused:
            return refused
        _, request_data = request_parts(request)
        form = OrderRequestStatusRequest(data=request_data)
        form.is_valid(raise_exception=True)
        zone = zone_for(branch.company)
        rows = order_requests.requests_for_orders(branch.company, form.validated_data["order_ids"])
        return envelope("ok", "Requests.", {"requests": [order_requests.request_json(r, zone) for r in rows]})


# -- Manager app --------------------------------------------------------------------


_MANAGER_SAMPLE = {
    **_REQUEST_PENDING_SAMPLE, "branch_id": 3, "station": "Creek Park 1", "requested_by": "Rashed K",
    "order": {
        "order_no": "DUBPP60182000231", "transaction_no": "DUBPP-A-12", "status": "active",
        "order_status": "partially_received", "order_status_label": "Partially Received",
        "customer_name": "Ahmed Al Mansoori",
        "customer_mobile": "971501234567", "booked_at": "2026-10-08 16:00:00", "advance_paid": "100.000",
        "net_amount": None,
        # The money (owner, 28 Oct 2026): before settle there is no bill --
        # tax_amount, bill_amount, closed_by and closed_at are null. opened_by /
        # opened_at: who booked it and when (owner, 13 Nov 2026), always set.
        "fare_amount": "80.000", "deposit_amount": "100.000", "amount_received": "100.000",
        "amount_refunded": "0.000", "tax_percentage": "5.00", "tax_amount": None, "discount_amount": None,
        "card_discount_amount": None, "manager_discount_amount": None, "bill_amount": None,
        "closed_by": None, "closed_at": None, "opened_by": "Asha Nair", "opened_at": "2026-10-08 16:00:00",
        "vehicles": [
            {"vehicle": "MO 41", "identifier": "VB1241", "vehicle_type": "Monaco", "status": "active",
             "start_time": "2026-10-08 16:00:00", "expected_end_time": "2026-10-08 17:00:00",
             "end_time": None, "minutes_run": 40,
             "base_fare": "50.000", "overtime_amount": None, "total_amount": None},
            {"vehicle": "MO 42", "identifier": "VB1242", "vehicle_type": "Monaco", "status": "returned",
             "start_time": "2026-10-08 16:00:00", "expected_end_time": "2026-10-08 16:30:00",
             "end_time": "2026-10-08 16:31:00", "minutes_run": 31,
             "base_fare": "30.000", "overtime_amount": "0.000", "total_amount": "30.000"},
        ],
    },
}
_MANAGER_DECIDED = {
    "decided_by": "Sara K", "decided_channel": "manager", "decided_at": "2026-10-08 16:43:12",
}

_MANAGER_COMMON = (
    (401, "not_authenticated", "Sign in first.", {}),
    (403, "wrong_channel", "Not allowed on this app.", {}),
    SERVER_ERROR,
)

_MANAGER_RULES = _REQUEST_RULES + """
**Manager app.** Requests from **every station** of your company. Any signed-in
manager may list and decide -- the manager-app login is the permission. The
decision is recorded against you, with `decided_channel` / `revoked_channel`
`manager`. A request already decided -- here or on the web -- answers
`request_decided`.
"""

_MANAGER_OTHER = {
    "discount_type": None, "discount_value": None, "revoked_by": None, "revoked_channel": None,
    "revoked_at": None, "revoke_note": "", "applied_amount": None, "applied_at": None, "used_at": None,
    "branch_id": 3, "station": "Abu Dhabi Corniche 1", "requested_by": "Rashed",
}
_MANAGER_CREDIT_NOTE_ROW = {
    **_MANAGER_OTHER, "request_sync_id": "01a1013d-fa97-7179-93ae-3ae25842f1ce",
    "order_id": "01923e1c-0a11-7b22-8c33-d4e5f6a7b8c9", "order_no": "DUBPP60182000231", "kind": "credit_note",
    "status": "pending", "reason": "Chain broke after 10 minutes", "requested_at": "2026-10-08 17:05:00",
    "decided_by": None, "decided_channel": None, "decided_at": None, "decision_note": "",
    "order": {**_MANAGER_SAMPLE["order"], "status": "completed", "net_amount": "110.000",
              "fare_amount": "110.000", "tax_amount": "5.240", "discount_amount": "0.000",
              "bill_amount": "110.000", "closed_by": "Rashed K",
              "closed_at": "2026-10-08 17:15:00"},
    "details": {"credit_note_no": None, "invoice_no": "DUBPP60182000231", "invoice_net_amount": "110.000",
                "net_amount": None, "tax_amount": None},
}
_MANAGER_CARD_ROW = {
    **_MANAGER_OTHER, "request_sync_id": "01a1013d-fa97-7179-93ae-3ae25842f1cf",
    "order_id": "01923e1c-0a11-7b22-8c33-d4e5f6a7b8c9", "order_no": "DUBPP60182000231",
    "kind": "card_discount", "status": "pending", "reason": "", "requested_at": "2026-10-08 16:50:00",
    "decided_by": None, "decided_channel": None, "decided_at": None, "decision_note": "",
    "order": _MANAGER_SAMPLE["order"],
    "details": {"card_type": "Esaad", "card_grade": "Gold", "card_number": "ES-448812",
                "card_photo": None, "card_photo_id": "01a14a3c-77d2-7f1e-9a10-3f7c2b9d4e51",
                "card_photo_url": "/api/v1/manager/photos/01a14a3c-77d2-7f1e-9a10-3f7c2b9d4e51?size=display",
                "card_photo_thumb_url": "/api/v1/manager/photos/01a14a3c-77d2-7f1e-9a10-3f7c2b9d4e51?size=thumb",
                "discount_percent": "20.00", "window_from_time": "18:00", "window_to_time": "20:00",
                "fare_basis": "base", "bill_amount": "100.000", "discount_amount": "20.000",
                "net_amount": "80.000"},
}

_MANAGER_LIST_DESCRIPTION = _MANAGER_RULES + """
**This call** lists **everything waiting for a manager, in one list** --
newest first, 50 a page (`page`, from 1), sorted and paged together:

| `kind` | What | Decide it with |
|---|---|---|
| `discount`, `complimentary`, `reprint`, `order_reprint`, `cancel` | order requests | `requests/approve` / `reject` (`revoke` for discount, complimentary) |
| `credit_note` | a tablet's credit-note request | `credit-notes/approve` (with `net_amount`) / `reject` |
| `card_discount` | a card discount that needs approval | `card-discounts/claims/approve` / `reject` |
| `service` | a vehicle or station asset reported for service | `service-requests/approve` / `reject` |

`request_sync_id` is the id that kind's call takes (`credit_note_id`,
`claim_id` for credit notes and card discounts). Listing only -- nothing is
decided here.

A **`service`** row has no order (`order`, `order_id`, `order_no` are `null`);
`reason` is the reported issue and `details` carries the request:
`request_no` (SRV-<station code>-00001), `target` (`vehicle` / `asset`) with the
vehicle's or asset's id and name, `issue`, `photo_url` / `photo_thumb_url`
(`null` when no photo was sent), and once back in service `completed_by` /
`completed_at` / `completion_note`. Its `status`: `pending`, `approved` (under
maintenance), `rejected`, `completed` (back in service, on the web).

Filters, all optional, for every kind together: `"pending": true` for only
those waiting, `kind` for one kind, `state_id` for one state's stations,
`branch_id` for one station (with `state_id`, it must be in that state, else
the list is empty), and `from_date` / `to_date` (`YYYY-MM-DD`, company time,
both days included, either may be left out) for when they were asked.

Each row carries the order: customer, advance paid so far, and every vehicle
out or back with the minutes run so far (`minutes_run`; for one still out, up
to now) -- plus `details`, `null` for an order request (an invoice `reprint` carries its
`invoice_no`, `invoice_net_amount` and `invoice_void` -- true once its invoice was cancelled, the amount then null) and, for the others:
a credit note's `credit_note_no`, `invoice_no`, `invoice_net_amount`, issued
`net_amount` / `tax_amount`; a card discount's card type, grade, number,
**the card photo** (`card_photo_thumb_url` / `card_photo_url`, paths on this
server that need the access token; older requests only `card_photo`, a plain
link), %, fare basis and the
bill / discount / net amounts. Order-request-only fields (`discount_*`,
`revoked_*`, `applied_*`, `used_at`) are empty for those two kinds. `status` is
each kind's own (a credit note can be `cancelled`, a card discount `redeemed`).

**The order's money** (every kind with an order): `transaction_no`,
`fare_amount` (running total -- returned vehicles' totals plus the base fare of
those still out; once settled, the bill's subtotal), `deposit_amount` (the
advance taken at booking), `amount_received`, `amount_refunded`,
`tax_percentage` (the vehicle type's VAT % until settle, then the bill's),
and -- **only once settled** -- `tax_amount`, `bill_amount` (the bill's net),
`closed_by` (who settled) and `closed_at`; before settle these four are `null`
(a discount, complimentary or receipt-reprint request is on a running order).
Each vehicle also has `base_fare`, and `overtime_amount` / `total_amount` once
back.
"""

_MANAGER_APPROVE_DESCRIPTION = _MANAGER_RULES + """
**This call** approves a pending request. A **discount** takes its rule:
`discount_type` `percent` (`discount_value` above 0, at most 100, 2 decimals)
or `amount` (AED above 0, 3 decimals). A **complimentary** or a **reprint**
takes none -- leave both out. `note` optional.
"""

_MANAGER_REJECT_DESCRIPTION = _MANAGER_RULES + """
**This call** rejects a pending request. `note` optional -- the tablet sees it
as `decision_note`.
"""

_MANAGER_REVOKE_DESCRIPTION = _MANAGER_RULES + """
**This call** takes back an **approved** discount or complimentary while its
order still runs (`request_not_approved`, `order_closed`); a reprint is never
revoked (`request_not_revocable`). The tablet sees `revoked`; the settle then
refuses it. `note` optional (`revoke_note`).
"""


class _ManagerView(APIView):
    """Manager app only; scoped to the companies the user may see. Any
    signed-in manager may list and decide -- the manager-app login is the
    permission, as for the reports (owner, 9 Oct 2026). The web screen keeps
    its page rights."""

    authentication_classes = [AppJWTAuthentication]
    permission_classes = [IsAuthenticated]

    def refusal(self, request, app):
        return manager_only(request, app)

    def company_ids(self, request):
        return list(companies_for(request.user).values_list("id", flat=True))

    def decide(self, request, app, form_class, act, message):
        refused = self.refusal(request, app)
        if refused:
            return refused
        _, request_data = request_parts(request)
        form = form_class(data=request_data)
        form.is_valid(raise_exception=True)
        try:
            req = act(form.validated_data, self.company_ids(request))
        except order_requests.RequestRefused as refusal:
            return envelope(refusal.code, refusal.message, http_status=refusal.status)
        row = order_requests.manager_row(req.pk)
        return envelope("ok", message, order_requests.manager_json(row, zone_for(row.company), timezone.now()))


_DECISION_ERRORS = (
    (400, "invalid_request", "request_sync_id is required.", {"errors": {"request_sync_id": "is required"}}),
    (404, "unknown_request", "No request with that id.", {}),
    (409, "request_decided", "This request is already approved.", {}),
)
_ORDER_CLOSED = (409, "order_closed", "This order is already completed or cancelled.", {})


class ManagerRequestListView(_ManagerView):
    """POST /api/v1/{app}/requests/list -- manager app only."""


    @extend_schema(
        tags=["Manager Requests"],
        summary="Requests from every station, newest first",
        description=_MANAGER_LIST_DESCRIPTION,
        request=envelope_request("ManagerRequestListEnvelope", ManagerRequestListRequest),
        responses=envelope_responses(
            (200, "ok", "Requests.", {"requests": [
                {**_MANAGER_SAMPLE, "details": None}, _MANAGER_CREDIT_NOTE_ROW, _MANAGER_CARD_ROW,
            ], "page": 1, "pages": 1, "total": 3}),
            (400, "invalid_request", "page must be 1 or more.", {"errors": {"page": "must be 1 or more"}}),
            *_MANAGER_COMMON,
        ),
    )
    def post(self, request, app):
        refused = self.refusal(request, app)
        if refused:
            return refused
        _, request_data = request_parts(request)
        form = ManagerRequestListRequest(data=request_data)
        form.is_valid(raise_exception=True)
        values = form.validated_data
        money.refuse_too_precise(form)
        rows, page = order_requests.manager_list(
            self.company_ids(request), pending_only=values["pending"], kind=values.get("kind") or None,
            state_id=values.get("state_id"), branch_id=values.get("branch_id"),
            from_date=values.get("from_date"), to_date=values.get("to_date"),
            zone=zone_for(getattr(request.user, "company", None)), page=values["page"],
        )
        return envelope("ok", "Requests.", {"requests": rows, "page": page.number,
                                             "pages": page.paginator.num_pages, "total": page.paginator.count})


class ManagerRequestApproveView(_ManagerView):
    """POST /api/v1/{app}/requests/approve -- manager app only."""

    @extend_schema(
        tags=["Manager Requests"],
        summary="Approve a discount request as a % or an AED amount",
        description=_MANAGER_APPROVE_DESCRIPTION,
        request=envelope_request("ManagerRequestApproveEnvelope", ManagerRequestApproveRequest),
        responses=envelope_responses(
            (200, "ok", "Request approved.", {**_MANAGER_SAMPLE, **_MANAGER_DECIDED, "status": "approved",
                                               "discount_type": "percent", "discount_value": "10.00"}),
            *_DECISION_ERRORS, _ORDER_CLOSED, *_MANAGER_COMMON,
        ),
    )
    def post(self, request, app):
        return self.decide(request, app, ManagerRequestApproveRequest, lambda v, companies: order_requests.approve(
            request.user, v["request_sync_id"], companies, DecisionChannel.MANAGER,
            v.get("discount_type"), v.get("discount_value"), v.get("note") or ""), "Request approved.")


class ManagerRequestRejectView(_ManagerView):
    """POST /api/v1/{app}/requests/reject -- manager app only."""

    @extend_schema(
        tags=["Manager Requests"],
        summary="Reject a request",
        description=_MANAGER_REJECT_DESCRIPTION,
        request=envelope_request("ManagerRequestRejectEnvelope", ManagerRequestDecisionRequest),
        responses=envelope_responses(
            (200, "ok", "Request rejected.", {**_MANAGER_SAMPLE, **_MANAGER_DECIDED, "status": "rejected"}),
            *_DECISION_ERRORS, *_MANAGER_COMMON,
        ),
    )
    def post(self, request, app):
        return self.decide(request, app, ManagerRequestDecisionRequest, lambda v, companies: order_requests.reject(
            request.user, v["request_sync_id"], companies, DecisionChannel.MANAGER, v.get("note") or ""),
            "Request rejected.")


class ManagerRequestRevokeView(_ManagerView):
    """POST /api/v1/{app}/requests/revoke -- manager app only."""

    @extend_schema(
        tags=["Manager Requests"],
        summary="Revoke an approved request while the order runs",
        description=_MANAGER_REVOKE_DESCRIPTION,
        request=envelope_request("ManagerRequestRevokeEnvelope", ManagerRequestDecisionRequest),
        responses=envelope_responses(
            (200, "ok", "Approval revoked.", {
                **_MANAGER_SAMPLE, **_MANAGER_DECIDED, "status": "revoked", "discount_type": "percent",
                "discount_value": "10.00", "revoked_by": "Sara K", "revoked_channel": "manager",
                "revoked_at": "2026-10-08 16:50:00"}),
            (400, "invalid_request", "request_sync_id is required.",
             {"errors": {"request_sync_id": "is required"}}),
            (404, "unknown_request", "No request with that id.", {}),
            (409, "request_not_approved", "Only an approved request can be revoked.", {}),
            (409, "request_not_revocable", "A reprint is approved or rejected, not revoked.", {}),
            _ORDER_CLOSED, *_MANAGER_COMMON,
        ),
    )
    def post(self, request, app):
        return self.decide(request, app, ManagerRequestDecisionRequest, lambda v, companies: order_requests.revoke(
            request.user, v["request_sync_id"], companies, DecisionChannel.MANAGER, v.get("note") or ""),
            "Approval revoked.")
