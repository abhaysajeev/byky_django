"""Asset checks (apps/fleet/asset_checks.py): the operator app inspects a
station asset, optionally with a photo (required until 4 Nov 2026); it is only
recorded. The manager app and the web view them with photos (owner, 27 Oct
2026)."""

from apps.fleet.models import AssetCheck
from apps.fleet.tests import test_image_shares as shares
from apps.fleet.tests import test_service_requests as reports
from apps.photos.models import Photo
from apps.photos.tests.test_photos import uploaded
from apps.portal.models import RolePermission
from apps.rental.tests import test_order_api as orders
from apps.sync.models import IssueKind
from core.ids import uuid7

call = orders.call
world, token, fresh_throttle = orders.world, orders.token, orders.fresh_throttle
manager, assets = reports.manager, reports.assets

CHECK = "/api/v1/operator/asset-checks"
LIST = "/api/v1/{}/asset-checks/list"
DETAIL = "/api/v1/manager/asset-checks/detail"


def check_data(client, token, asset, **extra):
    return {"sync_id": str(uuid7()), "asset_id": asset.pk, "status": "needs_inspection",
            "photo_id": uploaded(client, token, purpose="asset_check"), "remarks": "Lens cracked",
            "checked_at": "2026-10-27 09:30:00", **extra}


def checked(client, token, asset, **extra):
    body = call(client, CHECK, check_data(client, token, asset, **extra), token=token).json()
    assert body["code"] == "ok", body
    return body["data"]


def test_a_check_and_a_resend(client, world, token, assets):
    data = check_data(client, token, assets["cam"])
    first = call(client, CHECK, data, token=token).json()
    assert first["code"] == "ok"
    row = first["data"]
    assert (row["asset_code"], row["status"], row["remarks"], row["station"]) == (
        "CAM-1", "needs_inspection", "Lens cracked", world["adc1"].name)
    assert row["checked_at"] == "2026-10-27 09:30:00"
    assert "photo_url" not in row                                    # the tablet does not view photos
    assert call(client, CHECK, data, token=token).json()["code"] == "duplicate"
    assert AssetCheck.objects.count() == 1
    assert Photo.objects.get(pk=data["photo_id"]).status == "attached"


def test_one_photo_can_cover_several_assets_of_the_station(client, world, token, assets):
    """Owner, 18 Nov 2026: a photo of a shelf or a corner shows several assets,
    so the same photo_id is sent on each asset's check."""
    from apps.fleet.models import Asset

    second = Asset.objects.create(company=world["company"], asset_code="CAM-2", asset_type=assets["cam"].asset_type,
                                  branch=world["adc1"], approval_status=assets["cam"].approval_status)
    first = check_data(client, token, assets["cam"])
    assert call(client, CHECK, first, token=token).json()["code"] == "ok"
    attached_at = Photo.objects.get(pk=first["photo_id"]).attached_at

    again = call(client, CHECK, check_data(client, token, second, photo_id=first["photo_id"]), token=token).json()
    assert again["code"] == "ok" and again["data"]["photo_id"] == first["photo_id"]
    assert AssetCheck.objects.filter(photo_id=first["photo_id"]).count() == 2
    assert Photo.objects.get(pk=first["photo_id"]).attached_at == attached_at     # its first attach time stays


def test_a_photo_on_another_stations_check_is_refused(client, world, token, assets):
    first = check_data(client, token, assets["cam"])
    assert call(client, CHECK, first, token=token).json()["code"] == "ok"
    other = orders.sign_in_tablet(client, world, code="OPR002", installation_id="till-2", branch=world["adc2"])

    response = call(client, CHECK, check_data(client, token, assets["away"], photo_id=first["photo_id"]), token=other)

    assert (response.status_code, response.json()["code"]) == (409, "photo_in_use")
    assert AssetCheck.objects.count() == 1


def test_remarks_are_optional(client, world, token, assets):
    data = check_data(client, token, assets["cam"], status="active")
    del data["remarks"]
    assert call(client, CHECK, data, token=token).json()["code"] == "ok"
    assert AssetCheck.objects.get().remarks == ""


def test_a_photo_sent_must_be_an_asset_check_photo(client, world, token, assets):
    data = check_data(client, token, assets["cam"])
    share = uploaded(client, token, purpose="image_share")
    assert call(client, CHECK, {**data, "photo_id": share}, token=token).json()["code"] == "unknown_photo"
    assert call(client, CHECK, {**data, "photo_id": "not-a-uuid"}, token=token).json()["code"] == "invalid_request"
    assert call(client, CHECK, {**data, "status": "broken"}, token=token).json()["code"] == "invalid_request"
    assert AssetCheck.objects.count() == 0


