"""Discount Card rules. Views only translate HTTP.

save_card_discount() -- the Card Discount page's one post: the discount, its
day rows and its time windows, checked together and written in one transaction.
decide_claim() -- an approver's Approve / Reject on a pending claim.
card_usage() -- a customer's redemptions of the discounts usable today (device API).
request_approval() / cancel_pending_for_order() -- the approval request's life.
redeem_for_order() / cancel_unused_for_order() -- the order's settlement.
"""

import datetime
from decimal import Decimal, InvalidOperation

from django.db import IntegrityError, transaction
from django.db.models import F, Value
from django.db.models.functions import Coalesce
from django.utils import timezone

from apps.company.models import WeekDay
from apps.company.scoping import companies_for
from apps.discount.models import (
    CardDiscount,
    CardDiscountClaim,
    CardDiscountDay,
    CardDiscountWindow,
    ClaimStatus,
    FareBasis,
    UsageType,
)
from apps.discount.scoping import card_discounts_for, card_grades_for
from apps.notifications import services as notifications
from apps.notifications.models import Action
from apps.photos import services as photo_services
from apps.photos.models import PhotoPurpose
from apps.rental import station_sync
from apps.rental.counted import counted
from apps.rental.models import (
    REPLACED_NOTE,
    Customer,
    DecisionChannel,
    Order,
    OrderRequest,
    OrderRequestKind,
    OrderRequestStatus,
    OrderStatus,
)
from core.ids import uuid7
from core.timezones import business_date_for, zone_for

# The four options the screen shows (legacy RMSCardPromotionType), stored as
# two fields: (value, label, requires_approval, fare_basis).
PROMOTIONS = [
    ("auto_base", "Automatic – Base Fare", False, FareBasis.BASE),
    ("auto_full", "Automatic – Full Fare", False, FareBasis.FULL),
    ("approval_base", "Approval – Base Fare", True, FareBasis.BASE),
    ("approval_full", "Approval – Full Fare", True, FareBasis.FULL),
]
_PROMOTION = {value: (approval, basis) for value, _, approval, basis in PROMOTIONS}

OVERLAP = "Another active discount covers these dates for this grade."
MAX_LIMIT = 32767


class Invalid(Exception):
    def __init__(self, errors):
        super().__init__("; ".join(e["message"] for e in errors))
        self.errors = errors


class NotFound(Exception):
    pass


def promotion_of(discount):
    for value, _, approval, basis in PROMOTIONS:
        if discount.requires_approval == approval and discount.fare_basis == basis:
            return value
    return ""


def _date(value):
    try:
        return datetime.date.fromisoformat(value) if value else None
    except (TypeError, ValueError):
        return None


def _percent(value):
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    if not number.is_finite() or number <= 0 or number > 100 or number != number.quantize(Decimal("0.01")):
        return None
    return number


