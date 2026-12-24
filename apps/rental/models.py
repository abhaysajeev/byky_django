"""Rental Management: the customer master.

Built from the client-approved wireframe (byky-main's
apps/byky_rms/templates/rms_customer_details_registration.html, Screen4_1 in
apps/byky_rms/views.py -- FSD 4.1, "row 57" redesign) and grounded against
the legacy DMSCustomer table (525,442 rows -- a live, heavily-used master;
analysis/_raw/columns.json).

Only the wireframe's own field set is carried forward. DMSCustomer also has
CustomerTypeID, CustomerCategoryID, LocationID/StateID, the Region/Cluster/
Block/UnitNo/Landmark sub-address columns, CurrentRating/RatingRemarks and
DiscountCard -- none of them appear in the client-approved redesign, so none
are modelled here. Not silently dropped: they're a real gap against the old
system for whoever designs FSD 4.1 properly, not invented back in from an
unrelated legacy table.

Blacklisting (FSD 4.3, a separate screen in the wireframe) is not built as
its own module yet -- is_blocked/block_reason are kept directly on Customer
instead (matching legacy DMSCustomer.IsBlock), so this one screen's CRUD is
self-contained; a dedicated sanction/penalty history screen is future work,
the same gap crew.EmployeeBlockLog fills for staff.
"""

import re

from django.db import models
from django.db.models import Case, F, Max, Q, Value, When
from django.db.models.functions import Cast, Substr

from core.models import ApprovalMixin, TimeStampedModel


def full_number(country_code, mobile_no):
    """The phone as one string of digits: country code, then number, with the
    `+` and any spaces or dashes dropped -- `+971`, `50 123-4567` ->
    `971501234567`. A customer's identity (Customer.mobile_full); the apps
    send the same string as `full_number`. One implementation for the model,
    the web form and the API."""
    return re.sub(r"\D", "", country_code or "") + re.sub(r"\D", "", mobile_no or "")


class Gender(models.TextChoices):
    MALE = "male", "Male"
    FEMALE = "female", "Female"
    OTHERS = "others", "Others"


class IdType(models.TextChoices):
    EMIRATES_ID = "emirates_id", "Emirates ID"
    PASSPORT = "passport", "Passport"
    DRIVING_LICENSE = "driving_license", "Driving License"
    OTHERS = "others", "Others"


class Customer(ApprovalMixin, TimeStampedModel):
    company = models.ForeignKey("company.Company", on_delete=models.PROTECT, related_name="customers")
    # Server-generated on create (services.next_customer_code) -- the
    # wireframe's own Add form has no Customer Code field, only its list
    # column does.
    customer_code = models.CharField("Customer Code", max_length=20)

    first_name = models.CharField("First Name", max_length=100)
    last_name = models.CharField("Last Name", max_length=100, blank=True)
    gender = models.CharField(max_length=10, choices=Gender.choices, blank=True)
    date_of_birth = models.DateField(null=True, blank=True)
    # Text, not a master -- same call as Employee.nationality
    # (apps/crew/models.py): nobody has asked to filter or report by
    # nationality, and a lookup table nobody maintains goes stale.
    nationality = models.CharField(max_length=100, blank=True)

    id_type = models.CharField("ID Type", max_length=20, choices=IdType.choices, blank=True)
    # Not mandatory: a walk-in customer can be registered before their
    # document is captured.
    id_no = models.CharField("Document No", max_length=100, blank=True)
    # No drawer UI yet -- the shared drawer/CRUD plumbing has no working
    # file-upload path anywhere in the project (crew.Employee.photo is the
    # same kind of stub). Kept on the model for when that lands.
    id_document = models.FileField("Document Upload", upload_to="customers/", blank=True)

    # Dial code kept as free text, same reasoning as nationality -- a small
    # fixed list would need maintaining and the wireframe itself just types it.
    mobile_country_code = models.CharField("Country Code", max_length=10)
    mobile_no = models.CharField("Phone No", max_length=20)
    # Set by save() from the two fields above, never typed: the digits of
    # both, which is what makes a phone unique -- the same local number under
    # two country codes is two people.
    mobile_full = models.CharField("Full Number", max_length=30, editable=False)
    email = models.EmailField(blank=True)
    address = models.TextField(blank=True)
    remarks = models.TextField(blank=True)

    # Distinct from is_active (ApprovalMixin): is_active is the record,
    # is_blocked is the person -- same split as crew.Employee.is_blocked.
    is_blocked = models.BooleanField(default=False)
    block_reason = models.CharField(max_length=255, blank=True)
    # When and by whom the current block was set (services.stamp_block); empty
    # while not blocked, and for customers blocked before 13 Oct 2026.
    blocked_at = models.DateTimeField(null=True, blank=True)
    blocked_by = models.ForeignKey("core.User", null=True, blank=True, on_delete=models.PROTECT,
                                   related_name="+")

    # The customer's latest star rating, 1.0-5.0 (owner, 19 Oct 2026): the one
    # the operator entered at the most recent settle that carried a rating
    # (Invoice.star_rating). star_rating_at is that settle's time, so a parked
    # settle arriving late never replaces a newer rating. Empty until rated.
    star_rating = models.DecimalField(max_digits=2, decimal_places=1, null=True, blank=True)
    star_rating_at = models.DateTimeField(null=True, blank=True)

    # The app's own UUIDv7 for a customer it created (customers/create), resent
    # unchanged on retry so an offline create is stored once. Sync checks
    # only -- the integer id stays the key. Empty for customers made on the
    # web; empty values never collide with each other.
    sync_id = models.UUIDField(null=True, blank=True, unique=True, editable=False)

    class Meta:
        db_table = "customer"
        ordering = ["customer_code"]
        constraints = [
            models.UniqueConstraint(
                fields=["company", "customer_code"], name="uniq_customer_code_per_company",
                violation_error_message="A customer with this code already exists.",
            ),
            # Global, not per-company: one phone is one person whichever
            # company registered them. Its index is also what the device
            # lookup (apps/rental/api.py) finds a customer by.
            models.UniqueConstraint(
                fields=["mobile_full"], name="uniq_customer_mobile_full",
                violation_error_message="A customer with this phone number already exists.",
            ),
            models.CheckConstraint(
                condition=models.Q(star_rating__isnull=True) | models.Q(star_rating__gte=1, star_rating__lte=5),
                name="customer_star_rating_1_to_5",
            ),
        ]
        indexes = [models.Index(fields=["company"])]

    def __str__(self):
        return self.full_name

    def save(self, *args, **kwargs):
        self.mobile_full = full_number(self.mobile_country_code, self.mobile_no)
        update_fields = kwargs.get("update_fields")
        if update_fields is not None and {"mobile_country_code", "mobile_no"} & set(update_fields):
            kwargs["update_fields"] = {*update_fields, "mobile_full"}
        super().save(*args, **kwargs)

    @property
    def full_name(self):
        return " ".join(part for part in (self.first_name, self.last_name) if part)


CUSTOMER_CODE_RE = r"^CU[0-9]+$"


