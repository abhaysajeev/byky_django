"""Fares -- what a vehicle type costs, where, and when.

New, not ported: the legacy RmsFareDetails (two rows per vehicle type, no
branch scope) is not migrated; design/fares and offers/fare-schema.md section 7
maps its columns. The design, the precedence and why each rule exists are in
that document; apps.fare.pricing is the code that applies them.

One fare prices one vehicle type for one package time, at company level or for
chosen branches, over a date range. Its own base price and special prices
(`FareRule`) apply unless a season (`FareSeason`) covers the date -- a season
brings its own base price and special prices. Single dates live on the fare
and win everywhere, seasons included.

The database refuses anything that could give two prices for one minute:
exclusion constraints on live fares that overlap, and constraint triggers
(migration 0002) on rules and seasons that cross or are identical -- nested
ones are allowed, the innermost wins (apps.fare.pricing). All are DEFERRABLE
INITIALLY IMMEDIATE -- checked at once for any caller, deferred by
services.save_fare alone while it rewrites a fare's rows in one transaction.
"""

from django.contrib.postgres.constraints import ExclusionConstraint
from django.contrib.postgres.fields import ArrayField, RangeBoundary, RangeOperators
from django.db import models
from django.db.models import CheckConstraint, Deferrable, F, Q, UniqueConstraint

from apps.company.models import WeekDay
from apps.fare.db import DateRangeFunc
from core.models import ApprovalMixin, TimeStampedModel

MIDNIGHT = 1440
MAX_MINUTES = 1440     # package time, intervals and graces: at most one day
EQUAL, OVERLAPS = RangeOperators.EQUAL, RangeOperators.OVERLAPS
IMMEDIATE = Deferrable.IMMEDIATE


def dates(start, end):
    """Both ends included: a fare valid to 31 Dec is valid on 31 Dec."""
    return DateRangeFunc(start, end, RangeBoundary(inclusive_lower=True, inclusive_upper=True))


class FareLevel(models.TextChoices):
    COMPANY = "company", "Company"
    BRANCH = "branch", "Branch"


class RuleKind(models.TextChoices):
    EVERY_DAY = "every_day", "Every day"
    SELECTED_DAYS = "selected_days", "Selected days"
    SINGLE_DATE = "single_date", "Single date"


class PricedModel(models.Model):
    """The five numbers that price a rental -- the same on a fare, a season and
    a rule. Constraints are added per model (price_checks), since a child's own
    Meta.constraints would replace any declared here."""

    base_fare = models.DecimalField("Basic Fare", max_digits=13, decimal_places=3)
    grace_minutes = models.PositiveSmallIntegerField("Grace Period", default=0)
    # Optional (owner, 23 Oct 2026): stored and sent to the tablet as entered,
    # null when left blank -- the tablet decides how a late return is priced.
    # Always null for a direct-rent vehicle type (services.save_fare).
    concurrent_interval_minutes = models.PositiveSmallIntegerField("Concurrent Interval", null=True, blank=True)
    concurrent_fare = models.DecimalField("Concurrent Fare", max_digits=13, decimal_places=3, null=True, blank=True)
    concurrent_grace_minutes = models.PositiveSmallIntegerField("Concurrent Grace", null=True, blank=True)

    class Meta:
        abstract = True


def price_checks(prefix):
    # A concurrent value may be empty; one that is set is still checked.
    return [
        CheckConstraint(
            condition=Q(base_fare__gte=0) & (Q(concurrent_fare__isnull=True) | Q(concurrent_fare__gte=0)),
            name=f"{prefix}_money_not_negative",
        ),
        CheckConstraint(
            condition=Q(concurrent_interval_minutes__isnull=True) | Q(concurrent_interval_minutes__gt=0),
            name=f"{prefix}_interval_positive",
        ),
        CheckConstraint(
            condition=Q(grace_minutes__lte=MAX_MINUTES)
            & (Q(concurrent_interval_minutes__isnull=True) | Q(concurrent_interval_minutes__lte=MAX_MINUTES))
            & (Q(concurrent_grace_minutes__isnull=True) | Q(concurrent_grace_minutes__lte=MAX_MINUTES)),
            name=f"{prefix}_minutes_max",
        ),
    ]


