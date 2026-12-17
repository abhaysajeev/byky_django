"""ERPNext > ERPNext Inbox and Privileges, and who sees the ERPNext group."""

import pytest
from django.apps import apps as django_apps
from django.utils import timezone

from apps.integrations.models import ErpnextMessage
from apps.portal.models import Page, Role, RolePermission
from apps.portal.tests.test_rbac_screens import admin, company, visitor  # noqa: F401  (fixtures)

LIST, PRIVILEGES = "/integrations/erpnext/inbox/", "/integrations/privileges/"


def message(n=1, **fields):
    values = {
        "event_id": f"evt-{n}", "slug": "branch", "doctype": "Branch", "erp_name": f"CREEK PARK {n}",
        "action": "create", "erp_modified": "2026-11-19 10:42:07", "company_name": "BYKY",
        "payload": {"event_id": f"evt-{n}", "data": {"branch": f"CREEK PARK {n}", "branch_code": f"CP{n}",
                                                     "geo": {"lat": 25.2}}},
        "received_at": timezone.now(),
    }
    values.update(fields)
    return ErpnextMessage.objects.create(**values)


def detail(m):
    return f"/integrations/erpnext/inbox/{m.pk}/"


def test_the_inbox_lists_one_row_per_record_with_readable_titles(admin):  # noqa: F811
    message(1)
    message(2, slug="vehicle", doctype="Serial No", erp_name="BE314", action="update")
    message(3, received_at=timezone.now() + timezone.timedelta(minutes=1))  # CREEK PARK 3: its own record
    message(4, erp_name="CREEK PARK 1", received_at=timezone.now() + timezone.timedelta(minutes=2))

    body = admin.get(LIST).content.decode()

    assert "Branch · CREEK PARK 1" in body and "Vehicle · BE314" in body
    assert "3 records" in body and "+1 earlier" in body          # CREEK PARK 1 sent twice: one row
    assert "To approve" in body and "Older / replaced" in body
    assert 'class="scr-erp-chip' in body and "Vehicle <span>1</span>" in body


@pytest.mark.parametrize("query,shown,hidden", [
    ("doctype=Serial+No", "BE314", "CREEK PARK 1"),
    ("q=be31", "BE314", "CREEK PARK 1"),
    ("tab=rejected", None, "CREEK PARK 1"),
])
def test_the_inbox_filters(admin, query, shown, hidden):  # noqa: F811
    message(1)
    message(2, slug="vehicle", doctype="Serial No", erp_name="BE314", action="update")

    body = admin.get(f"{LIST}?{query}").content.decode()

    assert (shown is None or shown in body) and hidden not in body


def test_a_message_opens_organised_with_technical_details_folded(admin):  # noqa: F811
    m = message(1)

    body = admin.get(detail(m)).content.decode()

    assert "Branch · CREEK PARK 1" in body and "What will change in RMS" in body and "From ERPNext" in body
    assert "History of this record" in body and "evt-1" in body and "Whole message as received" in body


def test_an_unreadable_message_shows_its_raw_body(admin):  # noqa: F811
    m = message(1, payload=None, raw_body="not json at all", erp_name="", problems=["body is not valid JSON"])
    body = admin.get(detail(m)).content.decode()
    assert "not json at all" in body and "body is not valid JSON" in body


def _prepared_brand():
    import json
    import uuid

    from apps.integrations import pipeline, services

    raw = json.dumps({"event_id": str(uuid.uuid4()), "doctype": "Brand", "name": "BERG", "action": "create",
                      "modified": "2026-11-30 10:00:00", "company": "", "data": {"name": "BERG", "brand": "Berg"}})
    m, _ = services.receive("brand", raw.encode(), token=None, source_ip=None, user_agent="")
    return pipeline.prepare(m.pk)


