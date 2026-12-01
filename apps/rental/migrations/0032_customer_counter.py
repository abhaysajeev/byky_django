"""Customer codes from a counter (owner, 30 Nov 2026).

The next code used to come from the text-sorted highest code: CU999 sorted above
CU1000, so every create past 999 stepped through every later code -- 2,281
queries, 1.3 s per create on live at 3,278 customers. Each company now gets one
counter row, seeded here from its highest code **by number**, so the next code
continues where it is today (live: CU3279). No customer code changes.
"""

import django.db.models.deletion
from django.db import migrations, models

from apps.rental.models import highest_code_number


def seed(apps, schema_editor):
    Customer = apps.get_model("rental", "Customer")
    CustomerCounter = apps.get_model("rental", "CustomerCounter")
    for company_id in Customer.objects.values_list("company_id", flat=True).distinct():
        CustomerCounter.objects.update_or_create(
            company_id=company_id,
            defaults={"last_number": highest_code_number(Customer.objects.filter(company_id=company_id))},
        )


class Migration(migrations.Migration):

    dependencies = [
        ('company', '0018_financial_year_start'),
        ('rental', '0028_two_discounts'),
    ]

    operations = [
        migrations.CreateModel(
            name='CustomerCounter',
            fields=[
                ('company', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, primary_key=True, related_name='+', serialize=False, to='company.company')),
                ('last_number', models.PositiveIntegerField(default=0)),
            ],
            options={
                'db_table': 'customer_counter',
            },
        ),
        migrations.RunPython(seed, migrations.RunPython.noop),
    ]