def _parse(user, data, errors):
    def error(field, message):
        errors.append({"field": field, "message": message})

    if user.sees_every_company:
        company = companies_for(user).filter(pk=data.get("company") or 0).first()
        if company is None:
            error("Company", "Choose a company.")
    else:
        company = user.company

    grade = card_grades_for(user).select_related("card_type").filter(pk=data.get("card_grade") or 0).first()
    if grade is None:
        error("Card Grade", "Choose a card grade.")
    elif company is not None and grade.company_id != company.pk:
        error("Card Grade", "Choose a card grade of this company.")
    elif str(data.get("card_type") or "") != str(grade.card_type_id):
        error("Card Grade", "This grade is not of the chosen card type.")

    valid_from, valid_to = _date(data.get("valid_from")), _date(data.get("valid_to"))
    if valid_from is None:
        error("From Date", "Choose a date.")
    if valid_to is None:
        error("To Date", "Choose a date.")
    if valid_from and valid_to and valid_to < valid_from:
        error("To Date", "Must be on or after From Date.")

    # "all" -- one % every day; "per_day" -- a % per chosen day; "none" -- no
    # day %, the time windows only (owner, 15 Dec 2026). Without day_mode the
    # older all_days flag decides.
    day_mode = data.get("day_mode") or ("all" if data.get("all_days") else "per_day")
    days = {}
    if day_mode == "all":
        percent = _percent(data.get("all_days_percent"))
        if percent is None:
            error("All Days", "Enter a discount between 0.01 and 100.")
        else:
            days = {day: percent for day in WeekDay.values}
    elif day_mode == "per_day":
        for row in data.get("days") or []:
            day = row.get("weekday") if isinstance(row, dict) else None
            if day not in WeekDay.values or day in days:
                continue
            percent = _percent(row.get("percent"))
            if percent is None:
                error(WeekDay(day).label, "Enter a discount between 0.01 and 100.")
            else:
                days[day] = percent

    windows = _parse_windows(data.get("windows"), error)
    if (not days and not windows and not any(e["field"] in WeekDay.labels for e in errors)
            and not any(e["field"] in ("All Days", "Time windows") for e in errors)):
        if day_mode == "none":
            error("Time windows", "Add at least one time window.")
        else:
            error("Days", "Choose all days or at least one day.")

    promotion = _PROMOTION.get(data.get("promotion"))
    if promotion is None:
        error("Promotion Type", "Choose a promotion type.")

    usage_type = data.get("usage_type")
    usage_limit = None
    if usage_type not in UsageType.values:
        error("Usage Type", "Choose a usage type.")
    elif usage_type != UsageType.ONE_TIME:
        try:
            usage_limit = int(data.get("usage_limit"))
        except (TypeError, ValueError):
            usage_limit = None
        if usage_limit is None or not 1 <= usage_limit <= MAX_LIMIT:
            error("Usage Type", "Enter how many times, 1 or more.")

    return {
        "company": company, "card_grade": grade, "valid_from": valid_from, "valid_to": valid_to,
        "requires_approval": promotion[0] if promotion else False,
        "fare_basis": promotion[1] if promotion else "",
        "usage_type": usage_type, "usage_limit": usage_limit,
        "is_active": bool(data.get("is_active", True)),
    }, days, windows


def _time(value):
    """HH:MM, 24-hour."""
    try:
        parsed = datetime.datetime.strptime(str(value), "%H:%M").time()
    except (TypeError, ValueError):
        return None
    return parsed


def _hhmm(value):
    return value.strftime("%H:%M")


def window_days_label(weekdays):
    """Mon–Fri, Every day, Mon · Wed · Sat."""
    days = sorted(set(weekdays))
    if days == list(WeekDay.values):
        return "Every day"
    short = [WeekDay(d).label[:3] for d in days]
    if len(days) >= 3 and days == list(range(days[0], days[-1] + 1)):
        return f"{short[0]}–{short[-1]}"
    return " · ".join(short)


def _parse_windows(rows, error):
    """The posted windows, each {id?, weekdays, from_time, to_time, percent},
    checked one by one and then for overlaps on a shared weekday."""
    field = "Time windows"
    windows = []
    for number, row in enumerate(rows or [], start=1):
        if not isinstance(row, dict):
            error(field, f"Window {number}: not readable.")
            continue
        weekdays = row.get("weekdays")
        if (not isinstance(weekdays, list) or not weekdays
                or any(not isinstance(d, int) or isinstance(d, bool) or d not in WeekDay.values for d in weekdays)
                or len(set(weekdays)) != len(weekdays)):
            error(field, f"Window {number}: choose at least one day.")
            continue
        start, end = _time(row.get("from_time")), _time(row.get("to_time"))
        if start is None or end is None:
            error(field, f"Window {number}: enter From and To as HH:MM.")
            continue
        if end <= start:
            error(field, f"Window {number}: To must be after From (no window runs past midnight).")
            continue
        percent = _percent(row.get("percent"))
        if percent is None:
            error(field, f"Window {number}: enter a discount between 0.01 and 100.")
            continue
        try:
            pk = int(row["id"]) if row.get("id") not in (None, "") else None
        except (TypeError, ValueError):
            pk = None
        windows.append({"id": pk, "weekdays": sorted(weekdays), "from_time": start, "to_time": end,
                        "discount_percent": percent})

    for i, a in enumerate(windows):
        for b in windows[i + 1:]:
            shared = sorted(set(a["weekdays"]) & set(b["weekdays"]))
            if shared and a["from_time"] < b["to_time"] and b["from_time"] < a["to_time"]:
                error(field, f"{window_days_label(shared)} {_hhmm(a['from_time'])}–{_hhmm(a['to_time'])} "
                             f"overlaps {_hhmm(b['from_time'])}–{_hhmm(b['to_time'])}.")
    return windows


