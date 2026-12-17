"""Inventory Transfer (owner, 30 Nov 2026; apps/fleet/transfers.py): one From
branch, one To branch, many vehicles. Raised in RMS and sent to ERPNext;
ERPNext approves (some or all) or rejects through its callback; RMS confirms --
acknowledge only -- and only then do the vehicles move. A vehicle on rent
moves when it comes back. Cancel only while pending; never two open transfers
for a vehicle; no hand edit of its branch meanwhile."""

import json
import uuid

import pytest

from apps.fleet import transfers
from apps.fleet.forms import VehicleForm
from apps.fleet.models import (
    InventoryTransfer,
    InventoryTransferLine,
    TransferLineStatus,
    TransferStatus,
    Vehicle,
)
from apps.integrations.models import ErpnextMessage, ErpnextOutbound, ErpnextToken, MessageStatus
from apps.integrations.services import hash_token
from apps.portal.models import Role
from apps.portal.services import grant_all
from apps.rental.tests import test_order_api as orders
from apps.rental.tests import test_order_return as returns
from core.enums import Channel
from core.models import User

call = orders.call
world, token, fresh_throttle, shop = orders.world, orders.token, orders.fresh_throttle, orders.shop
TOKEN = "erp-callback-token"
CALLBACK = "/api/v1/integrations/erpnext/vehicle-transfer-request"


@pytest.fixture
def admin(world):
    role = Role.objects.create(company=world["company"], name="Transfers")
    grant_all(role)
    return User.objects.create_user("t.admin", "pw-Transfer-1", display_name="T Admin", company=world["company"],
                                    role=role, allowed_channels=[Channel.WEB])


@pytest.fixture
def web(client, admin):
    client.post("/login/", {"username": "t.admin", "password": "pw-Transfer-1"})
    return client


@pytest.fixture
def erp_token(db):
    return ErpnextToken.objects.create(label="erp", token_hash=hash_token(TOKEN))


def companies(world):
    return [world["company"].pk]


def raise_one(admin, world, shop, codes=("mo41", "dc02"), **kw):
    return transfers.raise_transfer(admin, world["adc1"], world["adc2"], [shop[c].pk for c in codes], **kw)


def answer(client, transfer_no, action, vehicles=None, capture=None):
    body = {"event_id": str(uuid.uuid4()), "doctype": "Vehicle Transfer Request", "name": transfer_no,
            "action": action, "modified": "2026-11-30 11:00:00", "sent_at": "2026-11-30 11:00:01",
            "company": "BYKY", "data": {"vehicles": vehicles or [], "remarks": "Checked by store"}}
    with capture(execute=True):
        response = client.post(CALLBACK, data=json.dumps(body), content_type="application/json",
                               HTTP_AUTHORIZATION=f"Bearer {TOKEN}")
    assert response.status_code == 200 and response.json()["status"] == "received", response.content
    return ErpnextMessage.objects.get(event_id=body["event_id"])


def lines(transfer):
    return {line.vehicle.vehicle_code: line.status for line in transfer.lines.select_related("vehicle")}


# -- Raise --------------------------------------------------------------------------------


def test_a_transfer_is_numbered_and_queued_for_erpnext_with_branch_codes(admin, world, shop):
    transfer = raise_one(admin, world, shop, remarks="Season move")
    second = raise_one(admin, world, shop, codes=("mo42",))

    assert (transfer.transfer_no, second.transfer_no) == ("RMS-VT-00001", "RMS-VT-00002")
    assert transfer.status == TransferStatus.PENDING_ERPNEXT
    assert set(lines(transfer).values()) == {TransferLineStatus.PENDING}
    sent = ErpnextOutbound.objects.get(ref="RMS-VT-00001").payload
    assert sent["action"] == "create"
    data = sent["data"]
    assert (data["source_branch"], data["target_branch"]) == (world["adc1"].short_code, world["adc2"].short_code)
    assert [v["vehicle_number"] for v in data["vehicles"]] == ["MO 41", "DC 02"]
    assert data["remarks"] == "Season move"