def highest_code_number(customers):
    """The highest CU number among `customers` (a queryset of one company's
    customers), compared as numbers -- CU1000 beats CU999. 0 when none. One
    query. Shared by the counter's seed (migration 0032) and by
    services.next_customer_code for a company without a counter yet."""
    top = (customers.filter(customer_code__regex=CUSTOMER_CODE_RE)
           .annotate(code_number=Cast(Substr("customer_code", 3), models.BigIntegerField()))
           .aggregate(top=Max("code_number"))["top"])
    return top or 0


class CustomerCounter(models.Model):
    """The last customer-code number given in a company (CU0001, CU0002 ...).
    Taken under a row lock inside the create's transaction
    (services.next_customer_code): one small update per create, two creates
    never share a code, and a failed create rolls its number back -- no gaps.
    Replaces a text-sorted Max()+1 that stepped through every code past CU999
    (2,281 queries, 1.3 s per create on live, 30 Nov 2026)."""

    company = models.OneToOneField("company.Company", primary_key=True, on_delete=models.CASCADE,
                                   related_name="+")
    last_number = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "customer_counter"

    def __str__(self):
        return f"{self.company_id}: {self.last_number}"


class CustomerBlockAction(models.TextChoices):
    BLOCK = "block", "Blocked"
    UNBLOCK = "unblock", "Unblocked"


class CustomerBlockLog(TimeStampedModel):
    """Every block and unblock of a customer, with its reason (owner, 3 Nov
    2026: the Blocked Customers dashboard). A log: never edited. Who did it is
    created_by; `at` is when. Customer.is_blocked / block_reason / blocked_at /
    blocked_by stay the current state the tablets read."""

    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name="block_log")
    company = models.ForeignKey("company.Company", on_delete=models.PROTECT, related_name="+")
    action = models.CharField(max_length=10, choices=CustomerBlockAction.choices)
    reason = models.CharField(max_length=255)
    at = models.DateTimeField()

    class Meta:
        db_table = "customer_block_log"
        ordering = ["-at", "-id"]
        indexes = [models.Index(fields=["company", "-at"]), models.Index(fields=["customer"])]

    def __str__(self):
        return f"{self.customer} {self.get_action_display().lower()} {self.at:%Y-%m-%d}"


class CustomerChange(TimeStampedModel):
    """Every edit of a customer from the operator app (owner, 10 Dec 2026 for the
    name, 15 Dec 2026 for every field): one row per update, `changes` holding each
    changed field's old and new value as text, {"first_name": {"old": "A", "new":
    "B"}}. A log for debugging: never edited, shown on no screen. Who did it is
    created_by; `at` is when. Only the customer record changes -- orders and
    invoices keep the name they were saved with."""

    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name="changes")
    company = models.ForeignKey("company.Company", on_delete=models.PROTECT, related_name="+")
    changes = models.JSONField()
    # The tablet and station it was changed from.
    device = models.ForeignKey("devices.Device", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    branch = models.ForeignKey("company.Branch", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    at = models.DateTimeField()

    class Meta:
        db_table = "customer_change"
        ordering = ["-at", "-id"]
        indexes = [models.Index(fields=["company", "-at"]), models.Index(fields=["customer"])]

    def __str__(self):
        return f"{self.customer_id}: {', '.join(self.changes)} {self.at:%Y-%m-%d}"


# --- Order ---------------------------------------------------------------------
#
# The design is order_lifecycle_design.md (section 4). Traced against the
# legacy DMS/RMS order tables (DMSOrder 164,019 rows, DMSOrderItems 266,310,
# DmsExitOrder, DMSReplacedOrders) -- "DMS" is FMCG lineage naming, but this is
# the vehicle-rental booking flow: DMSOrderItems.StockID points at
# ImsStockItem (vehicles), pricing at RmsFareDetails.
#
# Ids come from the tablet: Order.id and OrderItem.id are the UUIDv7 sync_ids
# the device makes offline, so it can return or replace a line before the
# server has ever replied. order_no is the tablet's receipt number -- unique
# per company, and also the invoice number.
#
# No bill before the ride ends (order_lifecycle_design.md 1 "Money"):
#   booking  -- a line's package and agreed base_fare; any advance paid;
#   return   -- that line's overtime_amount and total_amount;
#   settle   -- the order's bill: subtotal, discount, rounding, net_amount, and the
#               VAT included in it (fares include VAT -- client, 3 Oct 2026).
# Until then those fields are blank (NULL), never a guess.
#
# Money collected: amount_received / amount_refunded are running totals of the
# order's payment entries, written only by the payment service in the same
# transaction as the entry. paid_amount and balance_due follow from them in the
# database, so neither can drift from the payments (legacy's DMSOrder.PaidAmount
# vs SUM(DMSPayment.Amount)). payment_status follows `status`: pending while on
# rent, paid once settled -- settle needs the bill paid in full.


class OrderStatus(models.TextChoices):
    ACTIVE = "active", "Active"                    # legacy OrderStatusID=1 Running
    COMPLETED = "completed", "Completed"            # settled -- legacy =2 Received
    CANCELLED = "cancelled", "Cancelled"             # legacy =3


class PaymentStatus(models.TextChoices):
    PENDING = "pending", "Pending"      # on rent: the bill is not made yet
    PAID = "paid", "Paid"               # settled, paid in full
    # Settled with part of the bill unpaid (owner, 27 Nov 2026): the field
    # staff makes it good outside the books; the bill keeps its real net.
    BALANCE_DUE = "balance_due", "Balance due"


class OrderItemStatus(models.TextChoices):
    ACTIVE = "active", "Active"        # legacy =1 Running
    RETURNED = "returned", "Returned"   # legacy =2 Received
    REPLACED = "replaced", "Replaced"    # swapped for another vehicle -- legacy =4
    REMOVED = "removed", "Removed"       # taken off the order, not billed -- legacy =3
    CANCELLED = "cancelled", "Cancelled"  # the whole order was cancelled


MONEY = {"max_digits": 13, "decimal_places": 3}       # AED to the 3rd decimal (7 Oct 2026)

PAID = F("amount_received") - F("amount_refunded")


class Order(TimeStampedModel):
    id = models.UUIDField(primary_key=True, editable=False)

    company = models.ForeignKey("company.Company", on_delete=models.PROTECT, related_name="orders")
    branch = models.ForeignKey("company.Branch", on_delete=models.PROTECT, related_name="orders")
    # Empty only on a suspense bill (below): made on the web, by no tablet, and
    # for a customer who may not be registered.
    device = models.ForeignKey("devices.Device", null=True, blank=True, on_delete=models.PROTECT, related_name="orders")
    customer = models.ForeignKey(Customer, null=True, blank=True, on_delete=models.PROTECT, related_name="orders")
    # The customer as at booking, beside the FK: the customer's own record can
    # change afterwards. customer_mobile is the full number (Customer.mobile_full).
    customer_name = models.CharField(max_length=200, blank=True)
    customer_mobile = models.CharField(max_length=20, blank=True)

    order_no = models.CharField(max_length=30)
    # The tablet's count of the day's bookings, as it printed it: DUP-1, or
    # DUP-A-1 at a multi-device station (owner, 28 Oct 2026; legacy
    # DMSOrder.TransNo). Stored as sent -- the tablet restarts it each day.
    transaction_no = models.CharField(max_length=30, blank=True)

    status = models.CharField(max_length=20, choices=OrderStatus.choices, default=OrderStatus.ACTIVE)
    # A bill an admin made on the web from an Excess suspense entry (owner, 18 Dec
    # 2026; apps/rental/suspense.create_bill): numbered SUS<prefix>NNNNNN, settled
    # at once, with no device and, for a new phone, no customer record.
    is_suspense_bill = models.BooleanField(default=False)
    is_direct_bill = models.BooleanField(default=False)
    is_hotel_order = models.BooleanField(default=False)
    hotel_commission = models.DecimalField(**MONEY, default=0)

    # Tablet times. created_on is when the server stored the booking.
    booked_at = models.DateTimeField()
    start_time = models.DateTimeField()
    completed_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)

    # The bill -- blank until settle. net_amount = subtotal - discount_amount
    # + rounding_adjustment: what the customer pays. Fares include VAT, so
    # nothing is added for it; tax_* record the VAT contained in net_amount.
    subtotal = models.DecimalField(**MONEY, null=True, blank=True)            # billed line totals
    # The one discount is a card discount, on the whole bill; discount_claim is
    # the claim applied (CardDiscountClaim.order lists every claim raised).
    discount_claim = models.OneToOneField(
        "discount.CardDiscountClaim", null=True, blank=True, on_delete=models.PROTECT,
        related_name="applied_to_order",
    )
    discount_percentage = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    # What the bill took off in all: never more than the subtotal.
    discount_amount = models.DecimalField(**MONEY, null=True, blank=True)
    # A card and a manager discount on one bill (owner, 13 Nov 2026), each on the
    # full subtotal, kept as sent and approved -- together they may exceed what
    # discount_amount took off (the net is then 0).
    card_discount_percentage = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    card_discount_amount = models.DecimalField(**MONEY, null=True, blank=True)
    manager_discount_percentage = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    manager_discount_amount = models.DecimalField(**MONEY, null=True, blank=True)
    tax_percentage = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)   # VAT %
    tax_amount = models.DecimalField(**MONEY, null=True, blank=True)          # VAT included in net_amount
    rounding_adjustment = models.DecimalField(max_digits=7, decimal_places=3, null=True, blank=True)
    net_amount = models.DecimalField(**MONEY, null=True, blank=True)

    # Money collected, from booking on.
    amount_received = models.DecimalField(**MONEY, default=0)
    amount_refunded = models.DecimalField(**MONEY, default=0)
    paid_amount = models.GeneratedField(
        expression=PAID, output_field=models.DecimalField(**MONEY), db_persist=True,
    )
    # Blank until settle (no bill yet); then what the customer left unpaid
    # (0 when paid in full) -- never below 0, settle refuses overpaying.
    balance_due = models.GeneratedField(
        expression=F("net_amount") - PAID, output_field=models.DecimalField(**MONEY), db_persist=True,
    )
    payment_status = models.GeneratedField(
        expression=Case(
            When(status=OrderStatus.ACTIVE, then=Value(PaymentStatus.PENDING)),
            When(Q(status=OrderStatus.COMPLETED, net_amount__gt=PAID), then=Value(PaymentStatus.BALANCE_DUE)),
            When(status=OrderStatus.COMPLETED, then=Value(PaymentStatus.PAID)),
            default=None,
        ),
        output_field=models.CharField(max_length=20, choices=PaymentStatus.choices, null=True),
        db_persist=True,
    )

    class Meta:
        db_table = "order"
        ordering = ["-booked_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["company", "order_no"], name="uniq_order_no_per_company",
                violation_error_message="That order number is already used.",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    subtotal__gte=0, discount_amount__gte=0, net_amount__gte=0,
                    amount_received__gte=0, amount_refunded__gte=0,
                ),
                name="order_amounts_not_negative",
            ),
            # a tablet order has its tablet and its customer; only a suspense bill may lack them
            models.CheckConstraint(
                condition=models.Q(is_suspense_bill=True) | models.Q(device__isnull=False, customer__isnull=False),
                name="order_device_customer_unless_suspense",
            ),
            # a suspense bill always has a device of none
            models.CheckConstraint(
                condition=models.Q(is_suspense_bill=False) | models.Q(device__isnull=True),
                name="order_suspense_bill_no_device",
            ),
        ]
        indexes = [
            models.Index(fields=["branch", "status"]),
            models.Index(fields=["payment_status"]),
            models.Index(fields=["customer"]),
            models.Index(fields=["device"]),
            models.Index(fields=["booked_at"]),
            # The manager app's order details: one station, a booking-date window.
            models.Index(fields=["branch", "booked_at"]),
        ]

    def __str__(self):
        return self.order_no

    @property
    def payment_status_label(self):
        """"Paid" / "Balance due" / "Pending" -- a generated field has no
        get_payment_status_display (its choices sit on the output field)."""
        return PaymentStatus(self.payment_status).label if self.payment_status else ""


