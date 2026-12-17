"""The package form's JSON, both ways.

parse() turns what the browser posts into an PackageSpec plus the identifiers
the service needs (meta), reporting format problems in the message modal's
shape (same apps.fare.pricing.Issue that Fare's own payload.py uses).
serialise() turns a saved package back into the same JSON, for the edit screen.

The shape:

  {pk, company, package_code, package_name, level, branches, location,
   valid_from, valid_to, promotion_for,
   lower_value, upper_value, promotion_type, include_regular_discounts,
   all_items_mandatory, time_slab_applicable,
   free_item_selectable, free_items_selectable_count, is_active,
   items:            [{key, id, vehicle_type, package_minutes, value, is_free}],
   selectable_items: [{key, id, vehicle_type, package_minutes}],
   time_slabs:       [{key, id, kind, weekdays, on_date, from, to}]}

Redesign, 1 Dec 2026 (owner): branches is a list (Branch Wise); free items
are Promotion Item rows with is_free (Quantity only, value = free quantity);
the selectable list is separate (Quantity only, up to N rows); time slabs
carry times only. A slab's *when* is a fare rule's (owner, 7 Dec 2026): every
day, selected weekdays (Monday=0 ... Sunday=6) or one date.

Dates are ISO, times "HH:MM", money a decimal string. `key` names a row in
messages: "i12"/"s3"/"t7" for saved rows, anything else for new ones. There
is no lock_version -- Package doesn't carry one (models.py's own note on why).
"""

import datetime
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from apps.fare.models import (
    PackageLevel,
    PromotionFor,
    PromotionType,
    RuleKind,
)
from apps.fare.pricing import Issue
from core import money

MAX_MINUTES = 1440
TIME = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
WHOLE = re.compile(r"^\d+$")
AMOUNT = re.compile(r"^-?\d+(\.\d+)?$")
MAX_MONEY = Decimal("9999999999.999")
CENTS = Decimal("0.001")          # money to the 3rd decimal (7 Oct 2026)
ZERO_PRICE = ("A package price of 0 makes the ride free. Enter a price, or use a Quantity "
              "promotion with a free item.")
NEEDS_FREE = "A Quantity promotion needs a free item: add one, or turn on Free Item Selectable."


@dataclass(frozen=True)
class ItemRow:
    key: str
    vehicle_type: int
    package_minutes: int
    value: Decimal | None
    is_free: bool = False


@dataclass(frozen=True)
class SelectableRow:
    key: str
    vehicle_type: int
    package_minutes: int


@dataclass(frozen=True)
class TimeSlabRow:
    key: str
    kind: str
    weekdays: frozenset
    on_date: datetime.date | None
    start: datetime.time
    end: datetime.time


@dataclass
class PackageSpec:
    package_code: str
    package_name: str
    level: str
    branches: tuple
    location: int | None
    valid_from: datetime.date
    valid_to: datetime.date
    promotion_for: str
    lower_value: Decimal
    upper_value: Decimal
    promotion_type: str
    all_items_mandatory: bool
    time_slab_applicable: bool
    free_item_selectable: bool
    free_items_selectable_count: int | None
    include_regular_discounts: bool
    items: tuple
    selectable_items: tuple
    time_slabs: tuple


@dataclass
class Parsed:
    spec: PackageSpec | None
    errors: list
    meta: dict = field(default_factory=dict)


