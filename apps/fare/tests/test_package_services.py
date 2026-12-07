"""apps.fare.package_services: saving a whole package (design of 1 Dec 2026:
several branches, free rows among the promotion items, a separate
selectable list, time slabs with times only)."""


import pytest

from apps.fare import package_payload, package_services
from apps.fare.models import Package, PackageItem, PackageSelectableItem
from apps.fare.package_services import Invalid, NotFound


@pytest.fixture(autouse=True)
def fares_to_pick(world):
    """Package rows pick existing fares (owner, 26 Nov 2026): every vehicle
    type these tests use has a 30-min company fare over 2026."""
    from apps.fare.tests.conftest import make_fare
    from core.enums import ApprovalStatus

    for name in ("monaco", "berg"):
        if name in world:
            make_fare(world, vehicle_type=world[name], approval_status=ApprovalStatus.APPROVED, is_active=True)


def item(key, vehicle_type, package=30, value="10.00", is_free=False):
    row = {"key": key, "vehicle_type": vehicle_type, "package_minutes": package, "is_free": is_free}
    if value is not None:
        row["value"] = value
    return row


def pick(key, vehicle_type, package=30):
    return {"key": key, "vehicle_type": vehicle_type, "package_minutes": package}


def slab(key, **extra):
    return {"key": key, "kind": "every_day", "weekdays": [], "on_date": "", "from": "10:00", "to": "12:00", **extra}


def data(world, **changes):
    values = {
        "package_code": "PROMO1", "package_name": "Promo", "level": "company", "branches": [], "location": "",
        "valid_from": "2026-01-01", "valid_to": "2026-12-31", "is_active": True,
        "promotion_for": "quantity",
        "lower_value": "1", "upper_value": "5", "promotion_type": "amount",
        "all_items_mandatory": False, "time_slab_applicable": False,
        "free_item_selectable": False, "free_items_selectable_count": None,
        "items": [item("n1", world["monaco"].pk)], "selectable_items": [], "time_slabs": [],
    }
    values.update(changes)
    return values


def quantity(world, **changes):
    """A Quantity package: paid rows carry no value."""
    return data(world, promotion_type="quantity",
                **{"items": [item("n1", world["monaco"].pk, value=None)], **changes})


def fields(error):
    return [e["field"] for e in error.value.errors]


def reload(package):
    return package_services.with_children(Package.objects.filter(pk=package.pk)).get()


# -- Create ------------------------------------------------------------------------


def test_a_package_is_saved_approved_for_the_users_company(world, user):
    package = package_services.save_package(user, data(world))
    assert package.company == world["company"]
    assert package.package_code == "PROMO1"
    assert package.created_by == user
    assert package.items.count() == 1


def test_a_branch_package_stores_several_branches(world, user):
    package = package_services.save_package(
        user, data(world, level="branch", branches=[world["adc1"].pk, world["adc2"].pk]))
    assert set(package.branches.all()) == {world["adc1"], world["adc2"]} and package.location is None


def test_branch_wise_needs_at_least_one_branch(world, user):
    with pytest.raises(Invalid) as error:
        package_services.save_package(user, data(world, level="branch", branches=[]))
    assert "Branch" in fields(error)


def test_a_location_package_stores_its_location(world, user):
    package = package_services.save_package(
        user, data(world, level="location", location=world["location"].pk))
    assert package.location == world["location"] and not package.branches.exists()


def test_a_free_row_carries_its_free_quantity(world, user):
    package = package_services.save_package(user, quantity(world, items=[
        item("n1", world["monaco"].pk, value=None),
        item("f1", world["monaco"].pk, value="2", is_free=True),   # same vehicle + package, paid and free
    ], all_items_mandatory=True))
    paid, free = package.items.order_by("is_free")
    assert (paid.is_free, paid.value) == (False, None)
    assert (free.is_free, free.value, free.vehicle_type) == (True, 2, world["monaco"])
    assert package.all_items_mandatory is True


def test_free_rows_are_only_for_quantity(world, user):
    with pytest.raises(Invalid) as error:
        package_services.save_package(user, data(world, items=[
            item("n1", world["monaco"].pk), item("f1", world["berg"].pk, value="1", is_free=True)]))
    assert any("Free" in f for f in fields(error))


def test_a_free_row_needs_a_whole_quantity(world, user):
    with pytest.raises(Invalid) as error:
        package_services.save_package(user, quantity(world, items=[
            item("n1", world["monaco"].pk, value=None), item("f1", world["berg"].pk, value="0", is_free=True)]))
    assert any("Free Quantity" in f for f in fields(error))


def test_only_free_rows_is_not_a_promotion(world, user):
    with pytest.raises(Invalid) as error:
        package_services.save_package(user, quantity(world, items=[
            item("f1", world["monaco"].pk, value="1", is_free=True)]))
    assert "Promotion Items" in fields(error)


def test_all_items_mandatory_is_dropped_without_free_rows(world, user):
    # Something is free through the selectable list, never through a free row.
    package = package_services.save_package(user, quantity(
        world, all_items_mandatory=True, free_item_selectable=True, free_items_selectable_count=1,
        selectable_items=[pick("s1", world["berg"].pk)]))
    assert package.all_items_mandatory is False


def test_free_item_selectable_stores_its_list_and_count(world, user):
    package = package_services.save_package(user, quantity(
        world, free_item_selectable=True, free_items_selectable_count=1,
        selectable_items=[pick("s1", world["monaco"].pk), pick("s2", world["berg"].pk)]))
    assert package.free_items_selectable_count == 1
    assert {r.vehicle_type for r in package.selectable_items.all()} == {world["monaco"], world["berg"]}