def _save_windows(discount, windows):
    """Update posted windows by id, create new ones, delete the rest -- an
    unchanged window keeps its id (a device may send it back on a claim)."""
    existing = {w.pk: w for w in discount.windows.all()}
    kept = []
    for row in windows:
        window = existing.get(row["id"]) or CardDiscountWindow(card_discount=discount)
        for name in ("weekdays", "from_time", "to_time", "discount_percent"):
            setattr(window, name, row[name])
        window.save()
        kept.append(window.pk)
    discount.windows.exclude(pk__in=kept).delete()


def save_card_discount(user, data):
    """Create or update one discount with its days. Raises Invalid (every
    problem at once) or NotFound."""
    pk = data.get("pk") or None
    discount = None
    if pk:
        discount = card_discounts_for(user).filter(pk=pk).first()
        if discount is None:
            raise NotFound()

    errors = []
    values, days, windows = _parse(user, data, errors)
    if errors:
        raise Invalid(errors)

    if values["is_active"]:
        overlapping = CardDiscount.objects.filter(
            card_grade=values["card_grade"], is_active=True,
            valid_from__lte=values["valid_to"], valid_to__gte=values["valid_from"],
        )
        if discount is not None:
            overlapping = overlapping.exclude(pk=discount.pk)
        if overlapping.exists():
            raise Invalid([{"field": "From Date", "message": OVERLAP}])

    discount = discount or CardDiscount(created_by=user)
    for field, value in values.items():
        setattr(discount, field, value)
    discount.modified_by = user
    try:
        with transaction.atomic():
            discount.save()
            discount.days.all().delete()
            CardDiscountDay.objects.bulk_create(
                CardDiscountDay(card_discount=discount, weekday=day, discount_percent=percent)
                for day, percent in sorted(days.items())
            )
            _save_windows(discount, windows)
    except IntegrityError:
        # Another save covering the same dates landed first.
        raise Invalid([{"field": "From Date", "message": OVERLAP}]) from None
    return discount


# -- Claims ------------------------------------------------------------------------


class NotPending(Exception):
    pass


def decide_claim(user, claim, approve, remarks="", channel=DecisionChannel.WEB):
    """Approve or reject a pending claim -- on the web, or in the manager app
    (`channel`). Anything else is already decided."""
    with transaction.atomic():
        # The order first, the way the settle and a complimentary approval take
        # it, so a decision and those take turns.
        Order.objects.select_for_update().filter(pk=claim.order_id).first()
        claim = type(claim).objects.select_for_update().get(pk=claim.pk)
        if claim.status != ClaimStatus.PENDING:
            raise NotPending()
        if approve and OrderRequest.objects.filter(order_id=claim.order_id, kind=OrderRequestKind.COMPLIMENTARY,
                                                   status=OrderRequestStatus.APPROVED).exists():
            raise DiscountRefused(*COMPLIMENTARY_APPROVED)
        claim.status = ClaimStatus.APPROVED if approve else ClaimStatus.REJECTED
        claim.decided_at = timezone.now()
        claim.decided_by = user
        claim.remarks = (remarks or "").strip()[:255]
        claim.modified_by = user
        claim.decided_channel = channel
        claim.save(update_fields=["status", "decided_at", "decided_by", "remarks", "decided_channel",
                                  "modified_by", "modified_on"])
        notifications.notify(claim, Action.APPROVED if approve else Action.REJECTED)
        station_sync.request_changed(claim, Action.APPROVED if approve else Action.REJECTED)
    return claim


def revoke_claim(user, claim, note, channel=DecisionChannel.WEB):
    """Take an approved claim back before the bill uses it (owner, 30 Oct 2026),
    on the web or in the manager app. The reason is optional (owner, 3 Nov 2026). The tablet sees
    `revoked` in approval/status and is told; a settle naming it is then
    refused (card_discount_revoked). Pattern: rental.requests.revoke."""
    note = (note or "").strip()[:255]
    with transaction.atomic():
        claim = type(claim).objects.select_for_update().select_related("order").get(pk=claim.pk)
        if claim.status != ClaimStatus.APPROVED:
            raise DiscountRefused("claim_not_approved", "Only an approved request can be revoked.", 409)
        if claim.order.status != OrderStatus.ACTIVE:
            raise DiscountRefused("order_closed", "This order is already completed or cancelled.", 409)
        claim.status = ClaimStatus.REVOKED
        claim.revoked_by, claim.revoked_channel, claim.revoked_at = user, channel, timezone.now()
        claim.revoke_note, claim.modified_by = note, user
        claim.save(update_fields=["status", "revoked_by", "revoked_channel", "revoked_at", "revoke_note",
                                  "modified_by", "modified_on"])
        notifications.notify(claim, Action.REVOKED)
        station_sync.request_changed(claim, Action.REVOKED)
    return claim


