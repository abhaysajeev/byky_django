"""Service requests and ERPNext (owner, 30 Nov 2026): an approved Needs
Warehouse Service request on a vehicle is sent to ERPNext as a Service
Request; Back in service waits until ERPNext reports it serviced or closed.
Other requests -- and every request while ERPNext is not set up -- behave as
before."""

import json
import uuid

import pytest

from apps.fleet import service_requests
from apps.fleet.models import (
    IssueTarget,
    IssueType,
    ServiceErpState,
    ServiceRequest,
    ServiceRequestStatus,
)
from apps.fleet.tests import test_service_requests as reports
from apps.fleet.tests import test_warehouse_service as warehouse
from apps.integrations import outbound
from apps.integrations.models import ErpnextMessage, ErpnextOutbound, ErpnextToken, MessageStatus
from apps.integrations.services import hash_token
from apps.rental.tests import test_order_api as orders

world, token, fresh_throttle, shop = orders.world, orders.token, orders.fresh_throttle, orders.shop
manager, workshop = reports.manager, warehouse.workshop
TOKEN = "erp-service-token"
CALLBACK = "/api/v1/integrations/erpnext/service-request"


@pytest.fixture
def erpnext_on(settings, monkeypatch):
    """ERPNext set up, but nothing really sent: the worker hand-off is recorded."""
    settings.ERPNEXT_BASE_URL, settings.ERPNEXT_API_KEY, settings.ERPNEXT_API_SECRET = "http://erp.test", "k", "s"
    handed = []
    monkeypatch.setattr(outbound, "hand_to_worker", handed.append)
    return handed


@pytest.fixture
def erp_token(db):
    return ErpnextToken.objects.create(label="erp", token_hash=hash_token(TOKEN))


def approved(client, token, manager, vehicle, issue_type):
    row = warehouse.report_with(client, token, vehicle, issue_type)
    warehouse.decide(client, manager, reports.APPROVE, row)
    return ServiceRequest.objects.get(pk=row["request_sync_id"])


def answer(client, req, action, capture):
    body = {"event_id": str(uuid.uuid4()), "doctype": "Service Request", "name": f"RMS-{req.request_no}",
            "action": action, "modified": "2026-11-30 12:00:00", "sent_at": "2026-11-30 12:00:01",
            "company": "BYKY", "data": {"remarks": "No fault found" if action == "closed" else "Brake pads"}}
    with capture(execute=True):
        response = client.post(CALLBACK, data=json.dumps(body), content_type="application/json",
                               HTTP_AUTHORIZATION=f"Bearer {TOKEN}")
    assert response.status_code == 200, response.content
    return ErpnextMessage.objects.get(event_id=body["event_id"])


def back_in_service(req, world):
    return service_requests.complete(req.decided_by, req.pk, [world["company"].pk], "Checked")


def test_only_a_warehouse_service_request_is_sent(client, world, token, shop, manager, workshop, erpnext_on,
                                                 django_capture_on_commit_callbacks):
    plain = IssueType.objects.create(company=world["company"], name="Bell", applies_to=IssueTarget.VEHICLE)
    with django_capture_on_commit_callbacks(execute=True):
        ordinary = approved(client, token, manager, shop["mo42"], plain)
        sent = approved(client, token, manager, shop["mo41"], workshop)

    assert ordinary.erp_state == "" and not ErpnextOutbound.objects.filter(ref=f"RMS-{ordinary.request_no}")
    row = ErpnextOutbound.objects.get(ref=f"RMS-{sent.request_no}")
    assert row.payload["data"]["vehicle_number"] == "MO 41"
    assert sent.erp_state == ServiceErpState.QUEUED
    assert erpnext_on == [row.pk]
    back_in_service(ordinary, world)                    # untouched by ERPNext


def test_without_erpnext_set_up_nothing_waits(client, world, token, shop, manager, workshop):
    req = approved(client, token, manager, shop["mo41"], workshop)

    assert req.erp_state == ""
    assert back_in_service(req, world).status == ServiceRequestStatus.COMPLETED


@pytest.mark.parametrize("action, state", [("serviced", ServiceErpState.SERVICED), ("closed", ServiceErpState.CLOSED)])
def test_back_in_service_waits_for_erpnext(client, world, token, shop, manager, workshop, erpnext_on, erp_token,
                                          django_capture_on_commit_callbacks, action, state):
    req = approved(client, token, manager, shop["mo41"], workshop)

    with pytest.raises(service_requests.ServiceRefused, match="Waiting for ERPNext"):
        back_in_service(req, world)

    message = answer(client, req, action, django_capture_on_commit_callbacks)
    req.refresh_from_db()
    assert (message.status, req.erp_state, req.status) == (MessageStatus.APPLIED, state, ServiceRequestStatus.APPROVED)
    assert req.erp_note in ("Brake pads", "No fault found")
    assert back_in_service(req, world).status == ServiceRequestStatus.COMPLETED
    # Still off rent until then; back on rent now.
    assert reports.vehicle_row(client, token, shop["mo41"])["can_rent"] is True


def test_a_failed_send_shows_and_can_be_retried(client, world, token, shop, manager, workshop, erpnext_on):
    req = approved(client, token, manager, shop["mo41"], workshop)
    row = ErpnextOutbound.objects.get(ref=f"RMS-{req.request_no}")
    row.status, row.last_error = "rejected", "Unknown vehicle MO 41"
    row.save()
    outbound.reflect(row)
    req.refresh_from_db()
    assert (req.erp_state, req.erp_note) == (ServiceErpState.FAILED, "Unknown vehicle MO 41")

    service_requests.retry_erpnext(req.decided_by, req.pk, [world["company"].pk])

    req.refresh_from_db()
    row.refresh_from_db()
    assert (req.erp_state, row.status) == (ServiceErpState.QUEUED, "pending")
    assert ErpnextOutbound.objects.filter(ref=f"RMS-{req.request_no}").count() == 1


@pytest.mark.parametrize("case", ["unknown", "never_sent", "done"])
def test_an_answer_that_does_not_fit_is_a_problem(client, world, token, shop, manager, workshop, erpnext_on,
                                                  erp_token, django_capture_on_commit_callbacks, case):
    req = approved(client, token, manager, shop["mo41"], workshop)
    if case == "unknown":
        req.request_no = "SRV-XX-99999"
    elif case == "never_sent":
        ServiceRequest.objects.filter(pk=req.pk).update(erp_state="")
    else:
        answer(client, req, "serviced", django_capture_on_commit_callbacks)
        back_in_service(req, world)

    message = answer(client, req, "closed", django_capture_on_commit_callbacks)

    assert message.status == MessageStatus.PROBLEM, message.problems


def test_the_request_page_shows_the_erpnext_state(client, world, token, shop, manager, workshop, erpnext_on):
    from apps.portal.models import Role
    from apps.portal.services import grant_all
    from core.enums import Channel
    from core.models import User

    req = approved(client, token, manager, shop["mo41"], workshop)
    role = Role.objects.create(company=world["company"], name="Ops")
    grant_all(role)
    User.objects.create_user("ops.web", "pw-Ops-12345", company=world["company"], role=role,
                             allowed_channels=[Channel.WEB])
    client.post("/login/", {"username": "ops.web", "password": "pw-Ops-12345"})

    page = client.get(f"/fleet/service-request/{req.pk}/").content.decode()

    assert "Sending to ERPNext" in page
    assert "possible once ERPNext reports it serviced or closed" in page