def test_the_photo_is_optional_everywhere(client, world, token, manager, assets):
    """Owner, 4 Nov 2026 -- it was required. Left out or null: the check is
    recorded, its photo_id and photo URLs are null, and the web shows No photo."""
    data = check_data(client, token, assets["cam"])
    del data["photo_id"]
    row = call(client, CHECK, data, token=token).json()
    assert row["code"] == "ok", row
    assert row["data"]["photo_id"] is None
    assert call(client, CHECK, check_data(client, token, assets["cam"], photo_id=None), token=token).json()[
        "code"] == "ok"
    assert AssetCheck.objects.filter(photo__isnull=True).count() == 2

    seen = call(client, LIST.format("manager"), {}, token=manager).json()["data"]["checks"][0]
    assert (seen["photo_id"], seen["photo_url"], seen["photo_thumb_url"]) == (None, None, None)
    one = call(client, DETAIL, {"asset_check_id": row["data"]["asset_check_id"]}, token=manager).json()["data"]
    assert one["photo_url"] is None

    page = shares.web_client(world).get("/fleet/asset-check/list/")
    assert page.status_code == 200 and page.context["rows"][0]["thumb"] == ""
    assert "No photo" in page.content.decode()


def test_only_this_stations_assets(client, world, token, assets):
    for asset, code in ((assets["away"], "asset_not_at_station"), (assets["nowhere"], "asset_not_at_station")):
        assert call(client, CHECK, check_data(client, token, asset), token=token).json()["code"] == code
    data = {**check_data(client, token, assets["cam"]), "asset_id": 999999}
    assert call(client, CHECK, data, token=token).json()["code"] == "unknown_asset"


def test_nothing_else_happens(client, world, token, assets):
    from apps.fleet.models import ServiceRequest
    from apps.notifications.models import Notification

    checked(client, token, assets["cam"])
    assert ServiceRequest.objects.count() == 0 and Notification.objects.count() == 0


def test_the_kind_is_parked_on_its_own(world):
    assert IssueKind.ASSET_CHECK == "asset_check"


def test_the_station_assets_carry_the_last_check(client, world, token, assets):
    listed = call(client, reports.ASSETS, {}, token=token).json()["data"]["assets"]
    assert (listed[0]["last_check_status"], listed[0]["last_checked_at"]) == (None, None)
    checked(client, token, assets["cam"], status="needs_inspection", checked_at="2026-10-27 08:00:00")
    checked(client, token, assets["cam"], status="active", checked_at="2026-10-27 10:00:00")
    listed = call(client, reports.ASSETS, {}, token=token).json()["data"]["assets"]
    assert (listed[0]["last_check_status"], listed[0]["last_checked_at"]) == ("active", "2026-10-27 10:00:00")


def test_lists_on_the_tablet_and_in_the_manager_app(client, world, token, manager, assets):
    checked(client, token, assets["cam"], status="active", checked_at="2026-10-27 08:00:00")
    row = checked(client, token, assets["cam"])
    mine = call(client, LIST.format("operator"), {"mine": True}, token=token).json()["data"]
    assert mine["total"] == 2 and mine["checks"][0]["asset_check_id"] == row["asset_check_id"]   # newest first
    assert "photo_url" not in mine["checks"][0]
    only = call(client, LIST.format("operator"), {"status": "active"}, token=token).json()["data"]
    assert only["total"] == 1

    seen = call(client, LIST.format("manager"), {}, token=manager).json()["data"]
    assert seen["total"] == 2 and seen["checks"][0]["photo_thumb_url"].startswith("/api/v1/manager/photos/")
    assert call(client, LIST.format("manager"), {"status": "needs_inspection"}, token=manager).json()[
        "data"]["total"] == 1
    assert call(client, LIST.format("manager"), {"asset_id": assets["away"].pk}, token=manager).json()[
        "data"]["total"] == 0
    assert call(client, LIST.format("manager"), {"state_id": 999}, token=manager).json()["data"]["total"] == 0
    photo = client.get(seen["checks"][0]["photo_url"], HTTP_AUTHORIZATION=f"Bearer {manager}")
    assert photo.status_code == 200

    # A manager's token on the operator list, and the other way round, are refused.
    assert call(client, LIST.format("operator"), {}, token=manager).json()["code"] == "wrong_channel"
    assert call(client, LIST.format("manager"), {}, token=token).json()["code"] == "wrong_channel"


def test_the_manager_detail(client, world, token, manager, assets):
    row = checked(client, token, assets["cam"])
    one = call(client, DETAIL, {"asset_check_id": row["asset_check_id"]}, token=manager).json()
    assert one["code"] == "ok" and one["data"]["photo_url"].startswith("/api/v1/manager/photos/")
    assert call(client, DETAIL, {"asset_check_id": str(uuid7())}, token=manager).json()["code"] \
        == "unknown_asset_check"
    assert call(client, "/api/v1/operator/asset-checks/detail", {"asset_check_id": row["asset_check_id"]},
                token=token).json()["code"] == "wrong_channel"