class OrderItem(TimeStampedModel):
    """One vehicle on an order. Replacing a vehicle closes this line as
    REPLACED and starts a new one pointing back at it (replaced_item); only
    the current line bills."""

    id = models.UUIDField(primary_key=True, editable=False)
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="items")
    vehicle = models.ForeignKey("fleet.Vehicle", on_delete=models.PROTECT, related_name="order_items")

    status = models.CharField(max_length=20, choices=OrderItemStatus.choices, default=OrderItemStatus.ACTIVE)

    # Traceability only -- the amounts below are what bills, and stay right if
    # the fare or package is edited later.
    fare = models.ForeignKey("fare.Fare", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    # The package applied (named offer until the rename; the tablet API still
    # sends it as offer_id).
    offer = models.ForeignKey("fare.Package", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    package_minutes = models.PositiveSmallIntegerField()

    start_time = models.DateTimeField()
    expected_end_time = models.DateTimeField()      # start + package
    end_time = models.DateTimeField(null=True, blank=True)   # returned / replaced / removed (tablet time)
    # The tablet returned this vehicle at this time, but the return call was
    # parked for the office to correct (apps/sync). The line stays active --
    # still open and unbilled -- but the vehicle is back: not on rent, free to
    # book again. Cleared when the return is finally recorded (3 Nov 2026).
    return_pending_at = models.DateTimeField(null=True, blank=True)

    base_fare = models.DecimalField(**MONEY)        # the package price agreed at booking
    # The fare terms the tablet priced this line on, exactly as it sent them
    # (owner, 29 Oct 2026): the fare can be edited later, this never is. No
    # links to the fare's seasons or special prices -- those can be deleted;
    # their ids live in here. Empty for lines booked without it.
    fare_details = models.JSONField(null=True, blank=True)
    # The package the tablet applied to this vehicle (owner, 10 Nov 2026), as
    # sent: the line's amounts are already after it, so it is shown, never summed.
    package_details = models.JSONField(null=True, blank=True)
    # Blank until the vehicle is returned. No discount here (it is on the
    # order's bill); VAT is inside the fare, shown once on the bill.
    run_minutes = models.PositiveIntegerField(null=True, blank=True)     # how long it actually ran
    overtime_amount = models.DecimalField(**MONEY, null=True, blank=True)
    total_amount = models.DecimalField(**MONEY, null=True, blank=True)   # base_fare + overtime

    # The old line this one replaced -- legacy DMSReplacedOrders.
    replaced_item = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="replacement",
    )
    reason = models.TextField(blank=True)      # why it was replaced or removed

    class Meta:
        db_table = "order_item"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(end_time__isnull=True) | models.Q(end_time__gte=models.F("start_time")),
                name="order_item_end_after_start",
            ),
            models.CheckConstraint(
                condition=models.Q(expected_end_time__gte=models.F("start_time")),
                name="order_item_expected_end_after_start",
            ),
            models.CheckConstraint(
                condition=models.Q(base_fare__gte=0, overtime_amount__gte=0, total_amount__gte=0),
                name="order_item_amounts_not_negative",
            ),
            # A vehicle is on one active line at a time -- legacy trusted the
            # device's own state and had no such rule. A line whose return is
            # parked (return_pending_at) does not count: the vehicle is back.
            models.UniqueConstraint(
                fields=["vehicle"],
                condition=models.Q(status=OrderItemStatus.ACTIVE, return_pending_at__isnull=True),
                name="uniq_active_order_item_per_vehicle",
                violation_error_message="This vehicle is already on an active rental.",
            ),
        ]
        indexes = [models.Index(fields=["order"]), models.Index(fields=["vehicle", "status"])]

    def __str__(self):
        return f"{self.vehicle} on {self.order}"


