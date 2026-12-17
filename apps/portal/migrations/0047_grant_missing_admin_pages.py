"""Live caught up with ERPNext and Suspense Entries (17 Dec 2026).

On live, 0042 (ERPNext pages) and 0043 (Suspense Entries) ran as empty files
before those pages existed, so their grants never happened there: nobody, not
even an administrator, could open ERPNext Inbox, ERPNext Privileges or Suspense
Entries. This grants them -- every action they have -- to the roles that can
change System Privileges, as 0042/0043 meant to.

Only where the role has no row for the page yet: a grant an administrator has
since changed or removed on dev or qa is left as it is.
"""

from django.db import migrations

from apps.portal.page_sync import sync

PAGES = ("integrations.erpnext_inbox", "integrations.privileges", "rental.suspense")
FLAGS = ("create", "read", "update", "delete", "print", "approve")


def grant_missing(apps, schema_editor):
    sync(apps)
    Page = apps.get_model("portal", "Page")
    RolePermission = apps.get_model("portal", "RolePermission")
    admins = set(
        RolePermission.objects.filter(page__code="system.privileges", can_update=True)
        .values_list("role_id", flat=True)
    )
    for page in Page.objects.filter(code__in=PAGES):
        grants = {f"can_{flag}": True for flag in FLAGS if flag in page.actions}
        for role_id in admins:
            RolePermission.objects.get_or_create(role_id=role_id, page=page, defaults=grants)


class Migration(migrations.Migration):

    dependencies = [
        ("portal", "0046_new_report_pages"),
    ]

    operations = [
        migrations.RunPython(grant_missing, migrations.RunPython.noop),
    ]