class Fare(ApprovalMixin, TimeStampedModel, PricedModel):
    company = models.ForeignKey("company.Company", on_delete=models.PROTECT, related_name="fares")
    vehicle_type = models.ForeignKey("fleet.VehicleType", on_delete=models.PROTECT, related_name="fares")
    level = models.CharField("Fare Level", max_length=10, choices=FareLevel.choices)
    valid_from = models.DateField("Valid From")
    valid_to = models.DateField("Valid To")
    package_minutes = models.PositiveSmallIntegerField("Package Time")
    branches = models.ManyToManyField("company.Branch", through="FareBranch", related_name="fares", blank=True)

    # Optimistic locking: the form carries the value it loaded, and a save on
    # a copy someone else has saved since is refused rather than overwriting
    # their seasons and prices (services.save_fare).
    lock_version = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "fare"
        ordering = ["-valid_from", "vehicle_type__vehicle_type_name"]
        constraints = [
            CheckConstraint(condition=Q(valid_to__gte=F("valid_from")), name="fare_valid_dates"),
            CheckConstraint(condition=Q(package_minutes__gt=0), name="fare_package_positive"),
            CheckConstraint(condition=Q(package_minutes__lte=MAX_MINUTES), name="fare_package_max"),
            *price_checks("fare"),
            # Target of fare_branch's composite foreign key (migration 0001):
            # the branch links' copies can only ever equal their fare's.
            UniqueConstraint(
                fields=["id", "level", "vehicle_type", "package_minutes", "valid_from", "valid_to", "is_active"],
                name="fare_copy_key",
            ),
            ExclusionConstraint(
                name="fare_company_no_overlap",
                expressions=[
                    ("company", EQUAL), ("vehicle_type", EQUAL), ("package_minutes", EQUAL),
                    (dates("valid_from", "valid_to"), OVERLAPS),
                ],
                condition=Q(level=FareLevel.COMPANY, is_active=True),
                deferrable=IMMEDIATE,
                violation_error_message="Another active company fare already covers these dates.",
            ),
        ]

    def __str__(self):
        return (f"{self.vehicle_type} · {self.package_minutes} min · "
                f"{self.valid_from:%-d %b %Y} – {self.valid_to:%-d %b %Y}")


class FareBranch(models.Model):
    """A branch a branch-level fare covers. Company-level fares have none.

    level, vehicle_type, package_minutes, dates and is_active are copies of
    the fare's, held so the exclusion constraint below can see them -- a
    constraint cannot reach across to `fare`. A composite foreign key with ON
    UPDATE CASCADE (migration 0001) keeps them equal to the fare's: Postgres,
    not the app, pushes every change down. Rows are created and deleted, never
    re-saved.
    """

    fare = models.ForeignKey(Fare, on_delete=models.CASCADE, related_name="branch_links")
    branch = models.ForeignKey("company.Branch", on_delete=models.PROTECT, related_name="fare_links")
    level = models.CharField(max_length=10, choices=FareLevel.choices, default=FareLevel.BRANCH)
    vehicle_type = models.ForeignKey(
        "fleet.VehicleType", on_delete=models.DO_NOTHING, db_constraint=False, related_name="+",
    )
    package_minutes = models.PositiveSmallIntegerField()
    valid_from = models.DateField()
    valid_to = models.DateField()
    is_active = models.BooleanField()

    class Meta:
        db_table = "fare_branch"
        verbose_name = "branch fare"
        verbose_name_plural = "branch fares"
        constraints = [
            UniqueConstraint(fields=["fare", "branch"], name="fare_branch_once"),
            CheckConstraint(condition=Q(level=FareLevel.BRANCH), name="fare_branch_branch_level_only"),
            ExclusionConstraint(
                name="fare_branch_no_overlap",
                expressions=[
                    ("branch", EQUAL), ("vehicle_type", EQUAL), ("package_minutes", EQUAL),
                    (dates("valid_from", "valid_to"), OVERLAPS),
                ],
                condition=Q(is_active=True),
                deferrable=IMMEDIATE,
                violation_error_message="Another active fare already covers this branch on these dates.",
            ),
        ]

    def __str__(self):
        return f"{self.fare} · {self.branch}"

    def save(self, *args, **kwargs):
        fare = self.fare
        self.level = fare.level
        self.vehicle_type_id = fare.vehicle_type_id
        self.package_minutes = fare.package_minutes
        self.valid_from, self.valid_to = fare.valid_from, fare.valid_to
        self.is_active = fare.is_active
        super().save(*args, **kwargs)