@pytest.mark.parametrize("why", ["same", "elsewhere", "inactive", "none"])
def test_raise_refuses_what_cannot_move(admin, world, shop, why):
    if why == "same":
        call_args = (world["adc1"], world["adc1"], [shop["mo41"].pk])
    elif why == "elsewhere":
        call_args = (world["adc1"], world["adc2"], [shop["away"].pk])        # MO 99 is at Corniche 2
    elif why == "inactive":
        Vehicle.objects.filter(pk=shop["mo41"].pk).update(is_active=False)
        call_args = (world["adc1"], world["adc2"], [shop["mo41"].pk])
    else:
        call_args = (world["adc1"], world["adc2"], [])
    with pytest.raises(transfers.TransferRefused):
        transfers.raise_transfer(admin, *call_args)
    assert not InventoryTransfer.objects.exists()


def test_a_vehicle_is_never_on_two_open_transfers(admin, world, shop):
    raise_one(admin, world, shop)

    with pytest.raises(transfers.TransferRefused, match="already on transfer RMS-VT-00001"):
        raise_one(admin, world, shop, codes=("mo41",))


def test_vehicles_stay_rentable_while_pending(client, world, token, shop, admin):
    raise_one(admin, world, shop)

    assert call(client, orders.BOOK, orders.booking(world, shop), token=token).json()["code"] == "ok"


# -- Cancel -------------------------------------------------------------------------------


def test_cancel_while_pending_frees_the_vehicles_and_tells_erpnext(admin, world, shop):
    transfer = raise_one(admin, world, shop)

    with pytest.raises(transfers.TransferRefused):
        transfers.cancel(admin, transfer.pk, companies(world), "  ")
    transfers.cancel(admin, transfer.pk, companies(world), "Raised by mistake")

    transfer.refresh_from_db()
    assert transfer.status == TransferStatus.CANCELLED
    assert set(lines(transfer).values()) == {TransferLineStatus.CANCELLED}
    cancel = ErpnextOutbound.objects.get(ref="RMS-VT-00001/cancel").payload
    assert (cancel["action"], cancel["data"]) == ("cancel", {"transfer_id": "RMS-VT-00001",
                                                              "reason": "Raised by mistake"})
    raise_one(admin, world, shop)                       # the vehicles are free again


def test_cancel_is_refused_once_erpnext_approved(client, admin, world, shop, erp_token,
                                                django_capture_on_commit_callbacks):
    transfer = raise_one(admin, world, shop)
    answer(client, transfer.transfer_no, "approved", ["MO 41", "DC 02"], django_capture_on_commit_callbacks)

    with pytest.raises(transfers.TransferRefused, match="pending ERPNext"):
        transfers.cancel(admin, transfer.pk, companies(world), "Too late")


# -- ERPNext's answer ---------------------------------------------------------------------


def test_a_partial_approval_approves_the_listed_vehicles_only(client, admin, world, shop, erp_token,
                                                             django_capture_on_commit_callbacks):
    transfer = raise_one(admin, world, shop)

    message = answer(client, transfer.transfer_no, "approved", [{"vehicle_number": "MO 41"}],
                     django_capture_on_commit_callbacks)

    transfer.refresh_from_db()
    assert transfer.status == TransferStatus.ERPNEXT_APPROVED
    assert lines(transfer) == {"MO 41": TransferLineStatus.APPROVED, "DC 02": TransferLineStatus.REJECTED}
    assert (message.status, message.applied_pk) == (MessageStatus.APPLIED, str(transfer.pk))
    assert transfer.erpnext_note == "Checked by store"


