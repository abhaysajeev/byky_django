"""Warehouse service on the web Service Requests page (owner, 10 Dec 2026):
a Needs warehouse service filter, an ERPNext column, and Raise Warehouse
Service -- approved at once and sent to ERPNext. Tablet reports still go to
ERPNext only on approval (test_service_erpnext)."""

import json

import pytest
from django.test import Client

from apps.fleet.models import (
    IssueTarget,
    IssueType,
    ServiceErpState,
    ServiceRequest,
    ServiceRequestStatus,
)
from apps.fleet.tests import test_service_erpnext as erp
from apps.fleet.tests import test_service_requests as reports
from apps.fleet.tests import test_warehouse_service as warehouse
from apps.integrations.models import ErpnextOutbound
from apps.portal.models import Role, RolePermission
from apps.rental.models import DecisionChannel
from apps.rental.tests import test_order_api as orders
from core.enums import Channel
from core.models import User

world, token, fresh_throttle, shop = orders.world, orders.token, orders.fresh_throttle, orders.shop
manager, workshop, erpnext_on = reports.manager, warehouse.workshop, erp.erpnext_on
RAISE, VEHICLES, LIST = "/fleet/service-request/raise/", "/fleet/service-request/vehicles/", "/fleet/service-request/list/"


@pytest.fixture
def office(world):
    role = Role.objects.get(company=world["company"], name="Operator")
    User.objects.create_user("sara.k", orders.fare_api.PASSWORD, display_name="Sara K", company=world["company"],
                             role=role, allowed_channels=[Channel.WEB])
    browser = Client()
    browser.post("/login/", {"username": "sara.k", "password": orders.fare_api.PASSWORD})
    browser.role = role
    return browser


def raise_(browser, **data):
    return browser.post(RAISE, data=json.dumps(data), content_type="application/json")


def test_raise_is_approved_at_once_and_sent_to_erpnext(office, world, shop, workshop, erpnext_on,
                                                       django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        response = raise_(office, branch=world["adc1"].pk, vehicle=shop["mo41"].pk, issue_type=workshop.pk,
                          issue="Frame cracked at the weld")

    assert response.status_code == 200 and response.json()["ok"] is True, response.content
    req = ServiceRequest.objects.get()
    assert req.status == ServiceRequestStatus.APPROVED and req.needs_warehouse_service
    assert req.device_id is None and req.decided_channel == DecisionChannel.WEB
    assert req.requested_by.username == "sara.k" and req.issue == "Frame cracked at the weld"
    assert req.erp_state == ServiceErpState.QUEUED
    row = ErpnextOutbound.objects.get(ref=f"RMS-{req.request_no}")
    assert row.payload["data"]["vehicle_number"] == "MO 41"
    assert erpnext_on == [row.pk]
    assert response.json()["redirect"] == f"/fleet/service-request/{req.pk}/"

    detail = office.get(response.json()["redirect"])
    assert b"Raised on the web" in detail.content


@pytest.mark.parametrize(("change", "message"), [
    ({"issue_type": "plain"}, "not a Needs Warehouse Service"),
    ({"vehicle": "away"}, "not at this station"),            # MO 99 is at Corniche 2
    ({"branch": None}, "Pick the station"),
    ({"vehicle": None}, "Pick the vehicle"),
    ({"issue": ""}, "Describe the issue"),
])
def test_what_raise_refuses(office, world, shop, workshop, change, message):
    plain = IssueType.objects.create(company=world["company"], name="Bell", applies_to=IssueTarget.VEHICLE)
    data = {"branch": world["adc1"].pk, "vehicle": shop["mo41"].pk, "issue_type": workshop.pk, "issue": "Cracked"}
    for key, value in change.items():
        data[key] = {"plain": plain.pk, "away": shop["away"].pk}.get(value, value)

    response = raise_(office, **data)

    assert response.status_code == 400 and message in response.json()["errors"][0]["message"]
    assert not ServiceRequest.objects.exists()


def test_a_vehicle_with_an_open_request_is_refused_and_not_listed(client, office, world, token, shop, workshop):
    reports.reported(client, token, reports.vehicle_report(shop["mo41"]))      # a pending tablet report

    response = raise_(office, branch=world["adc1"].pk, vehicle=shop["mo41"].pk, issue_type=workshop.pk,
                      issue="Cracked")

    assert response.status_code == 400 and "Already reported" in response.json()["errors"][0]["message"]
    listed = [v["id"] for v in office.get(VEHICLES, {"branch": world["adc1"].pk}).json()["vehicles"]]
    assert shop["mo41"].pk not in listed and shop["dc02"].pk in listed


def test_raise_needs_the_approve_right(office, world, shop, workshop):
    RolePermission.objects.filter(role=office.role, page__code="fleet.service_request").update(can_approve=False)

    response = raise_(office, branch=world["adc1"].pk, vehicle=shop["mo41"].pk, issue_type=workshop.pk,
                      issue="Cracked")

    assert response.status_code == 403 and not ServiceRequest.objects.exists()
    assert b"Raise Warehouse Service" not in office.get(LIST).content


def test_the_warehouse_filter_and_the_erpnext_column(client, office, world, token, shop, manager, workshop,
                                                     erpnext_on, django_capture_on_commit_callbacks):
    plain = IssueType.objects.create(company=world["company"], name="Bell", applies_to=IssueTarget.VEHICLE)
    with django_capture_on_commit_callbacks(execute=True):
        erp.approved(client, token, manager, shop["mo42"], plain)
        sent = erp.approved(client, token, manager, shop["mo41"], workshop)

    every = office.get(LIST, {"tab": "approved"}).context["rows"]
    only = office.get(LIST, {"tab": "approved", "warehouse": "1"})

    assert len(every) == 2 and [r["request_no"] for r in only.context["rows"]] == [sent.request_no]
    assert only.context["filtered"] and only.context["tabs"][1]["count"] == 1
    [row] = only.context["rows"]
    assert row["erp"] == {"label": "Sending to ERPNext", "badge": "pending"}
    assert next(r for r in every if r["request_no"] != sent.request_no)["erp"] is None
    assert b"Raise Warehouse Service" in only.content and b"Frame cracked" in only.content


def test_the_list_and_the_detail_load_their_own_scripts(client, office, world, token, shop):
    """The detail page's Approve / Reject / Back in service buttons live in
    byky-service-request.js; the list's drawer in byky-service-request-list.js
    (10 Dec 2026: one file once replaced the other and the buttons stopped)."""
    from django.conf import settings

    row = reports.reported(client, token, reports.vehicle_report(shop["mo41"]))
    listed = office.get(LIST).content.decode()
    detail = office.get(f"/fleet/service-request/{row['request_sync_id']}/").content.decode()

    assert "js/byky-service-request-list.js" in listed and "js/byky-service-request.js" not in listed
    assert "js/byky-service-request.js" in detail
    script = (settings.BASE_DIR / "static/js/byky-service-request.js").read_text()
    assert "data-sr-go" in script and "drawerServiceRequest" not in script