# -- Customer card usage (apps/discount/api.py::CardUsageView) ---------------------


class DiscountRefused(Exception):
    """code/message/status for the envelope."""

    def __init__(self, code, message, status):
        super().__init__(code)
        self.code, self.message, self.status = code, message, status


# An approved complimentary replaces every discount (owner, 13 Nov 2026).
COMPLIMENTARY_APPROVED = ("complimentary_approved", "This order is already approved as complimentary.", 409)


def _customer_by_full_number(company, full_number):
    """This company's customer with that full number, not blocked -- or the
    refusal the device reads."""
    customer = Customer.objects.filter(company=company, mobile_full=full_number).first()
    if customer is None:
        raise DiscountRefused("unknown_customer", "No customer found.", 404)
    if customer.is_blocked:
        raise DiscountRefused("customer_blocked", "The customer is blocked.", 403)
    return customer


def card_usage(company, full_number):
    """(customer, rows) -- one row per discount that can be used today, with the
    customer's redemptions of it as they are: the device applies the usage
    window (day, last 7 days, month, period), so nothing is counted here beyond
    a total.

    Only redeemed claims count -- approved where approval is needed, and applied
    on a closed bill. Redemptions before a discount's From Date are its
    predecessor's business, not this one's.
    """
    customer = _customer_by_full_number(company, full_number)

    zone = zone_for(company)
    today = business_date_for(company)
    discounts = list(
        CardDiscount.objects
        .filter(company=company, is_active=True, valid_from__lte=today, valid_to__gte=today,
                card_grade__is_active=True, card_grade__card_type__is_active=True)
        .select_related("card_grade__card_type")
        .order_by("card_grade__card_type__name", "card_grade__name", "pk")
    )

    def day_start(day):
        return datetime.datetime.combine(day, datetime.time.min, tzinfo=zone)

    redeemed = {discount.pk: [] for discount in discounts}
    if discounts:
        # a use on a cancelled order is given back (apps/rental/counted.py)
        claims = (
            counted(CardDiscountClaim.objects
                    .filter(customer=customer, status=ClaimStatus.REDEEMED, card_discount_id__in=list(redeemed),
                            redeemed_at__gte=day_start(min(d.valid_from for d in discounts))))
            .order_by("redeemed_at")
            .values_list("card_discount_id", "redeemed_at")
        )
        for discount_id, redeemed_at in claims:
            redeemed[discount_id].append(redeemed_at)

    rows = []
    for discount in discounts:
        start = day_start(discount.valid_from)
        times = [moment.astimezone(zone) for moment in redeemed[discount.pk] if moment >= start]
        rows.append((discount, times))
    return customer, rows


# -- Approval request (apps/discount/api.py::ApprovalRequestView) ------------------


def request_approval(session, values):
    """A pending claim for an approval-mode card discount on one order.
    Returns (claim, created): created is False when this sync_id was already
    stored, and the claim carries its current status.

    The bill figures are the device's, stored as sent. Beyond the lookups:
    one pending request per order at a time, and none while the order has a
    manager discount request waiting or approved (apps/rental/requests.py) --
    the order row is locked so the two never pass each other.
    """
    company = session.branch.company
    sync_id = values["sync_id"]
    existing = CardDiscountClaim.objects.filter(pk=sync_id).first()
    if existing is not None:
        if existing.company_id != company.pk:
            raise DiscountRefused("sync_id_conflict", "That sync_id is already used.", 409)
        return existing, False

    with transaction.atomic():
        return _request_approval(session, values, company, sync_id)


def window_fields(discount, window_id):
    """The claim's window FK and copied times, for the window `window_id` of
    `discount` -- all None when no id was sent or it is not this discount's
    (a stale cache never blocks a bill)."""
    window = (CardDiscountWindow.objects.filter(pk=window_id, card_discount=discount).first()
              if window_id else None)
    if window is None:
        return {"card_discount_window": None, "window_from_time": None, "window_to_time": None}
    return {"card_discount_window": window, "window_from_time": window.from_time,
            "window_to_time": window.to_time}


