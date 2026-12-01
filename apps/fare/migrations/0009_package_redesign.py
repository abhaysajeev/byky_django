"""Package redesign (owner, 1 Dec 2026): Branch Wise covers several branches;
free items are flagged Promotion Item rows; Free Item Selectable is its own
list with a pick-up-to count; time slabs carry times only.

Existing packages keep their branch (copied into `branches` before the old
column goes). The old Free Promotion Items / Free Item Time Slabs rows are
dropped (none in use, owner 1 Dec 2026), and a package that had the old Free
Item Selectable switch on -- which meant something else -- has it switched
off, since it has no selectable list or count yet.
"""

import django.db.models.deletion
from django.db import migrations, models


def copy_branch(apps, schema_editor):
    Package = apps.get_model("fare", "Package")
    for package in Package.objects.filter(branch__isnull=False):
        package.branches.add(package.branch_id)


def selectable_off(apps, schema_editor):
    apps.get_model("fare", "Package").objects.filter(free_item_selectable=True).update(free_item_selectable=False)


class Migration(migrations.Migration):

    dependencies = [
        ('company', '0018_financial_year_start'),
        ('core', '0005_user_employee'),
        ('fare', '0008_include_regular_discounts'),
        ('fleet', '0017_asset_check_photo_optional'),
    ]

    operations = [
        migrations.CreateModel(
            name='PackageSelectableItem',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('package_minutes', models.PositiveSmallIntegerField()),
            ],
            options={
                'db_table': 'package_selectable_item',
            },
        ),
        migrations.CreateModel(
            name='PackageTimeSlab',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('date_mode', models.CharField(choices=[('all_dates', 'All Dates'), ('specific_date', 'Specific Date')], default='all_dates', max_length=15)),
                ('specific_date', models.DateField(blank=True, null=True)),
                ('day', models.CharField(choices=[('all_days', 'All Days'), ('monday', 'Monday'), ('tuesday', 'Tuesday'), ('wednesday', 'Wednesday'), ('thursday', 'Thursday'), ('friday', 'Friday'), ('saturday', 'Saturday'), ('sunday', 'Sunday')], default='all_days', max_length=10)),
                ('from_time', models.TimeField()),
                ('to_time', models.TimeField()),
            ],
            options={
                'db_table': 'package_time_slab',
            },
        ),
        migrations.RemoveField(
            model_name='packagefreeitem',
            name='package',
        ),
        migrations.RemoveField(
            model_name='packagefreeitem',
            name='vehicle_type',
        ),
        migrations.RemoveField(
            model_name='packagefreeitemtimeslab',
            name='package',
        ),
        migrations.RemoveField(
            model_name='packagefreeitemtimeslab',
            name='vehicle_type',
        ),
        migrations.RemoveConstraint(
            model_name='package',
            name='package_scope_matches_level',
        ),
        migrations.AddField(
            model_name='package',
            name='branches',
            field=models.ManyToManyField(blank=True, db_table='package_branch', related_name='packages', to='company.branch'),
        ),
        migrations.RunPython(copy_branch, migrations.RunPython.noop),
        migrations.RemoveField(
            model_name='package',
            name='branch',
        ),
        migrations.RemoveField(
            model_name='package',
            name='free_item_selectable_note',
        ),
        migrations.RemoveField(
            model_name='package',
            name='free_or_package_price',
        ),
        migrations.AddField(
            model_name='package',
            name='all_items_mandatory',
            field=models.BooleanField(default=False, verbose_name='All Promotion Items Mandatory'),
        ),
        migrations.AddField(
            model_name='package',
            name='free_items_selectable_count',
            field=models.PositiveSmallIntegerField(blank=True, null=True, verbose_name='No. of Free Items Selectable'),
        ),
        migrations.AddField(
            model_name='packageitem',
            name='is_free',
            field=models.BooleanField(default=False),
        ),
        migrations.AddConstraint(
            model_name='package',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('level', 'location'), ('location__isnull', False)), models.Q(models.Q(('level', 'location'), _negated=True), ('location__isnull', True)), _connector='OR'), name='package_location_matches_level'),
        ),
        migrations.RunPython(selectable_off, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name='package',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('free_item_selectable', False), ('free_items_selectable_count__isnull', True)), models.Q(('free_item_selectable', True), ('free_items_selectable_count__gte', 1), ('free_items_selectable_count__isnull', False)), _connector='OR'), name='package_selectable_count'),
        ),
        migrations.AddConstraint(
            model_name='packageitem',
            constraint=models.CheckConstraint(condition=models.Q(('is_free', False), models.Q(('value__gte', 1), ('value__isnull', False)), _connector='OR'), name='package_item_free_has_quantity'),
        ),
        migrations.AddField(
            model_name='packageselectableitem',
            name='package',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='selectable_items', to='fare.package'),
        ),
        migrations.AddField(
            model_name='packageselectableitem',
            name='vehicle_type',
            field=models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='package_selectable_items', to='fleet.vehicletype'),
        ),
        migrations.AddField(
            model_name='packagetimeslab',
            name='package',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='time_slabs', to='fare.package'),
        ),
        migrations.DeleteModel(
            name='PackageFreeItem',
        ),
        migrations.DeleteModel(
            name='PackageFreeItemTimeSlab',
        ),
        migrations.AddConstraint(
            model_name='packageselectableitem',
            constraint=models.CheckConstraint(condition=models.Q(('package_minutes__gt', 0), ('package_minutes__lte', 1440)), name='package_selectable_package_range'),
        ),
        migrations.AddConstraint(
            model_name='packagetimeslab',
            constraint=models.CheckConstraint(condition=models.Q(('to_time__gt', models.F('from_time'))), name='package_time_slab_order'),
        ),
        migrations.AddConstraint(
            model_name='packagetimeslab',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('date_mode', 'all_dates'), ('specific_date__isnull', True)), models.Q(('date_mode', 'specific_date'), ('specific_date__isnull', False)), _connector='OR'), name='package_time_slab_date_matches_mode'),
        ),
    ]