def test_the_count_cannot_exceed_the_list(world, user):
    with pytest.raises(Invalid) as error:
        package_services.save_package(user, quantity(
            world, free_item_selectable=True, free_items_selectable_count=3,
            selectable_items=[pick("s1", world["monaco"].pk)]))
    assert "No. of Free Items Selectable" in fields(error)


def test_selectable_needs_a_list_and_a_count(world, user):
    with pytest.raises(Invalid) as error:
        package_services.save_package(user, quantity(world, free_item_selectable=True))
    assert {"Free Item Selectable", "No. of Free Items Selectable"} <= set(fields(error))


def test_selectable_is_ignored_for_other_promotion_types(world, user):
    package = package_services.save_package(user, data(
        world, free_item_selectable=True, free_items_selectable_count=1,
        selectable_items=[pick("s1", world["monaco"].pk)]))
    assert package.free_item_selectable is False and not package.selectable_items.exists()


def test_time_slabs_store_times_only(world, user):
    package = package_services.save_package(user, data(
        world, time_slab_applicable=True, time_slabs=[slab("t1", kind="selected_days", weekdays=[4])]))
    row = package.time_slabs.get()
    assert (row.kind, row.weekdays, row.from_time.strftime("%H:%M"), row.to_time.strftime("%H:%M")) == \
        ("selected_days", [4], "10:00", "12:00")


def test_a_vehicle_type_from_another_company_is_refused(world, user):
    with pytest.raises(Invalid) as error:
        package_services.save_package(user, data(world, items=[item("n1", world["their_type"].pk)]))
    assert "Promotion Items" in fields(error)


def test_a_branch_from_another_company_is_refused(world, user):
    with pytest.raises(Invalid) as error:
        package_services.save_package(
            user, data(world, level="branch", branches=[world["adc1"].pk, world["theirs"].pk]))
    assert "Branch" in fields(error)


def test_at_least_one_promotion_item_is_required(world, user):
    with pytest.raises(Invalid) as error:
        package_services.save_package(user, data(world, items=[]))
    assert "Promotion Items" in fields(error)


def test_dates_out_of_order_are_refused(world, user):
    with pytest.raises(Invalid) as error:
        package_services.save_package(user, data(world, valid_from="2026-12-31", valid_to="2026-01-01"))
    assert "Valid To" in fields(error)


# -- Update -----------------------------------------------------------------------


def saved_with_children(world, user):
    return package_services.save_package(user, quantity(
        world, free_item_selectable=True, free_items_selectable_count=1, time_slab_applicable=True,
        items=[item("n1", world["monaco"].pk, value=None), item("n2", world["berg"].pk, value=None),
               item("f1", world["monaco"].pk, value="1", is_free=True)],
        selectable_items=[pick("s1", world["berg"].pk)],
        time_slabs=[slab("t1")],
    ))


def test_the_saved_package_round_trips(world, user):
    package = saved_with_children(world, user)
    sent = package_payload.serialise(reload(package))
    assert [r["is_free"] for r in sent["items"]] == [False, False, True]
    assert sent["items"][2]["value"] == "1"
    assert sent["selectable_items"][0]["vehicle_type"] == world["berg"].pk
    assert sent["free_items_selectable_count"] == 1
    assert set(sent["time_slabs"][0]) == {"key", "id", "kind", "weekdays", "on_date", "from", "to"}
    assert package_services.save_package(user, sent).pk == package.pk


def test_an_update_keeps_ids_and_drops_what_was_removed(world, user):
    package = saved_with_children(world, user)
    sent = package_payload.serialise(reload(package))
    kept = sent["items"][0]
    sent["items"] = [kept]                                          # the other rows removed
    sent["package_name"] = "Promo Updated"

    updated = package_services.save_package(user, sent)
    assert updated.package_name == "Promo Updated"
    assert PackageItem.objects.filter(package=package).count() == 1
    assert PackageItem.objects.get(pk=kept["id"]).package_id == package.pk


def test_switching_off_free_item_selectable_clears_its_list(world, user):
    package = saved_with_children(world, user)
    sent = package_payload.serialise(reload(package))
    sent["free_item_selectable"] = False                            # the browser may still send the rows

    updated = package_services.save_package(user, sent)
    assert updated.free_item_selectable is False and updated.free_items_selectable_count is None
    assert not PackageSelectableItem.objects.filter(package=package).exists()


def test_switching_level_clears_the_other_scope(world, user):
    package = package_services.save_package(
        user, data(world, level="branch", branches=[world["adc1"].pk]))
    sent = package_payload.serialise(reload(package))
    sent["level"] = "location"
    sent["location"] = world["location"].pk                          # branches still sent by the browser

    updated = package_services.save_package(user, sent)
    assert not updated.branches.exists() and updated.location == world["location"]


def test_an_unknown_pk_is_not_found(world, user):
    sent = data(world)
    sent["pk"] = 999999
    with pytest.raises(NotFound):
        package_services.save_package(user, sent)


def test_a_row_id_from_another_package_is_refused(world, user):
    package = saved_with_children(world, user)
    other = package_services.save_package(user, data(world, package_code="PROMO2"))
    foreign_item = PackageItem.objects.create(package=other, vehicle_type=world["monaco"], package_minutes=45)

    sent = package_payload.serialise(reload(package))
    sent["items"][0]["id"] = foreign_item.pk
    sent["items"][0]["key"] = f"i{foreign_item.pk}"
    with pytest.raises(Invalid):
        package_services.save_package(user, sent)