class FareSeason(PricedModel):
    """A date range inside the fare with its own base price and special
    prices. On its dates the fare's own base and rules are not used. Seasons
    may nest (Eid inside Summer): the innermost covering a date is used.
    Crossing or identical ranges are refused by the trigger
    fare_season_no_crossing (migration 0002)."""

    fare = models.ForeignKey(Fare, on_delete=models.CASCADE, related_name="seasons")
    name = models.CharField("Season Name", max_length=100)
    start_date = models.DateField("From Date")
    end_date = models.DateField("To Date")
    # Owner, 26 Nov 2026: a special price may be an offer that card and manager
    # discounts must not be added to. Default off. Data only: sent to the
    # tablet in the fare download, which decides; the server does not check it.
    # The fare's own base price has no such flag -- discounts always apply.
    include_regular_discounts = models.BooleanField("Include regular discounts", default=False)

    class Meta:
        db_table = "fare_season"
        ordering = ["start_date"]
        constraints = [
            CheckConstraint(condition=Q(end_date__gte=F("start_date")), name="fare_season_dates"),
            *price_checks("fare_season"),
            # Target of fare_rule's (season, fare) foreign key: a rule's season
            # always belongs to the rule's own fare.
            UniqueConstraint(fields=["id", "fare"], name="fare_season_id_fare"),
        ]

    def __str__(self):
        return self.name


class FareRule(PricedModel):
    """A special price: every day, on selected days, or on a single date,
    inside a time window. season is empty for the fare's own rules.

    Two rules of one kind in one list that share a day may nest (12-14 inside
    08-20; the innermost wins) or be apart; crossing or identical windows are
    refused by the trigger fare_rule_no_crossing (migration 0002)."""

    fare = models.ForeignKey(Fare, on_delete=models.CASCADE, related_name="rules")
    season = models.ForeignKey(FareSeason, null=True, blank=True, on_delete=models.CASCADE, related_name="rules")
    kind = models.CharField(max_length=16, choices=RuleKind.choices)
    # int4[] rather than smallint[]: kept from migration 0001, whose GiST
    # constraints needed it; the trigger's && (a shared day) works on either.
    weekdays = ArrayField(models.IntegerField(choices=WeekDay.choices), default=list, blank=True)
    on_date = models.DateField(null=True, blank=True)
    # Minutes from midnight: Python's time cannot hold 24:00, and "until
    # midnight" is common. The window is [start, end); 1440 is midnight.
    start_minute = models.PositiveSmallIntegerField()
    end_minute = models.PositiveSmallIntegerField()
    # Owner, 26 Nov 2026: a special price may be an offer that card and manager
    # discounts must not be added to. Default off. Data only: sent to the
    # tablet in the fare download, which decides; the server does not check it.
    # The fare's own base price has no such flag -- discounts always apply.
    include_regular_discounts = models.BooleanField("Include regular discounts", default=False)

    class Meta:
        db_table = "fare_rule"
        ordering = ["kind", "on_date", "start_minute"]
        constraints = [
            *price_checks("fare_rule"),
            CheckConstraint(
                condition=Q(end_minute__gt=F("start_minute"), end_minute__lte=MIDNIGHT),
                name="fare_rule_window",
            ),
            CheckConstraint(condition=Q(weekdays__contained_by=list(WeekDay.values)), name="fare_rule_weekday_values"),
            CheckConstraint(
                condition=(
                    Q(kind=RuleKind.EVERY_DAY, weekdays__len=0, on_date__isnull=True)
                    | Q(kind=RuleKind.SELECTED_DAYS, weekdays__len__gt=0, on_date__isnull=True)
                    | Q(kind=RuleKind.SINGLE_DATE, weekdays__len=0, on_date__isnull=False, season__isnull=True)
                ),
                name="fare_rule_kind_fields",
            ),
        ]

    def __str__(self):
        return f"{self.get_kind_display()} {self.start_minute}-{self.end_minute}"


# --- Package / Promotion --------------------------------------------------------
#
# Built from the client's "Promotion And Offers Creation" mockup
# (byky-main/byky Docs/Scheme_Creation.html) and
# design/fares and offers/business-logic.md Part 2. Models, UI and CRUD only
# for this pass -- pricing/precedence and the device API are a separate,
# later decision (see that doc's open questions 10-19, none of which block
# the data model or the screen).
#
# Unlike Fare, there is no overlap/nesting invariant to enforce here (nothing
# in the spec asks whether two packages may cover the same vehicle type/dates),
# so this stays a plain parent + three child-row tables: no exclusion
# constraints, no constraint triggers, no lock_version -- add any of those
# later if the client's answers call for them.