class _Reader:
    """Collects every format problem instead of stopping at the first (same
    pattern as apps.fare.payload._Reader)."""

    def __init__(self):
        self.errors = []

    def fail(self, key, where, message, *, missing=False):
        self.errors.append(Issue(key, where, message, missing))
        return None

    def text(self, value, key, where, *, max_length=None, required=True):
        text = str(value or "").strip()
        if required and not text:
            return self.fail(key, where, "This is required.", missing=True)
        if max_length and len(text) > max_length:
            return self.fail(key, where, f"Use at most {max_length} characters.")
        return text

    def whole(self, value, key, where, *, minimum=0, maximum=MAX_MINUTES):
        text = "" if value is None or isinstance(value, bool) else str(value).strip()
        if not WHOLE.match(text):
            return self.fail(key, where, "Enter a whole number, such as 10.", missing=not text)
        number = int(text)
        if not minimum <= number <= maximum:
            return self.fail(key, where, f"Enter {minimum} to {maximum}.")
        return number

    def money(self, value, key, where, *, required=True):
        text = "" if value is None or isinstance(value, bool) else str(value).strip()
        if not text:
            return self.fail(key, where, "Enter an amount, such as 50.00.", missing=True) if required else None
        if not AMOUNT.match(text):
            return self.fail(key, where, "Enter an amount, such as 50.00.")
        try:
            amount = Decimal(text)
        except InvalidOperation:
            return self.fail(key, where, "Enter an amount, such as 50.00.")
        if amount < 0:
            return self.fail(key, where, "The amount cannot be negative.")
        # The company's decimals (core/money.py, CR1): 2 or 3.
        places = money.current_places()
        if money.places_of(amount) > places:
            return self.fail(key, where, f"Use at most {'two' if places == 2 else 'three'} decimal places.")
        if amount > MAX_MONEY:
            return self.fail(key, where, "That amount is too large.")
        return amount.quantize(CENTS)

    def date(self, value, key, where, *, required=True):
        if value in (None, ""):
            return self.fail(key, where, "Pick a date.", missing=True) if required else None
        try:
            return datetime.date.fromisoformat(str(value))
        except ValueError:
            return self.fail(key, where, "Pick a date.")

    def time(self, value, key, where):
        match = TIME.match(str(value or "").strip())
        if not match:
            return self.fail(key, where, "Use a 24-hour time such as 08:30.", missing=not str(value or "").strip())
        return datetime.time(int(match[1]), int(match[2]))

    def choice(self, value, key, where, choices, label):
        if value not in choices:
            return self.fail(key, where, f"Choose {label}.", missing=not value)
        return value

    def vehicle_type(self, value, key, where):
        number = _id(value)
        if number is None:
            return self.fail(key, where, "Choose a vehicle type.", missing=True)
        return number


def _key(row, prefix):
    key = str(row.get("key") or "").strip()
    if key:
        return key
    return f"{prefix}{row.get('id')}" if row.get("id") else ""