# --- Payment ---------------------------------------------------------------------
#
# A payment entry, in the manner of ERPNext's Payment Entry: every movement of
# money is one row, and an order has any number of them -- part cash, part
# card (order_lifecycle_design.md 1, 4.4). The order carries no payment mode.
#
# amount is always positive; kind gives the direction: ADVANCE (booking or
# mid-rental) and SETTLEMENT (when the bill is settled) bring money in,
# REFUND sends it back.
# Entries are never edited or deleted -- a mistake is corrected by a reversing
# REFUND, so the trail stays whole. They are written only through
# apps.rental.services.record_payment, which keeps the order's
# amount_received / amount_refunded in step in the same transaction.
#
# Legacy DMSPayment hardcoded PaymentModeID = 1 on both of its insert paths
# (Save_Order_Booking, Service_Save_SubmitExit_Order): all 159,511 rows say
# Cash. mode here is what was actually used.


class PaymentKind(models.TextChoices):
    ADVANCE = "advance", "Advance"
    SETTLEMENT = "settlement", "Settlement"
    REFUND = "refund", "Refund"


MONEY_IN = (PaymentKind.ADVANCE, PaymentKind.SETTLEMENT)


class Payment(TimeStampedModel):
    id = models.UUIDField(primary_key=True, editable=False)      # the tablet's sync_id

    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name="payments")
    kind = models.CharField(max_length=10, choices=PaymentKind.choices)
    mode = models.ForeignKey("company.PaymentMode", on_delete=models.PROTECT, related_name="payments")
    amount = models.DecimalField(**MONEY)

    # Card slip, cheque, gateway ref -- one pair for all of them; legacy kept
    # ChequeNo/ChequeDate and CardNumber/CardDate apart for the same fact.
    reference_no = models.CharField(max_length=50, blank=True)
    reference_date = models.DateField(null=True, blank=True)

    paid_at = models.DateTimeField()           # tablet time; created_on is when the server stored it
    device = models.ForeignKey(
        "devices.Device", null=True, blank=True, on_delete=models.PROTECT, related_name="payments",
    )
    collected_by = models.ForeignKey(
        "core.User", null=True, blank=True, on_delete=models.PROTECT, related_name="+",
    )
    remarks = models.TextField(blank=True)

    class Meta:
        db_table = "payment"
        ordering = ["-paid_at"]
        constraints = [
            models.CheckConstraint(condition=models.Q(amount__gt=0), name="payment_amount_positive"),
        ]
        indexes = [
            models.Index(fields=["order"]),
            models.Index(fields=["paid_at"]),
            models.Index(fields=["mode"]),
        ]

    def __str__(self):
        return f"{self.get_kind_display()} {self.amount} on {self.order}"


class OrderAction(models.TextChoices):
    BOOK = "book", "Booked"
    ADD = "add", "Vehicle added"
    REPLACE = "replace", "Vehicle replaced"
    REMOVE = "remove", "Vehicle removed"
    RETURN = "return", "Vehicle returned"
    PAYMENT = "payment", "Payment"
    SETTLE = "settle", "Settled"
    CANCEL_REQUEST = "cancel_request", "Cancel requested"
    CANCEL_APPROVED = "cancel_approved", "Cancel approved"
    CANCEL_REJECTED = "cancel_rejected", "Cancel rejected"
    CREDIT_NOTE_REQUEST = "credit_note_request", "Credit note requested"
    CREDIT_NOTE_CANCEL = "credit_note_cancel", "Credit note request cancelled"
    REQUEST = "request", "Request sent"
    REQUEST_WITHDRAW = "request_withdraw", "Request withdrawn"
    REQUEST_USED = "request_used", "Reprint printed"


class OrderEvent(models.Model):
    """One call that changed an order -- its history, and what makes a resent
    call safe (order_lifecycle_design.md 2, 4.5).

    `id` is the call's own sync_id. A resend with the same body is answered
    with `response` again and writes nothing; the same id with a different
    body (`request_hash`) is a conflict. Append-only: never edited, so it
    carries no modified_* fields.
    """

    id = models.UUIDField(primary_key=True, editable=False)      # the call's sync_id

    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name="events")
    action = models.CharField(max_length=20, choices=OrderAction.choices)
    item = models.ForeignKey(
        OrderItem, null=True, blank=True, on_delete=models.PROTECT, related_name="+",
    )
    new_item = models.ForeignKey(
        OrderItem, null=True, blank=True, on_delete=models.PROTECT, related_name="+",
    )
    detail = models.JSONField(default=dict, blank=True)

    request_hash = models.CharField(max_length=64)               # SHA-256 of request_data
    response = models.JSONField(default=dict)                    # the reply's data, replayed as-is

    happened_at = models.DateTimeField()                         # tablet time
    received_at = models.DateTimeField(auto_now_add=True)        # server time
    device = models.ForeignKey(
        "devices.Device", null=True, blank=True, on_delete=models.PROTECT, related_name="order_events",
    )
    user = models.ForeignKey("core.User", on_delete=models.PROTECT, related_name="+")

    class Meta:
        db_table = "order_event"
        ordering = ["happened_at"]
        indexes = [models.Index(fields=["order", "happened_at"])]

    def __str__(self):
        return f"{self.get_action_display()} on {self.order}"


# --- Invoice ------------------------------------------------------------------------
#
# Issued at settle, in the same transaction, and never edited: a frozen copy of
# the bill as it was (order_lifecycle_design.md 1 "Invoice", 4.7, 4.8). Legacy
# had no invoice table -- RMS_PRINT_INVOICE rebuilt one from the order at print
# time, so editing the order changed an invoice already issued.


class DiscountSource(models.TextChoices):
    CARD = "card", "Card discount"
    MANAGER = "manager", "Discount"
    COMPLIMENTARY = "complimentary", "Complimentary"
    CARD_MANAGER = "card_manager", "Card + manager discount"      # both on one bill (13 Nov 2026)