class PackageLevel(models.TextChoices):
    COMPANY = "company", "Company Wise"
    BRANCH = "branch", "Branch Wise"
    LOCATION = "location", "Location Wise"


class PromotionFor(models.TextChoices):
    QUANTITY = "quantity", "Quantity"
    AMOUNT = "amount", "Amount"


class PromotionType(models.TextChoices):
    QUANTITY = "quantity", "Quantity"
    AMOUNT = "amount", "Amount"
    PERCENTAGE = "percentage", "Percentage"
    PACKAGE_PRICE = "package_price", "Package Price"


class Package(ApprovalMixin, TimeStampedModel):
    """A package (called an offer until 2 Oct 2026): for rentals within a
    scope and validity, whose quantity or amount falls inside a band, gives a
    discount on selected package times or gives free items.

    Not to be confused with a fare's *package time* -- the plain
    package_minutes number on Fare and on this model's rows, which a package
    only refers to (it never re-prices one; the time must already exist in
    Fare Entry).

    Redesigned with the owner, 1 Dec 2026:
    - Branch Wise covers one or more branches (`branches`);
    - free items are Promotion Item rows flagged `is_free` (Quantity only),
      their value the free quantity; `all_items_mandatory` = given only when
      the rental has every non-free item;
    - Free Item Selectable is a separate list (`selectable_items`, Quantity
      only) the customer picks up to `free_items_selectable_count` rows of;
    - time slabs only say *when* the package works (no value of their own).
    """

    company = models.ForeignKey("company.Company", on_delete=models.PROTECT, related_name="packages")
    package_code = models.CharField("Package Code", max_length=30)
    package_name = models.CharField("Package Name", max_length=100)

    level = models.CharField("Package Level", max_length=10, choices=PackageLevel.choices, default=PackageLevel.COMPANY)
    # Branch Wise: one or more branches (at least one -- package_services checks).
    branches = models.ManyToManyField("company.Branch", blank=True, related_name="packages",
                                      db_table="package_branch")
    location = models.ForeignKey(
        "company.Location", on_delete=models.PROTECT, null=True, blank=True, related_name="packages",
    )

    valid_from = models.DateField("Valid From")
    valid_to = models.DateField("Valid To")
    promotion_for = models.CharField("Promotion For", max_length=10, choices=PromotionFor.choices)
    lower_value = models.DecimalField("Lower Promotion Value", max_digits=13, decimal_places=3)
    upper_value = models.DecimalField("Upper Promotion Value", max_digits=13, decimal_places=3)

    promotion_type = models.CharField("Promotion Type", max_length=15, choices=PromotionType.choices)

    # Free rows (PackageItem.is_free) are given only when the rental has every
    # non-free promotion item (owner, 1 Dec 2026). Quantity packages only.
    all_items_mandatory = models.BooleanField("All Promotion Items Mandatory", default=False)
    time_slab_applicable = models.BooleanField("Time Slab Applicable", default=False)
    free_item_selectable = models.BooleanField("Free Item Selectable", default=False)
    # How many rows of `selectable_items` the customer may choose -- up to N.
    free_items_selectable_count = models.PositiveSmallIntegerField("No. of Free Items Selectable",
                                                                   null=True, blank=True)
    # Owner, 26 Nov 2026: whether card and manager discounts may be added to a
    # rental under this package. Default off. Data only, sent in the package
    # download; the tablet decides.
    include_regular_discounts = models.BooleanField("Include regular discounts", default=False)

    class Meta:
        db_table = "package"
        ordering = ["-valid_from", "package_name"]
        constraints = [
            UniqueConstraint(fields=["company", "package_code"], name="uniq_package_code_per_company"),
            CheckConstraint(condition=Q(valid_to__gte=F("valid_from")), name="package_valid_dates"),
            CheckConstraint(condition=Q(upper_value__gte=F("lower_value")), name="package_value_band"),
            # The location only for Location Wise (branches are a list, checked on save).
            CheckConstraint(
                condition=Q(level=PackageLevel.LOCATION, location__isnull=False)
                | (~Q(level=PackageLevel.LOCATION) & Q(location__isnull=True)),
                name="package_location_matches_level",
            ),
            CheckConstraint(
                condition=Q(free_item_selectable=False, free_items_selectable_count__isnull=True)
                | Q(free_item_selectable=True, free_items_selectable_count__isnull=False,
                    free_items_selectable_count__gte=1),
                name="package_selectable_count",
            ),
        ]

    def __str__(self):
        return f"{self.package_code} · {self.package_name}"