def test_approve_from_the_page_writes_to_rms(admin):  # noqa: F811
    from apps.fleet.models import Brand

    m = _prepared_brand()
    body = admin.get(detail(m)).content.decode()
    assert "data-erp-approve" in body and "Brand code" in body

    reply = admin.post(f"{detail(m)}approve/", data="{}", content_type="application/json").json()

    assert reply["ok"] and Brand.objects.filter(brand_code="BERG").exists()


def test_reject_and_bulk_from_the_screens(admin):  # noqa: F811
    from apps.fleet.models import Brand

    m = _prepared_brand()
    refused = admin.post(f"{detail(m)}reject/", data='{"note": ""}', content_type="application/json")
    assert refused.status_code == 409
    assert admin.post(f"{detail(m)}reject/", data='{"note": "Test"}', content_type="application/json").json()["ok"]

    m2 = _prepared_brand()
    ErpnextMessage.objects.filter(pk=m2.pk).update(erp_name="BERG2")
    from apps.integrations import pipeline
    ErpnextMessage.objects.filter(pk=m2.pk).update(status="received")
    pipeline.prepare(m2.pk)
    reply = admin.post(f"{LIST}approve/", data=f'{{"ids": [{m2.pk}]}}', content_type="application/json").json()
    assert reply["ok"] and reply["result"]["approved"] == [m2.pk] and Brand.objects.count() == 1


def test_deciding_needs_approve(admin):  # noqa: F811
    m = _prepared_brand()
    RolePermission.objects.filter(role=admin.role, page__code="integrations.erpnext_inbox").update(can_approve=False)
    assert "data-erp-approve" not in admin.get(detail(m)).content.decode()
    assert admin.post(f"{detail(m)}approve/", data="{}", content_type="application/json").status_code == 403
    assert admin.post(f"{LIST}approve/", data=f'{{"ids": [{m.pk}]}}', content_type="application/json").status_code == 403


def test_an_unknown_message_is_not_found(admin):  # noqa: F811
    assert admin.get("/integrations/erpnext/inbox/999999/").status_code == 404


def test_the_inbox_needs_read(visitor):  # noqa: F811
    assert visitor.get(LIST).status_code == 403
    assert visitor.get(PRIVILEGES).status_code == 403


def test_the_privilege_screen_lists_the_erpnext_pages(admin):  # noqa: F811
    body = admin.get(PRIVILEGES).content.decode()
    assert admin.get(PRIVILEGES).status_code == 200 and "ERPNext Inbox" in body


def test_the_sidebar_shows_erpnext_only_to_a_role_that_may_read_it(admin):  # noqa: F811
    assert LIST in admin.get("/dashboard/").content.decode()
    RolePermission.objects.filter(role=admin.role, page__code__startswith="integrations.").update(can_read=False)
    assert LIST not in admin.get("/dashboard/").content.decode()


def test_the_pages_are_registered_with_approve_ready_for_step_two(db):
    inbox = Page.objects.get(code="integrations.erpnext_inbox")
    assert inbox.module.code == "integrations" and inbox.actions == ["read", "approve"]
    assert Page.objects.get(code="integrations.privileges").actions == ["read", "update"]


def test_the_migration_grants_the_pages_to_privilege_admins(company):  # noqa: F811
    import importlib
    migration = importlib.import_module("apps.portal.migrations.0042_erpnext_pages")
    privileges = Page.objects.get(code="system.privileges")
    boss = Role.objects.create(company=company, name="Boss")
    clerk = Role.objects.create(company=company, name="Clerk")
    RolePermission.objects.create(role=boss, page=privileges, can_read=True, can_update=True)
    RolePermission.objects.create(role=clerk, page=privileges, can_read=True)

    migration.apply_registry(django_apps, None)

    inbox = RolePermission.objects.get(role=boss, page__code="integrations.erpnext_inbox")
    assert inbox.can_read and inbox.can_approve
    assert RolePermission.objects.get(role=boss, page__code="integrations.privileges").can_update
    assert not RolePermission.objects.filter(role=clerk, page__module__code="integrations").exists()