class Invoice(TimeStampedModel):
    id = models.UUIDField(primary_key=True, editable=False)
    order = models.OneToOneField(Order, on_delete=models.PROTECT, related_name="invoice")
    company = models.ForeignKey("company.Company", on_delete=models.PROTECT, related_name="invoices")
    branch = models.ForeignKey("company.Branch", on_delete=models.PROTECT, related_name="invoices")
    # The settling tablet; empty only on a suspense bill (Order.is_suspense_bill, copied).
    device = models.ForeignKey("devices.Device", null=True, blank=True, on_delete=models.PROTECT, related_name="invoices")
    is_suspense_bill = models.BooleanField(default=False)
    issued_by = models.ForeignKey("core.User", on_delete=models.PROTECT, related_name="+")

    invoice_no = models.CharField(max_length=30)               # = the order's order_no
    issued_at = models.DateTimeField()                          # = settle time (tablet)

    # As at issue.
    company_name = models.CharField(max_length=200)
    company_trn = models.CharField(max_length=100, blank=True)
    branch_name = models.CharField(max_length=200)
    customer_name = models.CharField(max_length=200, blank=True)
    customer_mobile = models.CharField(max_length=20, blank=True)

    subtotal = models.DecimalField(**MONEY)
    discount_percentage = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    discount_amount = models.DecimalField(**MONEY)
    # Where the discount came from -- a card, a manager's approval, or a
    # complimentary ride (printed as COMPLIMENTARY); blank without one.
    discount_source = models.CharField(max_length=15, choices=DiscountSource.choices, blank=True)
    # The two discounts as sent and approved -- see Order (owner, 13 Nov 2026).
    card_discount_percentage = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    card_discount_amount = models.DecimalField(**MONEY, null=True, blank=True)
    manager_discount_percentage = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    manager_discount_amount = models.DecimalField(**MONEY, null=True, blank=True)
    tax_percentage = models.DecimalField(max_digits=5, decimal_places=2)
    tax_amount = models.DecimalField(**MONEY)                    # VAT included in net_amount
    rounding_adjustment = models.DecimalField(max_digits=7, decimal_places=3)
    net_amount = models.DecimalField(**MONEY)
    payments = models.JSONField(default=list)      # [{mode, kind, amount, reference_no}] at issue
    # The rating the operator entered at settle, 1.0-5.0; empty when none was given.
    star_rating = models.DecimalField(max_digits=2, decimal_places=1, null=True, blank=True)
    # What the customer said with it -- the order's, not the customer's (owner, 29 Oct 2026).
    rating_remarks = models.TextField(blank=True)
    # Cancelled by a system administrator after settle (requests.cancel_settled,
    # owner 6 Nov 2026): kept, never deleted, its number never reused -- marked
    # void with who, when and why. Its order is then cancelled, and its money
    # counts nowhere (counted.py).
    voided_at = models.DateTimeField(null=True, blank=True)
    voided_by = models.ForeignKey("core.User", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    void_reason = models.CharField(max_length=255, blank=True)

    @property
    def is_void(self):
        return self.voided_at is not None

    @property
    def card_part(self):
        """The card discount's own amount -- as stored, or, for a bill stored
        with one discount only, the whole discount when it was a card one."""
        if self.card_discount_amount is not None:
            return self.card_discount_amount
        return self.discount_amount if self.discount_source == DiscountSource.CARD else None

    @property
    def manager_part(self):
        """The manager discount's own amount, the same way."""
        if self.manager_discount_amount is not None:
            return self.manager_discount_amount
        return self.discount_amount if self.discount_source == DiscountSource.MANAGER else None

    class Meta:
        db_table = "invoice"
        ordering = ["-issued_at"]
        constraints = [
            models.UniqueConstraint(fields=["company", "invoice_no"], name="uniq_invoice_no_per_company"),
            models.CheckConstraint(
                condition=models.Q(star_rating__isnull=True) | models.Q(star_rating__gte=1, star_rating__lte=5),
                name="invoice_star_rating_1_to_5",
            ),
            # void: all three, or none
            models.CheckConstraint(
                condition=models.Q(voided_at__isnull=True, voided_by__isnull=True, void_reason="")
                | (models.Q(voided_at__isnull=False, voided_by__isnull=False) & ~models.Q(void_reason="")),
                name="invoice_void_fields_together",
            ),
            models.CheckConstraint(
                condition=models.Q(is_suspense_bill=True, device__isnull=True)
                | models.Q(is_suspense_bill=False, device__isnull=False),
                name="invoice_device_unless_suspense",
            ),
        ]
        indexes = [models.Index(fields=["branch", "issued_at"])]

    def __str__(self):
        return self.invoice_no


class InvoiceItem(models.Model):
    """One billed vehicle line, as at issue. Replaced and removed lines are not billed."""

    id = models.UUIDField(primary_key=True, editable=False)
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="items")
    order_item = models.ForeignKey(OrderItem, on_delete=models.PROTECT, related_name="+")

    vehicle_identifier = models.CharField(max_length=20)
    vehicle_name = models.CharField(max_length=200)
    vehicle_type = models.CharField(max_length=200)
    package_minutes = models.PositiveSmallIntegerField()
    run_minutes = models.PositiveIntegerField(null=True, blank=True)
    start_time = models.DateTimeField()
    end_time = models.DateTimeField(null=True, blank=True)
    base_fare = models.DecimalField(**MONEY)
    overtime_amount = models.DecimalField(**MONEY)
    total_amount = models.DecimalField(**MONEY)

    class Meta:
        db_table = "invoice_item"
        ordering = ["start_time"]

    def __str__(self):
        return f"{self.vehicle_name} on {self.invoice}"


class CreditNoteStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    APPROVED = "approved", "Approved"
    REJECTED = "rejected", "Rejected"
    CANCELLED = "cancelled", "Cancelled"


class DecisionChannel(models.TextChoices):
    WEB = "web", "Web"
    MANAGER = "manager", "Manager app"


class CreditNoteSource(models.TextChoices):
    DEVICE = "device", "Device request"
    WEB = "web", "Issued on the web"


# The two states that hold an order: a request waiting, or a credit note issued.
CREDIT_NOTE_LIVE = (CreditNoteStatus.PENDING, CreditNoteStatus.APPROVED)


