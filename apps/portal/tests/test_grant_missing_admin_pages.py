"""portal 0047: ERPNext Inbox, ERPNext Privileges and Suspense Entries for the admins, only where missing."""

import importlib

import pytest
from django.apps import apps as django_apps

from apps.portal.models import Page, Role, RolePermission
from apps.portal.tests import test_every_screen as screens

PAGES = ("integrations.erpnext_inbox", "integrations.privileges", "rental.suspense")
grant_missing = importlib.import_module("apps.portal.migrations.0047_grant_missing_admin_pages").grant_missing

pytestmark = pytest.mark.django_db
company = screens.company


def test_admins_get_the_pages_they_lack_and_others_do_not(company):
    plain = Role.objects.create(company=company, name="Cashier")
    admin = Role.objects.create(company=company, name="Admin")
    RolePermission.objects.create(role=admin, page=Page.objects.get(code="system.privileges"),
                                  can_read=True, can_update=True)
    grant_missing(django_apps, None)
    for code in PAGES:
        page = Page.objects.get(code=code)
        row = RolePermission.objects.get(role=admin, page=page)
        assert row.can_read and (row.can_update or "update" not in page.actions)
        assert not RolePermission.objects.filter(role=plain, page=page).exists()


def test_a_grant_an_admin_already_changed_is_left_alone(company):
    admin = Role.objects.create(company=company, name="Admin")
    RolePermission.objects.create(role=admin, page=Page.objects.get(code="system.privileges"),
                                  can_read=True, can_update=True)
    suspense = Page.objects.get(code="rental.suspense")
    RolePermission.objects.create(role=admin, page=suspense, can_read=True)   # read only, on purpose
    grant_missing(django_apps, None)
    grant_missing(django_apps, None)                                          # and running twice is harmless
    row = RolePermission.objects.get(role=admin, page=suspense)
    assert row.can_read and not row.can_update and not row.can_delete
    assert RolePermission.objects.filter(role=admin, page=suspense).count() == 1