def test_a_rejection_rejects_every_vehicle(client, admin, world, shop, erp_token, django_capture_on_commit_callbacks):
    transfer = raise_one(admin, world, shop)

    answer(client, transfer.transfer_no, "rejected", capture=django_capture_on_commit_callbacks)

    transfer.refresh_from_db()
    assert transfer.status == TransferStatus.REJECTED
    assert set(lines(transfer).values()) == {TransferLineStatus.REJECTED}


@pytest.mark.parametrize("case", ["unknown", "cancelled", "twice", "stranger"])
def test_an_answer_that_does_not_fit_is_kept_as_a_problem_and_moves_nothing(
        client, admin, world, shop, erp_token, django_capture_on_commit_callbacks, case):
    transfer = raise_one(admin, world, shop)
    name, vehicles = transfer.transfer_no, ["MO 41"]
    if case == "unknown":
        name = "RMS-VT-09999"
    elif case == "cancelled":
        transfers.cancel(admin, transfer.pk, companies(world), "Not needed")
    elif case == "twice":
        answer(client, name, "approved", vehicles, django_capture_on_commit_callbacks)
    else:
        vehicles = ["MO 99"]                                # not on this transfer

    message = answer(client, name, "rejected" if case == "twice" else "approved", vehicles,
                     django_capture_on_commit_callbacks)

    assert message.status == MessageStatus.PROBLEM, message.problems
    assert message.problems and message.problems[0].startswith("RMS: ")
    assert Vehicle.objects.get(pk=shop["mo41"].pk).current_branch == world["adc1"]


def test_a_callback_with_a_master_action_is_an_envelope_problem(client, admin, world, shop, erp_token,
                                                                django_capture_on_commit_callbacks):
    transfer = raise_one(admin, world, shop)

    message = answer(client, transfer.transfer_no, "create", ["MO 41"], django_capture_on_commit_callbacks)

    assert message.status == MessageStatus.PROBLEM
    transfer.refresh_from_db()
    assert transfer.status == TransferStatus.PENDING_ERPNEXT


# -- Confirm and move ---------------------------------------------------------------------


def approved(client, admin, world, shop, capture, codes=("MO 41", "DC 02")):
    transfer = raise_one(admin, world, shop)
    answer(client, transfer.transfer_no, "approved", list(codes), capture)
    return transfer


def test_confirm_moves_the_approved_vehicles_only(client, admin, world, shop, erp_token,
                                                 django_capture_on_commit_callbacks):
    transfer = approved(client, admin, world, shop, django_capture_on_commit_callbacks, codes=("MO 41",))

    transfers.confirm(admin, transfer.pk, companies(world))

    transfer.refresh_from_db()
    assert (transfer.status, transfer.confirmed_by) == (TransferStatus.CONFIRMED, admin)
    assert Vehicle.objects.get(pk=shop["mo41"].pk).current_branch == world["adc2"]
    assert Vehicle.objects.get(pk=shop["dc02"].pk).current_branch == world["adc1"]
    assert lines(transfer)["MO 41"] == TransferLineStatus.MOVED
    with pytest.raises(transfers.TransferRefused):
        transfers.confirm(admin, transfer.pk, companies(world))


def test_a_rented_vehicle_moves_when_it_is_returned(client, world, token, shop, admin, erp_token,
                                                   django_capture_on_commit_callbacks):
    booked = orders.booking(world, shop)
    assert call(client, orders.BOOK, booked, token=token).json()["code"] == "ok"
    transfer = approved(client, admin, world, shop, django_capture_on_commit_callbacks)

    transfers.confirm(admin, transfer.pk, companies(world))

    assert set(lines(transfer).values()) == {TransferLineStatus.WAITING_RETURN}
    assert Vehicle.objects.get(pk=shop["mo41"].pk).current_branch == world["adc1"]

    with django_capture_on_commit_callbacks(execute=True):
        assert call(client, returns.RETURN, returns.back(booked, 0), token=token).json()["code"] == "ok"

    assert lines(transfer) == {"MO 41": TransferLineStatus.MOVED, "DC 02": TransferLineStatus.WAITING_RETURN}
    assert Vehicle.objects.get(pk=shop["mo41"].pk).current_branch == world["adc2"]
    assert Vehicle.objects.get(pk=shop["dc02"].pk).current_branch == world["adc1"]