def _id(value):
    try:
        return int(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _flag(value):
    return value in (True, "true", "1", 1, "on")


def _items(reader, rows, label, meta, *, quantity, promotion_type=None):
    """Promotion Items. For Quantity: paid rows have no value; free rows
    (is_free) carry the free quantity. Otherwise every row has a value and
    no row may be free."""
    parsed = []
    for index, row in enumerate(rows if isinstance(rows, list) else []):
        if not isinstance(row, dict):
            reader.fail("", label, "A row could not be read.")
            continue
        key = _key(row, "i") or f"item-new-{index}"
        where = f"{label} · row {index + 1}"
        vehicle_type = reader.vehicle_type(row.get("vehicle_type"), key, where)
        package_minutes = reader.whole(row.get("package_minutes"), key, f"{where} · Package", minimum=1)
        is_free = _flag(row.get("is_free"))
        meta["item_ids"][key] = _id(row.get("id"))
        if is_free and not quantity:
            reader.fail(key, f"{where} · Free", "Free items are only for Quantity promotions.")
            continue
        if is_free:
            free_qty = reader.whole(row.get("value"), key, f"{where} · Free Quantity", minimum=1, maximum=999)
            if free_qty is None:
                continue
            value = Decimal(free_qty)
        elif quantity:
            value = None
        else:
            value = reader.money(row.get("value"), key, f"{where} · Value")
            if value is None:
                continue
            # Owner, 7 Dec 2026: a package price of 0 would make the ride free --
            # free rides are a Quantity promotion's free items, not a 0 price.
            if promotion_type == PromotionType.PACKAGE_PRICE and value == 0:
                reader.fail(key, f"{where} · Value", ZERO_PRICE)
                continue
            if promotion_type == PromotionType.PERCENTAGE and value > 100:
                reader.fail(key, f"{where} · Value", "A discount cannot be more than 100%.")
                continue
        if None in (vehicle_type, package_minutes):
            continue
        parsed.append(ItemRow(key, vehicle_type, package_minutes, value, is_free))
    return tuple(parsed)


def _selectable_items(reader, rows, label, meta):
    parsed = []
    for index, row in enumerate(rows if isinstance(rows, list) else []):
        if not isinstance(row, dict):
            reader.fail("", label, "A row could not be read.")
            continue
        key = _key(row, "s") or f"select-new-{index}"
        where = f"{label} · row {index + 1}"
        vehicle_type = reader.vehicle_type(row.get("vehicle_type"), key, where)
        package_minutes = reader.whole(row.get("package_minutes"), key, f"{where} · Package", minimum=1)
        meta["selectable_ids"][key] = _id(row.get("id"))
        if None in (vehicle_type, package_minutes):
            continue
        parsed.append(SelectableRow(key, vehicle_type, package_minutes))
    return tuple(parsed)


DAY_SHORT = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
UAE_ORDER = (6, 0, 1, 2, 3, 4, 5)              # Sunday first, as the screens list days


def slab_when(row):
    """"Every day" / "Sun, Mon" / "9 Dec 2026 (Wed)" -- the fare screen's wording."""
    if row.kind == RuleKind.SINGLE_DATE:
        return f"{row.on_date.day} {row.on_date:%b %Y} ({DAY_SHORT[row.on_date.weekday()]})"
    if row.kind == RuleKind.SELECTED_DAYS:
        return ", ".join(DAY_SHORT[d] for d in UAE_ORDER if d in row.weekdays)
    return "Every day"


def _days_of(row):
    """The weekdays a slab can fall on (a single date: its own weekday)."""
    if row.kind == RuleKind.EVERY_DAY:
        return frozenset(range(7))
    if row.kind == RuleKind.SINGLE_DATE:
        return frozenset({row.on_date.weekday()})
    return row.weekdays


def slabs_clash(a, b):
    """Two slabs that can apply on the same day at overlapping times (owner,
    7 Dec 2026: the same date or day may not be added twice). Two single
    dates clash only on the same date."""
    if not (a.start < b.end and b.start < a.end):
        return False
    if a.kind == RuleKind.SINGLE_DATE and b.kind == RuleKind.SINGLE_DATE:
        return a.on_date == b.on_date
    return bool(_days_of(a) & _days_of(b))


def _time_slabs(reader, rows, label, meta, valid_from=None, valid_to=None):
    parsed = []
    for index, row in enumerate(rows if isinstance(rows, list) else []):
        if not isinstance(row, dict):
            reader.fail("", label, "A row could not be read.")
            continue
        key = _key(row, "t") or f"slab-new-{index}"
        where = f"{label} · row {index + 1}"
        meta["time_slab_ids"][key] = _id(row.get("id"))
        kind = row.get("kind")
        if kind not in RuleKind.values:
            reader.fail(key, f"{where} · When", "Choose when this applies.", missing=not kind)
            continue
        weekdays, bad_day = set(), False
        if kind == RuleKind.SELECTED_DAYS:
            for day in row.get("weekdays") or []:
                number = _id(day)
                if number is None or not 0 <= number <= 6:
                    bad_day = True
                else:
                    weekdays.add(number)
            if bad_day:
                reader.fail(key, f"{where} · Days", "A day could not be read.")
            elif not weekdays:
                reader.fail(key, f"{where} · Days", "Choose at least one day.", missing=True)
        on_date = reader.date(row.get("on_date"), key, f"{where} · Date") if kind == RuleKind.SINGLE_DATE else None
        start = reader.time(row.get("from"), key, f"{where} · From")
        end = reader.time(row.get("to"), key, f"{where} · To")
        if None in (start, end) or bad_day or (kind == RuleKind.SELECTED_DAYS and not weekdays) \
                or (kind == RuleKind.SINGLE_DATE and on_date is None):
            continue
        if end <= start:
            reader.fail(key, f"{where} · To", "End time must be after start time.")
            continue
        if on_date and valid_from and valid_to and not valid_from <= on_date <= valid_to:
            reader.fail(key, f"{where} · Date", "Must be inside the package's dates.")
            continue
        slab = TimeSlabRow(key, kind, frozenset(weekdays), on_date, start, end)
        for number, earlier in enumerate(parsed, start=1):
            if slabs_clash(earlier, slab):
                reader.fail(key, where, f"Overlaps row {_row_no(rows, earlier.key, number)} "
                                        f"({slab_when(earlier)} · {earlier.start:%H:%M}–{earlier.end:%H:%M}).")
                break
        else:
            parsed.append(slab)
    return tuple(parsed)


def _row_no(rows, key, fallback):
    """The 1-based form row that holds `key` (what the user sees in the grid)."""
    for index, row in enumerate(rows):
        if isinstance(row, dict) and (_key(row, "t") or f"slab-new-{index}") == key:
            return index + 1
    return fallback


def parse(data):
    data = data if isinstance(data, dict) else {}
    reader = _Reader()
    meta = {
        "pk": _id(data.get("pk")),
        "company": _id(data.get("company")),
        "is_active": data.get("is_active") not in (False, "false", "0", 0, None),
        "item_ids": {}, "selectable_ids": {}, "time_slab_ids": {},
    }

    package_code = reader.text(data.get("package_code"), "", "Package Code", max_length=30)
    package_name = reader.text(data.get("package_name"), "", "Package Name", max_length=100)

    level = reader.choice(data.get("level"), "", "Package Level", PackageLevel.values, "a promotion level")
    raw_branches = data.get("branches") if isinstance(data.get("branches"), list) else []
    branches = tuple(sorted({b for b in (_id(v) for v in raw_branches) if b}))
    location = _id(data.get("location"))
    if level == PackageLevel.BRANCH and not branches:
        reader.fail("", "Branch", "Choose at least one branch.", missing=True)
    if level == PackageLevel.LOCATION and not location:
        reader.fail("", "Location", "Choose a location.", missing=True)
    if level != PackageLevel.BRANCH:
        branches = ()
    if level != PackageLevel.LOCATION:
        location = None

    valid_from = reader.date(data.get("valid_from"), "", "Valid From")
    valid_to = reader.date(data.get("valid_to"), "", "Valid To")
    if valid_from and valid_to and valid_to < valid_from:
        reader.fail("", "Valid To", "Valid To must be on or after Valid From.")

    promotion_for = reader.choice(data.get("promotion_for"), "", "Promotion For",
                                  PromotionFor.values, "Quantity or Amount")

    lower_value = reader.money(data.get("lower_value"), "", "Lower Promotion Value")
    upper_value = reader.money(data.get("upper_value"), "", "Upper Promotion Value")
    if lower_value is not None and upper_value is not None and upper_value < lower_value:
        reader.fail("", "Upper Promotion Value", "Upper value must be at or above the lower value.")

    promotion_type = reader.choice(data.get("promotion_type"), "", "Promotion Type",
                                   PromotionType.values, "a promotion type")

    quantity = promotion_type == PromotionType.QUANTITY
    include_regular_discounts = _flag(data.get("include_regular_discounts"))
    time_slab_applicable = _flag(data.get("time_slab_applicable"))

    items = _items(reader, data.get("items"), "Promotion Items", meta, quantity=quantity,
                   promotion_type=promotion_type)
    if not [row for row in items if not row.is_free]:
        reader.fail("", "Promotion Items", "Add at least one promotion item.", missing=True)
    has_free = any(row.is_free for row in items)
    # Only meaningful with free rows; otherwise kept off.
    all_items_mandatory = quantity and has_free and _flag(data.get("all_items_mandatory"))

    # Free Item Selectable: Quantity only, its own list, up to N rows chosen.
    free_item_selectable = quantity and _flag(data.get("free_item_selectable"))
    selectable_items, selectable_count = (), None
    if free_item_selectable:
        selectable_items = _selectable_items(reader, data.get("selectable_items"), "Free Item Selectable", meta)
        if not selectable_items:
            reader.fail("", "Free Item Selectable", "Add at least one selectable free item.", missing=True)
        selectable_count = reader.whole(data.get("free_items_selectable_count"), "",
                                        "No. of Free Items Selectable", minimum=1, maximum=99)
        if selectable_count and selectable_items and selectable_count > len(selectable_items):
            reader.fail("", "No. of Free Items Selectable",
                        f"Cannot be more than the {len(selectable_items)} item(s) listed.")
            selectable_count = None

    # Owner, 7 Dec 2026: a Quantity promotion gives something free -- a free
    # row or a selectable list. Without either it would give nothing.
    if quantity and items and not has_free and not free_item_selectable:
        reader.fail("", "Promotion Items", NEEDS_FREE, missing=True)

    time_slabs = ()
    if time_slab_applicable:
        time_slabs = _time_slabs(reader, data.get("time_slabs"), "Time Slab", meta, valid_from, valid_to)
        if not time_slabs:
            reader.fail("", "Time Slab", "Add at least one time slab.", missing=True)

    required = (package_code, package_name, level, valid_from, valid_to, promotion_for,
                lower_value, upper_value, promotion_type)
    if (None in required or not items or reader.errors
            or (free_item_selectable and (not selectable_items or selectable_count is None))):
        return Parsed(None, reader.errors, meta)

    spec = PackageSpec(
        package_code=package_code, package_name=package_name, level=level, branches=branches, location=location,
        valid_from=valid_from, valid_to=valid_to, promotion_for=promotion_for,
        lower_value=lower_value, upper_value=upper_value, promotion_type=promotion_type,
        all_items_mandatory=all_items_mandatory, time_slab_applicable=time_slab_applicable,
        free_item_selectable=free_item_selectable, free_items_selectable_count=selectable_count,
        include_regular_discounts=include_regular_discounts,
        items=items, selectable_items=selectable_items, time_slabs=time_slabs,
    )
    return Parsed(spec, reader.errors, meta)


# -- Saved package -> JSON -----------------------------------------------------------------


def _item_json(row):
    if row.is_free:
        value = str(int(row.value))                  # the free quantity, a whole number
    else:
        value = str(row.value) if row.value is not None else None
    return {"key": f"i{row.pk}", "id": row.pk, "vehicle_type": row.vehicle_type_id,
            "package_minutes": row.package_minutes, "value": value, "is_free": row.is_free}


def _selectable_json(row):
    return {"key": f"s{row.pk}", "id": row.pk, "vehicle_type": row.vehicle_type_id,
            "package_minutes": row.package_minutes}


def _time_slab_json(row):
    return {
        "key": f"t{row.pk}", "id": row.pk, "kind": row.kind, "weekdays": sorted(row.weekdays),
        "on_date": row.on_date.isoformat() if row.on_date else "",
        "from": row.from_time.strftime("%H:%M"), "to": row.to_time.strftime("%H:%M"),
    }


def serialise(package):
    """A saved package in parse()'s shape. Expects branches/items/
    selectable_items/time_slabs prefetched (package_services.with_children)."""
    return {
        "pk": package.pk, "company": package.company_id, "package_code": package.package_code,
        "package_name": package.package_name,
        "level": package.level, "branches": sorted(b.pk for b in package.branches.all()),
        "location": package.location_id,
        "valid_from": package.valid_from.isoformat(), "valid_to": package.valid_to.isoformat(),
        "promotion_for": package.promotion_for,
        "lower_value": str(package.lower_value), "upper_value": str(package.upper_value),
        "promotion_type": package.promotion_type,
        "include_regular_discounts": package.include_regular_discounts,
        "all_items_mandatory": package.all_items_mandatory,
        "time_slab_applicable": package.time_slab_applicable,
        "free_item_selectable": package.free_item_selectable,
        "free_items_selectable_count": package.free_items_selectable_count,
        "is_active": package.is_active,
        "items": [_item_json(r) for r in package.items.all()],
        "selectable_items": [_selectable_json(r) for r in package.selectable_items.all()],
        "time_slabs": [_time_slab_json(r) for r in package.time_slabs.all()],
    }