def _request_approval(session, values, company, sync_id):
    order = Order.objects.select_for_update().filter(pk=values["order_id"], company=company).first()
    if order is None:
        raise DiscountRefused("unknown_order", "No order with that id.", 404)
    # A card discount stands with a manager discount and under a pending
    # complimentary; only an approved complimentary refuses it (owner, 13 Nov 2026).
    if OrderRequest.objects.filter(order=order, kind=OrderRequestKind.COMPLIMENTARY,
                                   status=OrderRequestStatus.APPROVED).exists():
        raise DiscountRefused(*COMPLIMENTARY_APPROVED)
    customer = _customer_by_full_number(company, values["full_number"])
    discount = (CardDiscount.objects.select_related("card_grade__card_type")
                .filter(pk=values["card_discount_id"], company=company).first())
    if discount is None:
        raise DiscountRefused("unknown_card_discount", "No card discount with that id.", 404)
    if not discount.requires_approval:
        raise DiscountRefused("approval_not_needed", "This card discount needs no approval.", 400)
    if CardDiscountClaim.objects.filter(order=order, status=ClaimStatus.PENDING).exists():
        raise DiscountRefused("request_pending", "This order already has a pending approval request.", 409)
    photo = None
    if values.get("card_photo_id"):
        try:
            photo = photo_services.attachable(values["card_photo_id"], company, PhotoPurpose.CARD_DISCOUNT)
        except photo_services.PhotoRefused as refusal:
            raise DiscountRefused(refusal.code, refusal.message, refusal.status) from None

    claim = CardDiscountClaim(
        id=sync_id, company=company, card_discount=discount,
        card_type=discount.card_grade.card_type, card_grade=discount.card_grade,
        fare_basis=discount.fare_basis, requires_approval=True,
        customer=customer, customer_name=customer.full_name, mobile_full=customer.mobile_full,
        card_number=values.get("card_number") or "", card_photo=values.get("card_photo") or "", photo=photo,
        request_remarks=values.get("remarks") or "",
        order=order, bill_amount=values["bill_amount"], discount_percent=values["discount_percent"],
        discount_amount=values["discount_amount"], net_amount=values["net_amount"],
        branch=session.branch, requested_by=session.user,
        rms_installation_id=session.device.installation_id if session.device_id else "",
        device=session.device,
        status=ClaimStatus.PENDING, requested_at=values["requested_at"],
        **window_fields(discount, values.get("card_discount_window_id")),
        created_by=session.user, modified_by=session.user,
    )
    try:
        with transaction.atomic():
            claim.save(force_insert=True)
    except IntegrityError:
        # Lost a race: the same sync_id, or another pending request for this order.
        raced = CardDiscountClaim.objects.filter(pk=sync_id).first()
        if raced is not None:
            return raced, False
        raise DiscountRefused("request_pending", "This order already has a pending approval request.", 409) \
            from None
    if photo is not None:
        photo_services.mark_attached(photo)
    notifications.notify(claim, Action.RAISED)
    station_sync.request_changed(claim, Action.RAISED, device=session.device)
    return claim, True


def cancel_pending_for_order(order, now=None):
    """The order was billed while its approval request was still pending: the
    request is cancelled. For the order-close / billing API (not built yet)."""
    return CardDiscountClaim.objects.filter(order=order, status=ClaimStatus.PENDING).update(
        status=ClaimStatus.CANCELLED, decided_at=now or timezone.now(), modified_on=timezone.now(),
    )


# -- At settlement (apps/rental/services.py::settle_order) ---------------------------