def test_the_sweep_moves_a_held_vehicle_no_longer_on_rent(client, world, token, shop, admin, erp_token,
                                                         django_capture_on_commit_callbacks):
    booked = orders.booking(world, shop)
    assert call(client, orders.BOOK, booked, token=token).json()["code"] == "ok"
    transfer = approved(client, admin, world, shop, django_capture_on_commit_callbacks)
    transfers.confirm(admin, transfer.pk, companies(world))
    # Back without the hook having run (e.g. a parked return recorded later).
    InventoryTransferLine.objects.filter(transfer=transfer).count()
    from apps.rental.models import OrderItem, OrderItemStatus

    OrderItem.objects.filter(order_id=booked["sync_id"]).update(status=OrderItemStatus.RETURNED)

    assert transfers.sweep() == 2
    assert set(lines(transfer).values()) == {TransferLineStatus.MOVED}
    assert transfers.sweep() == 0                       # moved exactly once


# -- Hand edits ---------------------------------------------------------------------------


def test_a_vehicle_on_an_open_transfer_cannot_change_branch_by_hand(admin, world, shop):
    vehicle = shop["mo41"]

    def form(branch):
        data = {"company": world["company"].pk, "vehicle_code": vehicle.vehicle_code,
                "vehicle_name": vehicle.vehicle_name, "vehicle_type": vehicle.vehicle_type_id,
                "uom": vehicle.uom_id, "rfid_epc": "", "is_available": "on",
                "current_branch": branch.pk, "is_active": "on"}
        return VehicleForm(data=data, instance=Vehicle.objects.get(pk=vehicle.pk), user=admin)

    assert form(world["adc2"]).is_valid(), form(world["adc2"]).errors
    raise_one(admin, world, shop, codes=("mo41",))

    moved = form(world["adc2"])
    assert not moved.is_valid()
    assert "RMS-VT-00001" in str(moved.errors["current_branch"])
    assert form(world["adc1"]).is_valid()               # other edits still allowed


# -- Screens ------------------------------------------------------------------------------


def test_the_screens_raise_list_and_show_a_transfer(web, world, shop):
    picker = web.get(f"/fleet/transfer/vehicles/?branch={world['adc1'].pk}").json()["vehicles"]
    assert {v["id"] for v in picker} >= {shop["mo41"].pk, shop["dc02"].pk}
    assert shop["away"].pk not in {v["id"] for v in picker}

    body = web.post("/fleet/transfer/raise/", data=json.dumps({
        "from_branch": world["adc1"].pk, "to_branch": world["adc2"].pk,
        "vehicles": [str(shop["mo41"].pk)], "remarks": ""}), content_type="application/json").json()
    assert body["ok"] is True, body
    transfer = InventoryTransfer.objects.get()

    picker = web.get(f"/fleet/transfer/vehicles/?branch={world['adc1'].pk}").json()["vehicles"]
    assert shop["mo41"].pk not in {v["id"] for v in picker}          # already on a transfer
    page = web.get("/fleet/transfer/list/")
    assert page.status_code == 200 and transfer.transfer_no in page.content.decode()
    detail = web.get(f"/fleet/transfer/{transfer.pk}/").content.decode()
    assert "Cancel transfer" in detail and "MO 41" in detail

    refused = web.post("/fleet/transfer/raise/", data=json.dumps({
        "from_branch": world["adc1"].pk, "to_branch": world["adc1"].pk, "vehicles": [str(shop["dc02"].pk)]}),
        content_type="application/json")
    assert refused.status_code == 400
    assert refused.json()["errors"][0]["field"] == "To branch"