class PackageItem(models.Model):
    """One Promotion Item: a vehicle type + package time this package applies
    to. Plain child row; every save rewrites the rows wholesale
    (package_services.save_package).

    is_free (Quantity packages only): the row is given free with the others;
    `value` is then the free quantity (a whole number, 1 or more). Otherwise
    `value` is null for Quantity, or the discount amount / percentage /
    package price for the other promotion types. A vehicle type + package
    time may appear as both a paid and a free row."""

    package = models.ForeignKey(Package, on_delete=models.CASCADE, related_name="items")
    vehicle_type = models.ForeignKey("fleet.VehicleType", on_delete=models.PROTECT, related_name="package_items")
    package_minutes = models.PositiveSmallIntegerField()
    value = models.DecimalField(max_digits=13, decimal_places=3, null=True, blank=True)
    is_free = models.BooleanField(default=False)

    class Meta:
        db_table = "package_item"
        constraints = [
            CheckConstraint(condition=Q(package_minutes__gt=0, package_minutes__lte=MAX_MINUTES),
                             name="package_item_package_range"),
            CheckConstraint(condition=Q(value__isnull=True) | Q(value__gte=0), name="package_item_value_not_negative"),
            CheckConstraint(condition=Q(is_free=False) | Q(value__isnull=False, value__gte=1),
                            name="package_item_free_has_quantity"),
        ]

    def __str__(self):
        return f"{self.vehicle_type} · {self.package_minutes} min{' (free)' if self.is_free else ''}"


class PackageSelectableItem(models.Model):
    """One row of the Free Item Selectable list (Quantity packages only): at
    billing the customer picks up to Package.free_items_selectable_count of
    these rows. Vehicle type + package time only -- no quantity, no value."""

    package = models.ForeignKey(Package, on_delete=models.CASCADE, related_name="selectable_items")
    vehicle_type = models.ForeignKey("fleet.VehicleType", on_delete=models.PROTECT,
                                     related_name="package_selectable_items")
    package_minutes = models.PositiveSmallIntegerField()

    class Meta:
        db_table = "package_selectable_item"
        constraints = [
            CheckConstraint(condition=Q(package_minutes__gt=0, package_minutes__lte=MAX_MINUTES),
                             name="package_selectable_package_range"),
        ]

    def __str__(self):
        return f"{self.vehicle_type} · {self.package_minutes} min"


class PackageTimeSlab(models.Model):
    """One Time Slab: *when* the package works (owner, 1 Dec 2026 -- option A:
    the slab has no value of its own; the Promotion Items price it). Common to
    the whole package. Only relevant when Package.time_slab_applicable is set.

    When it applies is a fare special price's rule (owner, 7 Dec 2026): every
    day, selected weekdays, or one date -- the same kinds and the same field
    shape as FareRule, replacing the old date mode + single day (migration 0010)."""

    package = models.ForeignKey(Package, on_delete=models.CASCADE, related_name="time_slabs")
    kind = models.CharField(max_length=16, choices=RuleKind.choices, default=RuleKind.EVERY_DAY)
    weekdays = ArrayField(models.IntegerField(choices=WeekDay.choices), default=list, blank=True)
    on_date = models.DateField(null=True, blank=True)
    from_time = models.TimeField()
    to_time = models.TimeField()

    class Meta:
        db_table = "package_time_slab"
        constraints = [
            CheckConstraint(condition=Q(to_time__gt=F("from_time")), name="package_time_slab_order"),
            CheckConstraint(condition=Q(weekdays__contained_by=list(WeekDay.values)),
                            name="package_time_slab_weekday_values"),
            CheckConstraint(
                condition=(
                    Q(kind=RuleKind.EVERY_DAY, weekdays__len=0, on_date__isnull=True)
                    | Q(kind=RuleKind.SELECTED_DAYS, weekdays__len__gt=0, on_date__isnull=True)
                    | Q(kind=RuleKind.SINGLE_DATE, weekdays__len=0, on_date__isnull=False)
                ),
                name="package_time_slab_kind_fields",
            ),
        ]

    def __str__(self):
        return f"{self.kind} {self.from_time}-{self.to_time}"
