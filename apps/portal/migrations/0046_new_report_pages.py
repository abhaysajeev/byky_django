"""The registry re-applied: Reports gains Discount Details, Cancelled Orders and
Complimentary Orders (client, 14 Dec 2026).

Nothing is granted here, as in 0034 and 0045: roles are given the new screens on the
Reports Privileges screen or with `manage.py sync_role_pages`.
"""

from django.db import migrations

from apps.portal.page_sync import sync


def apply_registry(apps, schema_editor):
    sync(apps)


class Migration(migrations.Migration):

    dependencies = [
        ('portal', '0045_inventory_transfer_page'),
    ]

    operations = [
        migrations.RunPython(apply_registry, migrations.RunPython.noop),
    ]