class RedeemRefused(Exception):
    """The discount named at settle cannot be applied. `code` is one of the
    order API's refusals (unknown_card_claim, card_discount_revoked,
    card_claim_not_approved, unknown_card_discount)."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def redeem_for_order(session, order, discount, *, at, bill_amount, net_amount):
    """The card discount the tablet applied to `order`'s bill, redeemed.
    Returns the claim.

    An approval-mode discount names its approved claim (`request_sync_id`), which
    becomes redeemed. An automatic one names the discount
    (`card_discount_id`): there was no request, so a new claim is written,
    redeemed at once -- the claim table is the redemption history the usage
    limits count. Either way the claim's figures become the ones applied.
    Every other claim on the order still pending or approved is cancelled
    (order_lifecycle_design.md 5, decision 5).
    """
    figures = {
        "bill_amount": bill_amount, "discount_percent": discount["discount_percentage"],
        "discount_amount": discount["discount_amount"], "net_amount": net_amount,
    }
    if discount.get("request_sync_id"):
        claim = (CardDiscountClaim.objects.select_for_update()
                 .filter(pk=discount["request_sync_id"], order=order).first())
        if claim is None:
            raise RedeemRefused("unknown_card_claim")
        if claim.status == ClaimStatus.REVOKED:
            if claim.revoke_note != REPLACED_NOTE:
                raise RedeemRefused("card_discount_revoked")
            # Only a complimentary replaced it, and the tablet billed it before
            # it heard (owner, 24 Dec 2026): the bill stands.
            claim.status, claim.revoked_by, claim.revoked_channel = ClaimStatus.APPROVED, None, ""
            claim.revoked_at, claim.revoke_note = None, ""
        if claim.status != ClaimStatus.APPROVED:
            raise RedeemRefused("card_claim_not_approved")
        for field, value in figures.items():
            setattr(claim, field, value)
        claim.status, claim.redeemed_at, claim.modified_by = ClaimStatus.REDEEMED, at, session.user
        claim.save()
    else:
        card = (CardDiscount.objects.select_related("card_grade__card_type")
                .filter(pk=discount["card_discount_id"], company=order.company).first())
        if card is None:
            raise RedeemRefused("unknown_card_discount")
        claim = CardDiscountClaim.objects.create(
            id=uuid7(), company=order.company, card_discount=card, card_type=card.card_grade.card_type,
            card_grade=card.card_grade, fare_basis=card.fare_basis, requires_approval=False,
            customer=order.customer, customer_name=order.customer_name or order.customer.full_name,
            mobile_full=order.customer_mobile or order.customer.mobile_full,
            card_number=discount.get("card_number") or "", order=order, branch=session.branch,
            requested_by=session.user,
            rms_installation_id=session.device.installation_id if session.device_id else "",
            device=session.device,
            status=ClaimStatus.REDEEMED, requested_at=at, redeemed_at=at,
            created_by=session.user, modified_by=session.user, **figures,
            **window_fields(card, discount.get("card_discount_window_id")),
        )
    cancel_unused_for_order(order, keep=claim, now=at)
    return claim


def approved_claims(order):
    """The order's approved card-discount claims -- the ones a settle without a
    card discount leaves unused (it then cancels them). The order's live claims
    are locked, so a claim approved while this settle runs waits for it (then
    finds it billed)."""
    live = list(CardDiscountClaim.objects.select_for_update(of=("self",)).select_related("branch")
                .filter(order=order, status__in=[ClaimStatus.PENDING, ClaimStatus.APPROVED])
                .order_by("-decided_at", "-created_on"))
    return [claim for claim in live if claim.status == ClaimStatus.APPROVED]


def cancel_unused_for_order(order, *, keep=None, now=None):
    """The order was billed: every claim on it still pending, or approved but
    not the one applied (`keep`), is cancelled. Returns how many."""
    now = now or timezone.now()
    unused = CardDiscountClaim.objects.filter(order=order, status__in=[ClaimStatus.PENDING, ClaimStatus.APPROVED])
    if keep is not None:
        unused = unused.exclude(pk=keep.pk)
    # Managers still see the waiting ones; an approved one never used is the tablet's own.
    closing = list(unused.filter(status=ClaimStatus.PENDING).select_related("branch"))
    notifications.notify_all(closing, Action.CLOSED)
    return unused.update(
        status=ClaimStatus.CANCELLED, decided_at=Coalesce(F("decided_at"), Value(now)), modified_on=timezone.now(),
    )


def approval_status(company, order_id):
    """Every card-discount request made against this order of this company,
    newest first (owner, 27 Nov 2026: by order only, no sync_id). An order with
    none gives an empty list; an order of another company, or none, is
    unknown_order."""
    if not Order.objects.filter(pk=order_id, company=company).exists():
        raise DiscountRefused("unknown_order", "No order with that id.", 404)
    return list(CardDiscountClaim.objects.select_related("card_type", "card_grade")
                .filter(order_id=order_id, company=company).order_by("-requested_at", "-created_on"))
