"""Packages for the operator tablet: the download (POST /api/v1/operator/
packages) and the check an order line naming a package must pass.

The same contract as the fare download (apps/fare/services.py::device_fares):
the station comes from the session, packages in force on the day or the day
after are sent whole, each answer replaces what the tablet holds. Packages are
sent even when an item has no fare at the station -- the tablet decides what
it can sell (owner, 19 Oct 2026). Nothing here prices a rental.

Redesign, 1 Dec 2026 (owner): Branch Wise covers several branches; free items
are promotion item rows flagged `is_free` (their `free_quantity`), given only
when the rental has every non-free item if `all_items_mandatory`; the
separate `selectable_free_items` list lets the customer pick up to
`choose_up_to` rows; time slabs carry times only. The old `free_items` and
`free_item_note` keys stay in the reply (null / "") for older tablet builds.
"""

import datetime

from django.db.models import Q

from apps.fare.models import (
    Package,
    PackageLevel,
    PromotionFor,
    PromotionType,
    RuleKind,
)
from apps.fare.package_services import with_children
from core import money
from core.enums import ApprovalStatus

# Most specific scope first, as the fare download sends the station's fare first.
LEVEL_ORDER = {PackageLevel.BRANCH: 0, PackageLevel.LOCATION: 1, PackageLevel.COMPANY: 2}


def applies_to(branch):
    """Packages that cover this station: the company's, the ones listing
    this station (Branch Wise), or its location's."""
    return (Q(level=PackageLevel.COMPANY) | Q(level=PackageLevel.BRANCH, branches=branch)
            | Q(level=PackageLevel.LOCATION, location=branch.location_id))


def live(branch):
    """Active, approved packages of the station's company that cover it."""
    return Package.objects.filter(
        applies_to(branch), company=branch.company_id, is_active=True, approval_status=ApprovalStatus.APPROVED,
    ).distinct()


def unavailable(package, branch, day):
    """Why an order line at `branch` on `day` cannot use this package, or
    None when it can."""
    if package.company_id != branch.company_id:
        return "This package is not this company's."
    if not package.is_active or package.approval_status != ApprovalStatus.APPROVED:
        return f"Package {package.package_code} is not active."
    if not live(branch).filter(pk=package.pk).exists():
        return f"Package {package.package_code} does not apply at this station."
    if not package.valid_from <= day <= package.valid_to:
        return f"Package {package.package_code} is not in force on {day:%d %b %Y}."
    return None


def device_packages(branch, day, *, vehicle_type_id=None):
    """{date, packages, by_vehicle_type}: every package covering the station
    in force on `day` or the day after, most specific scope first."""
    packages = live(branch).filter(valid_from__lte=day + datetime.timedelta(days=1), valid_to__gte=day)
    if vehicle_type_id is not None:
        packages = packages.filter(
            Q(items__vehicle_type_id=vehicle_type_id) | Q(selectable_items__vehicle_type_id=vehicle_type_id)
        ).distinct()
    rows = sorted(with_children(packages), key=lambda p: (LEVEL_ORDER[p.level], p.package_code, p.pk))

    by_vehicle_type = {}
    out = []
    for package in rows:
        out.append(_package_json(package))
        mentioned = {r.vehicle_type_id for r in package.items.all()} | \
                    {r.vehicle_type_id for r in package.selectable_items.all()}
        for vt in sorted(mentioned):
            by_vehicle_type.setdefault(str(vt), []).append(package.pk)
    return {"date": day.isoformat(), "packages": out, "by_vehicle_type": by_vehicle_type}


def _band(package, value):
    """A vehicle count is a whole number; an amount keeps its decimals."""
    if package.promotion_for == PromotionFor.QUANTITY:
        return f"{value.normalize():f}"
    return money.fmt(value)   # the company's decimals (CR1)


def _hhmm(value):
    return value.strftime("%H:%M")


def _item_value(row, promotion_type):
    """A percentage is sent as it is stored; an amount or a package price is
    money in the company's decimals (CR1)."""
    if row.value is None:
        return None
    if promotion_type == PromotionType.PERCENTAGE:
        return str(row.value)
    return money.fmt(row.value)


def _item_json(row, quantity, promotion_type):
    if row.is_free:
        return {"item_id": row.pk, "vehicle_type_id": row.vehicle_type_id, "package_minutes": row.package_minutes,
                "value": None, "is_free": True, "free_quantity": int(row.value)}
    return {"item_id": row.pk, "vehicle_type_id": row.vehicle_type_id, "package_minutes": row.package_minutes,
            "value": None if quantity else _item_value(row, promotion_type),
            "is_free": False, "free_quantity": None}


def _slab_json(slab):
    """When the package works, as a fare special price says it (owner, 7 Dec
    2026): `kind` every_day / selected_days / single_date, `weekdays`
    (Monday=0 ... Sunday=6) and `on_date`. `weekday` is kept for older builds:
    the day when exactly one is chosen, else null -- read `kind` instead."""
    days = sorted(slab.weekdays) if slab.kind == RuleKind.SELECTED_DAYS else []
    return {"slab_id": slab.pk, "kind": slab.kind, "weekdays": days,
            "on_date": slab.on_date.isoformat() if slab.kind == RuleKind.SINGLE_DATE else None,
            "weekday": days[0] if len(days) == 1 else None,
            "start": _hhmm(slab.from_time), "end": _hhmm(slab.to_time)}


def _package_json(package):
    quantity = package.promotion_type == PromotionType.QUANTITY
    selectable = list(package.selectable_items.all())
    return {
        "package_id": package.pk,
        "version": (package.modified_on or package.created_on).isoformat(),
        "code": package.package_code,
        "name": package.package_name,
        "level": package.level,
        "valid_from": package.valid_from.isoformat(),
        "valid_to": package.valid_to.isoformat(),
        "qualifies": {"promotion_for": package.promotion_for, "lower": _band(package, package.lower_value),
                      "upper": _band(package, package.upper_value)},
        "promotion_type": package.promotion_type,
        # May card and manager discounts be added under this package? (owner, 26 Nov 2026)
        "include_regular_discounts": package.include_regular_discounts,
        # Free rows (is_free) only when the rental has every non-free item.
        "all_items_mandatory": package.all_items_mandatory,
        "items": [_item_json(r, quantity, package.promotion_type) for r in package.items.all()],
        "selectable_free_items": {
            "choose_up_to": package.free_items_selectable_count,
            "items": [{"selectable_item_id": r.pk, "vehicle_type_id": r.vehicle_type_id,
                       "package_minutes": r.package_minutes} for r in selectable],
        } if quantity and package.free_item_selectable and selectable else None,
        # When the package works (times only, owner 1 Dec 2026). Empty = any time in its dates.
        "time_slabs": [
            _slab_json(r) for r in package.time_slabs.all()
        ] if package.time_slab_applicable else [],
        # Kept for older tablet builds: free items are now rows of `items`.
        "free_items": None,
        "free_item_note": "",
    }