def test_web_list_is_read_only(client, world, token, assets):
    checked(client, token, assets["cam"])
    checked(client, token, assets["cam"], status="active", remarks="")
    browser = shares.web_client(world)
    page = browser.get("/fleet/asset-check/list/")
    assert page.status_code == 200 and len(page.context["rows"]) == 2
    assert len(browser.get("/fleet/asset-check/list/?status=needs_inspection").context["rows"]) == 1
    assert len(browser.get("/fleet/asset-check/list/?q=CAM-1").context["rows"]) == 2
    assert browser.get(page.context["rows"][0]["full"]).status_code == 200

    assets_page = browser.get("/fleet/asset/list/")
    assert assets_page.status_code == 200

    RolePermission.objects.filter(role=browser.role, page__code="fleet.asset_check").update(can_read=False)
    assert browser.get("/fleet/asset-check/list/").status_code == 403


# -- to_datetime: this business day so far (owner, 4 Dec 2026) ----------------------------


def _day_start(world, at):
    import datetime

    from apps.company.models import CompanyConfig

    CompanyConfig.objects.update_or_create(company=world["company"],
                                           defaults={"report_day_start": datetime.time(*at) if at else None})


def _checks_at(client, token, assets, *times):
    for at in times:
        checked(client, token, assets["cam"], checked_at=at, status="active")


def _window(client, token, **request_data):
    body = call(client, LIST.format("operator"), request_data, token=token).json()
    assert body["code"] == "ok", body
    return body["data"]


def test_to_datetime_returns_this_business_day_up_to_that_time(client, world, token, assets):
    _day_start(world, (4, 0))
    _checks_at(client, token, assets, "2026-12-04 03:59:59", "2026-12-04 04:00:00", "2026-12-04 21:15:00",
               "2026-12-04 21:15:01")
    data = _window(client, token, to_datetime="2026-12-04 21:15:00")
    assert [c["checked_at"] for c in data["checks"]] == ["2026-12-04 21:15:00", "2026-12-04 04:00:00"]
    assert (data["from_datetime"], data["to_datetime"]) == ("2026-12-04 04:00:00", "2026-12-04 21:15:00")


def test_after_midnight_belongs_to_the_day_before(client, world, token, assets):
    _day_start(world, (4, 0))
    _checks_at(client, token, assets, "2026-12-04 03:00:00", "2026-12-04 18:00:00", "2026-12-05 01:00:00")
    data = _window(client, token, to_datetime="2026-12-05 01:30:00")
    assert [c["checked_at"] for c in data["checks"]] == ["2026-12-05 01:00:00", "2026-12-04 18:00:00"]
    assert data["from_datetime"] == "2026-12-04 04:00:00"


def test_no_day_start_saved_means_midnight(client, world, token, assets):
    _day_start(world, None)
    _checks_at(client, token, assets, "2026-12-03 23:59:00", "2026-12-04 00:00:00", "2026-12-04 09:00:00")
    data = _window(client, token, to_datetime="2026-12-04 10:00:00")
    assert [c["checked_at"] for c in data["checks"]] == ["2026-12-04 09:00:00", "2026-12-04 00:00:00"]
    assert data["from_datetime"] == "2026-12-04 00:00:00"


def test_to_datetime_keeps_mine_and_status(client, world, token, assets):
    _day_start(world, (4, 0))
    checked(client, token, assets["cam"], checked_at="2026-12-04 10:00:00", status="active")
    checked(client, token, assets["cam"], checked_at="2026-12-04 11:00:00", status="needs_inspection")
    other = orders.sign_in_tablet(client, world, code="OPR002", installation_id="till-2", branch=world["adc1"])
    checked(client, other, assets["cam"], checked_at="2026-12-04 12:00:00", status="active")
    assert _window(client, token, to_datetime="2026-12-04 20:00:00")["total"] == 3
    assert _window(client, token, to_datetime="2026-12-04 20:00:00", mine=True)["total"] == 2
    assert _window(client, token, to_datetime="2026-12-04 20:00:00", status="active")["total"] == 2


def test_to_datetime_with_dates_is_refused(client, world, token, assets):
    for dates in ({"from_date": "2026-12-04"}, {"to_date": "2026-12-04"}):
        response = call(client, LIST.format("operator"), {"to_datetime": "2026-12-04 20:00:00", **dates},
                        token=token)
        assert (response.status_code, response.json()["code"]) == (400, "invalid_request")
        assert "to_datetime" in response.json()["data"]["errors"]
    bad = call(client, LIST.format("operator"), {"to_datetime": "2026-12-04"}, token=token)
    assert (bad.status_code, bad.json()["code"]) == (400, "invalid_request")


def test_dates_alone_work_as_before_and_carry_no_window(client, world, token, assets):
    _checks_at(client, token, assets, "2026-12-03 10:00:00", "2026-12-04 10:00:00")
    data = _window(client, token, from_date="2026-12-04", to_date="2026-12-04")
    assert data["total"] == 1 and "from_datetime" not in data and "to_datetime" not in data