class CreditNote(TimeStampedModel):
    """A partial refund on a settled order, issued against its invoice
    (analysis/rental/credit-note.md; replaces DMSCreditNoteRequest and the
    DMSOrder.CreditNote* columns).

    A tablet asks (`source=device`, pending, its sync_id is the id) and the back
    office approves with the amount or rejects; or the back office issues one
    directly (`source=web`, approved at once). Approved is final. The order, its
    invoice, payments and card-discount claims are never changed by it.

    Money: `net_amount` is what is given back, VAT included; the VAT inside it
    is worked out from the invoice's rate (credit_notes.vat_split).
    """

    id = models.UUIDField(primary_key=True, editable=False)
    company = models.ForeignKey("company.Company", on_delete=models.PROTECT, related_name="credit_notes")
    branch = models.ForeignKey("company.Branch", on_delete=models.PROTECT, related_name="credit_notes")
    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name="credit_notes")
    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, related_name="credit_notes")

    source = models.CharField(max_length=10, choices=CreditNoteSource.choices)
    status = models.CharField(max_length=10, choices=CreditNoteStatus.choices)
    reason = models.TextField(blank=True)

    # The tablet's request.
    device = models.ForeignKey("devices.Device", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    requested_by = models.ForeignKey("core.User", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    requested_at = models.DateTimeField(null=True, blank=True)                      # tablet time

    # The back office's decision (or the tablet's cancel: decided_by is then null).
    decided_by = models.ForeignKey("core.User", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_remark = models.TextField(blank=True)
    # Where it was decided: the web screen or the manager app (blank until then,
    # and for a request the tablet cancelled itself).
    decided_channel = models.CharField(max_length=10, choices=DecisionChannel.choices, blank=True)

    # Once approved.
    credit_note_no = models.CharField(max_length=40, blank=True)                     # order_no + "CN"
    net_amount = models.DecimalField(**MONEY, null=True, blank=True)                 # VAT included
    tax_percentage = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    tax_amount = models.DecimalField(**MONEY, null=True, blank=True)                 # VAT inside net_amount
    taxable_amount = models.DecimalField(**MONEY, null=True, blank=True)

    class Meta:
        db_table = "credit_note"
        ordering = ["-created_on"]
        constraints = [
            # One request waiting or one credit note issued per order, never both
            # and never two: a rejected or cancelled one leaves room for another.
            models.UniqueConstraint(
                fields=["order"], condition=models.Q(status__in=CREDIT_NOTE_LIVE),
                name="uniq_live_credit_note_per_order",
            ),
            models.UniqueConstraint(
                fields=["company", "credit_note_no"], condition=~models.Q(credit_note_no=""),
                name="uniq_credit_note_no_per_company",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(status=CreditNoteStatus.APPROVED, decided_at__isnull=False,
                             net_amount__gt=0, tax_percentage__isnull=False, tax_amount__isnull=False,
                             taxable_amount__isnull=False, net_amount=models.F("taxable_amount")
                             + models.F("tax_amount")) & ~models.Q(credit_note_no="")
                ) | (
                    ~models.Q(status=CreditNoteStatus.APPROVED)
                    & models.Q(credit_note_no="", net_amount__isnull=True, tax_amount__isnull=True,
                               taxable_amount__isnull=True)
                ),
                name="credit_note_amounts_only_when_approved",
            ),
            models.CheckConstraint(
                condition=models.Q(status=CreditNoteStatus.PENDING, decided_at__isnull=True, decided_by__isnull=True)
                | (~models.Q(status=CreditNoteStatus.PENDING) & models.Q(decided_at__isnull=False)),
                name="credit_note_decided_unless_pending",
            ),
            models.CheckConstraint(
                condition=models.Q(source=CreditNoteSource.WEB, status=CreditNoteStatus.APPROVED)
                | models.Q(source=CreditNoteSource.DEVICE),
                name="credit_note_web_is_issued",
            ),
        ]
        indexes = [models.Index(fields=["branch", "status"]), models.Index(fields=["status", "created_on"])]

    def __str__(self):
        return self.credit_note_no or f"Credit note request {self.pk}"


# -- Requests: an operator asks, a manager decides -----------------------------------


class OrderRequestKind(models.TextChoices):
    DISCOUNT = "discount", "Discount"
    COMPLIMENTARY = "complimentary", "Complimentary"     # the whole running order free
    REPRINT = "reprint", "Invoice reprint"               # one more print of a settled order's invoice
    # One more print of the order receipt the tablet printed at booking --
    # on a running or settled order, never a cancelled one.
    ORDER_REPRINT = "order_reprint", "Order receipt reprint"
    # Cancel a running order -- an operator's mistake (wrong vehicle, wrong
    # booking). Approved, it cancels the order (requests.cancel_order).
    CANCEL = "cancel", "Cancel order"


class OrderRequestStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    APPROVED = "approved", "Approved"
    REJECTED = "rejected", "Rejected"
    WITHDRAWN = "withdrawn", "Withdrawn"      # the operator took it back while pending
    CLOSED = "closed", "Closed"               # still pending when the order settled
    REVOKED = "revoked", "Revoked"            # approved, then taken back by a manager
    USED = "used", "Used"                     # an approved reprint, printed


class DiscountType(models.TextChoices):
    PERCENT = "percent", "Percentage"
    AMOUNT = "amount", "Amount (AED)"


# The revoke note on a discount an approved complimentary replaced: taken back by
# the system, not by a manager's own decision (owner, 13 Nov 2026).
REPLACED_NOTE = "Replaced by complimentary"

# A request that holds its order: waiting, or approved and not yet taken back.
REQUEST_LIVE = (OrderRequestStatus.PENDING, OrderRequestStatus.APPROVED)


class OrderRequest(TimeStampedModel):
    """An operator's request on a running order, decided by a manager on the
    web or in the manager app (Request Management, 8; replaces legacy
    DMSRequests -- Service_Save_RequestApproval, Approve_Request,
    Reject_Request, Service_Get_Request_Approval_By_OrderNo).

    The tablet asks (its sync_id is the id); the manager approves or rejects.
    - `discount` (running order): approved with a rule -- a percentage or a
      fixed AED amount, since the bill is not known yet.
    - `complimentary` (running order): the whole bill free; no value.
    - `reprint` (settled order): one more print of the bill; the tablet
      reports it printed and the request becomes `used`.
    A discount or complimentary approval can be revoked while the order runs;
    the tablet applies it itself at settle, checked against the approval
    (`applied_*`). A request still pending at settle is closed.

    Rules agreed with the owner (8 Oct 2026): one pending or approved request
    per order and kind; rejected, withdrawn, revoked and used ones leave room
    for a new one; a manager discount, a complimentary and a card discount
    never share an order.
    """

    id = models.UUIDField(primary_key=True, editable=False)
    kind = models.CharField(max_length=20, choices=OrderRequestKind.choices)
    company = models.ForeignKey("company.Company", on_delete=models.PROTECT, related_name="order_requests")
    branch = models.ForeignKey("company.Branch", on_delete=models.PROTECT, related_name="order_requests")
    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name="requests")
    status = models.CharField(max_length=10, choices=OrderRequestStatus.choices)

    # The tablet's request.
    device = models.ForeignKey("devices.Device", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    requested_by = models.ForeignKey("core.User", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    requested_at = models.DateTimeField()                                           # tablet time
    reason = models.TextField(blank=True)

    # The approval: a rule, not an amount -- the bill is not made yet.
    discount_type = models.CharField(max_length=10, choices=DiscountType.choices, blank=True)
    discount_value = models.DecimalField(**MONEY, null=True, blank=True)            # % or AED

    # The manager's decision, and where it was made.
    decided_by = models.ForeignKey("core.User", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    decided_channel = models.CharField(max_length=10, choices=DecisionChannel.choices, blank=True)
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.TextField(blank=True)

    # An approval taken back.
    revoked_by = models.ForeignKey("core.User", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    revoked_channel = models.CharField(max_length=10, choices=DecisionChannel.choices, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoke_note = models.TextField(blank=True)

    # Withdrawn by the operator, or closed by the settle.
    closed_at = models.DateTimeField(null=True, blank=True)

    # An approved reprint, printed (tablet time).
    used_at = models.DateTimeField(null=True, blank=True)

    # The discount the settle applied under this approval.
    applied_amount = models.DecimalField(**MONEY, null=True, blank=True)
    applied_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "order_request"
        ordering = ["-requested_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["order", "kind"], condition=models.Q(status__in=REQUEST_LIVE),
                name="uniq_live_request_per_order_kind",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(status=OrderRequestStatus.PENDING, decided_at__isnull=True, decided_by__isnull=True,
                             revoked_at__isnull=True, closed_at__isnull=True, used_at__isnull=True)
                    | models.Q(status=OrderRequestStatus.APPROVED, decided_at__isnull=False,
                               revoked_at__isnull=True, closed_at__isnull=True, used_at__isnull=True)
                    | models.Q(status=OrderRequestStatus.REJECTED, decided_at__isnull=False,
                               revoked_at__isnull=True, closed_at__isnull=True, used_at__isnull=True)
                    | models.Q(status=OrderRequestStatus.REVOKED, decided_at__isnull=False,
                               revoked_at__isnull=False, closed_at__isnull=True, used_at__isnull=True)
                    | models.Q(status__in=[OrderRequestStatus.WITHDRAWN, OrderRequestStatus.CLOSED],
                               decided_at__isnull=True, closed_at__isnull=False, used_at__isnull=True)
                    | models.Q(status=OrderRequestStatus.USED,
                               kind__in=[OrderRequestKind.REPRINT, OrderRequestKind.ORDER_REPRINT],
                               decided_at__isnull=False, used_at__isnull=False, revoked_at__isnull=True,
                               closed_at__isnull=True)
                ),
                name="order_request_status_fields",
            ),
            # Approved (and later revoked) discounts carry their rule; nothing else does.
            models.CheckConstraint(
                condition=(
                    models.Q(kind=OrderRequestKind.DISCOUNT,
                             status__in=[OrderRequestStatus.APPROVED, OrderRequestStatus.REVOKED],
                             discount_type__in=DiscountType.values, discount_value__gt=0)
                    | (~models.Q(kind=OrderRequestKind.DISCOUNT,
                                 status__in=[OrderRequestStatus.APPROVED, OrderRequestStatus.REVOKED])
                       & models.Q(discount_type="", discount_value__isnull=True))
                ),
                name="order_request_discount_rule",
            ),
            models.CheckConstraint(
                condition=~models.Q(discount_type=DiscountType.PERCENT) | models.Q(discount_value__lte=100),
                name="order_request_percent_at_most_100",
            ),
            models.CheckConstraint(
                condition=models.Q(applied_at__isnull=True, applied_amount__isnull=True)
                | models.Q(status=OrderRequestStatus.APPROVED, applied_at__isnull=False,
                           applied_amount__isnull=False),
                name="order_request_applied_only_when_approved",
            ),
        ]
        indexes = [models.Index(fields=["status", "requested_at"]), models.Index(fields=["branch", "status"])]

    def __str__(self):
        return f"{self.get_kind_display()} request on {self.order_id}"


# -- Test rides ---------------------------------------------------------------------------


class TestRideMode(models.TextChoices):
    """Legacy RmsTestVehicleMode (Customer / Cashier, SRS "Test Vehicle
    Details"); the owner calls the second Staff (28 Oct 2026)."""

    CUSTOMER = "customer", "Customer"
    STAFF = "staff", "Staff"


class TestRideStatus(models.TextChoices):
    ON_TEST = "on_test", "On test ride"
    ENDED = "ended", "Ended"              # the vehicle came back -- legacy IsDismissed
    RENTED = "rented", "Rented"           # the booking named it -- legacy IsRented / OrderID
    CANCELLED = "cancelled", "Cancelled"  # started by mistake


class TestRide(TimeStampedModel):
    """A free, short test ride of one vehicle from a station's tablet
    (apps/rental/test_rides.py). Replaces legacy RmsTestVehicle,
    RmsTestVehicleItems and RmsDismissTestVehicle (Save_Test_Vehicles,
    Dismiss_Test_Vehicles, Save_Order_Booking:437-482).

    Owner, 28 Oct 2026: one vehicle per test; a customer test records the
    customer's name and mobile, a staff test the staff member (an employee,
    picked on the tablet -- never defaulted to the operator); it lasts the station's
    test minutes for its mode (copied at start, so a later settings change
    does not rewrite it); it ends (vehicle back), is cancelled (a mistake) or
    is rented -- the booking names it and the two are linked. Test minutes
    are never charged. While on test the vehicle cannot be rented."""

    id = models.UUIDField(primary_key=True, editable=False)    # the tablet's sync_id
    company = models.ForeignKey("company.Company", on_delete=models.PROTECT, related_name="test_rides")
    branch = models.ForeignKey("company.Branch", on_delete=models.PROTECT, related_name="test_rides")
    vehicle = models.ForeignKey("fleet.Vehicle", on_delete=models.PROTECT, related_name="test_rides")
    test_no = models.CharField(max_length=30)               # "T..." from the tablet's test counter
    mode = models.CharField(max_length=10, choices=TestRideMode.choices)
    customer_name = models.CharField(max_length=100, blank=True)
    customer_mobile = models.CharField(max_length=20, blank=True)
    # The staff member riding, on a staff test.
    employee = models.ForeignKey("crew.Employee", null=True, blank=True, on_delete=models.PROTECT,
                                 related_name="test_rides")
    allowed_minutes = models.PositiveSmallIntegerField()
    started_at = models.DateTimeField()                      # tablet time
    expected_end_at = models.DateTimeField()                 # started_at + allowed_minutes
    status = models.CharField(max_length=10, choices=TestRideStatus.choices, default=TestRideStatus.ON_TEST)
    ended_at = models.DateTimeField(null=True, blank=True)   # ended, rented or cancelled
    order = models.ForeignKey(Order, null=True, blank=True, on_delete=models.PROTECT, related_name="test_rides")
    device = models.ForeignKey("devices.Device", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    started_by = models.ForeignKey("core.User", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    ended_by = models.ForeignKey("core.User", null=True, blank=True, on_delete=models.PROTECT, related_name="+")

    class Meta:
        db_table = "test_ride"
        ordering = ["-started_at"]
        constraints = [
            models.UniqueConstraint(fields=["company", "test_no"], name="uniq_test_no_per_company"),
            # A vehicle is on one test at a time.
            models.UniqueConstraint(fields=["vehicle"], condition=models.Q(status=TestRideStatus.ON_TEST),
                                    name="uniq_open_test_ride_per_vehicle"),
            models.CheckConstraint(
                condition=~models.Q(mode=TestRideMode.CUSTOMER) | (~models.Q(customer_name="")
                                                                  & ~models.Q(customer_mobile="")),
                name="test_ride_customer_named",
            ),
            # A staff test names its employee; a customer test has none.
            models.CheckConstraint(
                condition=(models.Q(mode=TestRideMode.STAFF, employee__isnull=False)
                           | models.Q(mode=TestRideMode.CUSTOMER, employee__isnull=True)),
                name="test_ride_staff_employee",
            ),
            models.CheckConstraint(
                condition=(models.Q(status=TestRideStatus.ON_TEST, ended_at__isnull=True, order__isnull=True)
                           | models.Q(status=TestRideStatus.RENTED, ended_at__isnull=False, order__isnull=False)
                           | models.Q(status__in=[TestRideStatus.ENDED, TestRideStatus.CANCELLED],
                                      ended_at__isnull=False, order__isnull=True)),
                name="test_ride_status_consistent",
            ),
        ]
        indexes = [
            models.Index(fields=["branch", "started_at"], name="test_ride_branch_started"),
            models.Index(fields=["company", "started_at"], name="test_ride_company_started"),
        ]

    def __str__(self):
        return self.test_no


class HoldRelease(models.TextChoices):
    """Why a cart hold ended (apps/rental/holds.py)."""

    REMOVED = "removed", "Removed from the cart"
    CLEARED = "cleared", "Cart cleared"
    BOOKED = "booked", "Booked"
    EXPIRED = "expired", "Expired"
    LOGOUT = "logout", "Tablet signed out"


class VehicleHold(TimeStampedModel):
    """A vehicle in one operator tablet's cart at a multi-device station
    (apps/rental/holds.py). While it is live no other tablet there can cart or
    book that vehicle.

    Owner, 18 Nov 2026: multi-device stations only (Branch.is_multi_device);
    10 minutes from the tablet's last cart call; booking by another tablet is
    refused. No legacy counterpart -- the legacy had no cart.

    Live = not released, not expired, its session still signed in. Expired and
    signed-out holds are released lazily (holds.release_stale), so the unique
    index below holds one open row per vehicle."""

    id = models.UUIDField(primary_key=True, editable=False)    # the tablet's sync_id
    company = models.ForeignKey("company.Company", on_delete=models.PROTECT, related_name="+")
    branch = models.ForeignKey("company.Branch", on_delete=models.PROTECT, related_name="+")
    vehicle = models.ForeignKey("fleet.Vehicle", on_delete=models.PROTECT, related_name="holds")
    device = models.ForeignKey("devices.Device", on_delete=models.PROTECT, related_name="+")
    session = models.ForeignKey("portal.AppSession", on_delete=models.PROTECT, related_name="+")
    user = models.ForeignKey("core.User", on_delete=models.PROTECT, related_name="+")
    device_added_at = models.DateTimeField(null=True, blank=True)   # tablet time, for the record
    added_at = models.DateTimeField()                               # server time
    expires_at = models.DateTimeField()                             # server time
    released_at = models.DateTimeField(null=True, blank=True)
    release_reason = models.CharField(max_length=10, choices=HoldRelease.choices, blank=True)

    class Meta:
        db_table = "vehicle_hold"
        ordering = ["added_at"]
        constraints = [
            # One open hold per vehicle.
            models.UniqueConstraint(fields=["vehicle"], condition=models.Q(released_at__isnull=True),
                                    name="uniq_open_hold_per_vehicle"),
            models.CheckConstraint(
                condition=(models.Q(released_at__isnull=True, release_reason="")
                           | models.Q(released_at__isnull=False) & ~models.Q(release_reason="")),
                name="vehicle_hold_release_consistent",
            ),
        ]
        indexes = [
            models.Index(fields=["branch", "released_at"], name="vehicle_hold_branch_open"),
            models.Index(fields=["session", "released_at"], name="vehicle_hold_session_open"),
        ]

    def __str__(self):
        return f"{self.vehicle_id} held by device {self.device_id}"


class SuspenseKind(models.TextChoices):
    EXCESS = "excess", "Excess"
    SHORT = "short", "Short"


class SuspenseStatus(models.TextChoices):
    OPEN = "open", "Open"
    RESOLVED = "resolved", "Resolved"
    CANCELLED = "cancelled", "Cancelled"


class SuspenseEntry(TimeStampedModel):
    """A collection difference the field team could not put against an order
    (owner, 26 Nov 2026; apps/rental/suspense.py): a branch's cash came in
    short or in excess by `amount` on its business day `entry_date`. The
    suspected orders are optional -- they may not know which order it was.

    The admin team investigates and fixes it by hand, outside this screen, then
    marks the entry Resolved; resolving is a label only and changes no order
    or invoice. Entries are edited while Open and never deleted -- Cancel.
    New: the legacy had no such record."""

    id = models.UUIDField(primary_key=True, editable=False)
    company = models.ForeignKey("company.Company", on_delete=models.PROTECT, related_name="+")
    branch = models.ForeignKey("company.Branch", on_delete=models.PROTECT, related_name="suspense_entries")
    entry_date = models.DateField()                                  # the collection's business day
    kind = models.CharField(max_length=10, choices=SuspenseKind.choices)
    amount = models.DecimalField(**MONEY)                            # always positive; `kind` gives the sign
    suspected_orders = models.ManyToManyField(Order, blank=True, related_name="suspense_entries")
    remarks = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=SuspenseStatus.choices, default=SuspenseStatus.OPEN)
    resolved_by = models.ForeignKey("core.User", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    resolved_at = models.DateTimeField(null=True, blank=True)
    resolution_remarks = models.TextField(blank=True)
    cancelled_by = models.ForeignKey("core.User", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancel_reason = models.TextField(blank=True)
    # The bill made from it, when "Add as a bill" was ticked (owner, 18 Dec 2026):
    # an Excess entry with no suspected order, resolved by making that bill.
    bill = models.OneToOneField(Order, null=True, blank=True, on_delete=models.PROTECT, related_name="suspense_entry")

    class Meta:
        db_table = "suspense_entry"
        ordering = ["-entry_date", "-created_on"]
        constraints = [
            models.CheckConstraint(condition=models.Q(amount__gt=0), name="suspense_amount_positive"),
            models.CheckConstraint(
                condition=(models.Q(status="resolved", resolved_at__isnull=False)
                           | ~models.Q(status="resolved") & models.Q(resolved_at__isnull=True)),
                name="suspense_resolved_consistent",
            ),
            models.CheckConstraint(
                condition=(models.Q(status="cancelled", cancelled_at__isnull=False) & ~models.Q(cancel_reason="")
                           | ~models.Q(status="cancelled") & models.Q(cancelled_at__isnull=True)),
                name="suspense_cancelled_consistent",
            ),
            models.CheckConstraint(
                condition=models.Q(bill__isnull=True) | models.Q(kind="excess", status="resolved"),
                name="suspense_bill_only_excess_resolved",
            ),
        ]
        indexes = [
            models.Index(fields=["company", "entry_date"], name="suspense_company_date"),
            models.Index(fields=["status"], name="suspense_status"),
        ]

    def __str__(self):
        return f"{self.get_kind_display()} {self.amount} at {self.branch_id} on {self.entry_date}"

    @property
    def signed_amount(self):
        """Excess as +, Short as -."""
        return self.amount if self.kind == SuspenseKind.EXCESS else -self.amount


class SuspenseBillCounter(models.Model):
    """The last suspense bill number used at a branch (owner, 18 Dec 2026): bills
    are SUS + the branch's bill prefix + this number, six digits. One per branch,
    taken under select_for_update; never reset."""

    branch = models.OneToOneField("company.Branch", primary_key=True, on_delete=models.PROTECT, related_name="+")
    last_number = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "suspense_bill_counter"

    def __str__(self):
        return f"{self.branch_id}: {self.last_number}"
