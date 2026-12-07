"""Package time slabs say *when* like a fare special price (owner, 7 Dec 2026):
every day, selected weekdays, or one date -- replacing the date mode
(All Dates / Specific Date) plus a single day (All Days / Monday ... Sunday).

Existing slabs map across:
  All Dates + All Days      -> every_day
  All Dates + one day       -> selected_days [that day]   (Monday=0 ... Sunday=6)
  Specific Date (any day)   -> single_date on that date   (a day that did not match
                                                           the date never applied)
Reversing maps back; a slab with several days keeps only its first.
"""

import django.contrib.postgres.fields
from django.db import migrations, models

DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def to_rules(apps, schema_editor):
    Slab = apps.get_model("fare", "PackageTimeSlab")
    for slab in Slab.objects.all():
        if slab.date_mode == "specific_date":
            slab.kind, slab.weekdays, slab.on_date = "single_date", [], slab.specific_date
        elif slab.day in DAYS:
            slab.kind, slab.weekdays, slab.on_date = "selected_days", [DAYS.index(slab.day)], None
        else:
            slab.kind, slab.weekdays, slab.on_date = "every_day", [], None
        slab.save(update_fields=["kind", "weekdays", "on_date"])


def to_modes(apps, schema_editor):
    Slab = apps.get_model("fare", "PackageTimeSlab")
    for slab in Slab.objects.all():
        if slab.kind == "single_date":
            slab.date_mode, slab.specific_date, slab.day = "specific_date", slab.on_date, "all_days"
        elif slab.kind == "selected_days" and slab.weekdays:
            slab.date_mode, slab.specific_date, slab.day = "all_dates", None, DAYS[sorted(slab.weekdays)[0]]
        else:
            slab.date_mode, slab.specific_date, slab.day = "all_dates", None, "all_days"
        slab.save(update_fields=["date_mode", "specific_date", "day"])


class Migration(migrations.Migration):

    dependencies = [
        ("fare", "0009_package_redesign"),
    ]

    operations = [
        migrations.AddField(
            model_name="packagetimeslab",
            name="kind",
            field=models.CharField(
                choices=[("every_day", "Every day"), ("selected_days", "Selected days"),
                         ("single_date", "Single date")],
                default="every_day", max_length=16),
        ),
        migrations.AddField(
            model_name="packagetimeslab",
            name="weekdays",
            field=django.contrib.postgres.fields.ArrayField(
                base_field=models.IntegerField(choices=[
                    (0, "Monday"), (1, "Tuesday"), (2, "Wednesday"), (3, "Thursday"),
                    (4, "Friday"), (5, "Saturday"), (6, "Sunday")]),
                blank=True, default=list, size=None),
        ),
        migrations.AddField(
            model_name="packagetimeslab",
            name="on_date",
            field=models.DateField(blank=True, null=True),
        ),
        migrations.RunPython(to_rules, to_modes),
        migrations.RemoveConstraint(
            model_name="packagetimeslab",
            name="package_time_slab_date_matches_mode",
        ),
        migrations.RemoveField(model_name="packagetimeslab", name="date_mode"),
        migrations.RemoveField(model_name="packagetimeslab", name="specific_date"),
        migrations.RemoveField(model_name="packagetimeslab", name="day"),
        migrations.AddConstraint(
            model_name="packagetimeslab",
            constraint=models.CheckConstraint(
                condition=models.Q(weekdays__contained_by=[0, 1, 2, 3, 4, 5, 6]),
                name="package_time_slab_weekday_values"),
        ),
        migrations.AddConstraint(
            model_name="packagetimeslab",
            constraint=models.CheckConstraint(
                condition=(
                    models.Q(kind="every_day", on_date__isnull=True, weekdays__len=0)
                    | models.Q(kind="selected_days", on_date__isnull=True, weekdays__len__gt=0)
                    | models.Q(kind="single_date", on_date__isnull=False, weekdays__len=0)
                ),
                name="package_time_slab_kind_fields"),
        ),
    ]
