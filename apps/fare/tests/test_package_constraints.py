"""The database's own guard on the package tables: dates ordered, the value
band ordered, the location matching the chosen level, the selectable count,
free rows with a quantity, slab times, and code uniqueness.

No overlap/crossing constraints here, unlike Fare -- see the note at the top
of the Package models in apps/fare/models.py for why this pass doesn't need
one. Branch Wise's "at least one branch" is checked on save (a list).
"""

from decimal import Decimal

import pytest
from django.db import IntegrityError, transaction

from apps.fare.models import PackageItem, PackageLevel, PackageSelectableItem, PackageTimeSlab
from apps.fare.tests.conftest import D, make_package


def refused(fn, constraint=None):
    with pytest.raises(IntegrityError) as caught, transaction.atomic():
        fn()
    if constraint:
        assert caught.value.__cause__.diag.constraint_name == constraint


# -- package -------------------------------------------------------------------------


def test_package_dates_and_value_band(world):
    refused(lambda: make_package(world, valid_to=D(2025, 12, 31)), "package_valid_dates")
    refused(lambda: make_package(world, lower_value=Decimal("5"), upper_value=Decimal("1")), "package_value_band")
    make_package(world, lower_value=Decimal("3"), upper_value=Decimal("3"))          # equal band: fine


def test_package_code_is_unique_per_company(world):
    make_package(world, code="PROMO1")
    refused(lambda: make_package(world, code="PROMO1"), "uniq_package_code_per_company")
    make_package(world, code="PROMO1", company=world["other"])                       # another company: fine


def test_the_location_matches_the_level(world):
    refused(lambda: make_package(world, level=PackageLevel.LOCATION), "package_location_matches_level")
    refused(lambda: make_package(world, level=PackageLevel.COMPANY, location=world["location"]),
            "package_location_matches_level")
    make_package(world, code="LOC1", level=PackageLevel.LOCATION, location=world["location"])
    branch_wise = make_package(world, code="BR1", level=PackageLevel.BRANCH,
                               branches=[world["adc1"], world["adc2"]])
    assert branch_wise.branches.count() == 2


def test_free_item_selectable_needs_a_count(world):
    refused(lambda: make_package(world, free_item_selectable=True), "package_selectable_count")
    refused(lambda: make_package(world, free_items_selectable_count=2), "package_selectable_count")
    make_package(world, free_item_selectable=True, free_items_selectable_count=1)


# -- package_item ----------------------------------------------------------------------


def test_package_item_package_and_value(world):
    package = make_package(world)
    refused(lambda: PackageItem.objects.create(package=package, vehicle_type=world["monaco"], package_minutes=0),
            "package_item_package_range")
    refused(lambda: PackageItem.objects.create(package=package, vehicle_type=world["monaco"], package_minutes=1441),
            "package_item_package_range")
    refused(lambda: PackageItem.objects.create(package=package, vehicle_type=world["monaco"], package_minutes=30,
                                               value=Decimal("-1")), "package_item_value_not_negative")
    PackageItem.objects.create(package=package, vehicle_type=world["monaco"], package_minutes=30)   # value null: fine


def test_a_free_row_has_a_quantity_of_one_or_more(world):
    package = make_package(world)
    refused(lambda: PackageItem.objects.create(package=package, vehicle_type=world["monaco"], package_minutes=30,
                                               is_free=True), "package_item_free_has_quantity")
    refused(lambda: PackageItem.objects.create(package=package, vehicle_type=world["monaco"], package_minutes=30,
                                               is_free=True, value=Decimal("0")), "package_item_free_has_quantity")
    PackageItem.objects.create(package=package, vehicle_type=world["monaco"], package_minutes=30,
                               is_free=True, value=Decimal("1"))


def test_deleting_a_package_takes_its_rows_with_it(world):
    package = make_package(world, branches=[world["adc1"]])
    PackageItem.objects.create(package=package, vehicle_type=world["monaco"], package_minutes=30)
    PackageSelectableItem.objects.create(package=package, vehicle_type=world["monaco"], package_minutes=30)
    PackageTimeSlab.objects.create(package=package, from_time="10:00", to_time="12:00")
    package.delete()
    assert not PackageItem.objects.exists() and not PackageSelectableItem.objects.exists() \
        and not PackageTimeSlab.objects.exists()


# -- package_selectable_item ---------------------------------------------------------------


def test_package_selectable_item_package_range(world):
    package = make_package(world)
    refused(lambda: PackageSelectableItem.objects.create(package=package, vehicle_type=world["monaco"],
                                                         package_minutes=0), "package_selectable_package_range")


# -- package_time_slab -------------------------------------------------------------------


def test_package_slab_time_and_kind(world):
    """A slab's kind decides its fields, as on a fare rule (owner, 7 Dec 2026)."""
    package = make_package(world)

    def slab(**fields):
        return lambda: PackageTimeSlab.objects.create(package=package, from_time="10:00", to_time="12:00", **fields)

    refused(lambda: PackageTimeSlab.objects.create(package=package, from_time="12:00", to_time="12:00"),
            "package_time_slab_order")
    refused(slab(kind="single_date"), "package_time_slab_kind_fields")                     # no date
    refused(slab(kind="every_day", on_date=D(2026, 4, 1)), "package_time_slab_kind_fields")
    refused(slab(kind="selected_days"), "package_time_slab_kind_fields")                   # no days
    refused(slab(kind="every_day", weekdays=[1]), "package_time_slab_kind_fields")
    refused(slab(kind="selected_days", weekdays=[7]), "package_time_slab_weekday_values")
    slab(kind="every_day")()
    slab(kind="selected_days", weekdays=[0, 6])()
    slab(kind="single_date", on_date=D(2026, 4, 1))()
