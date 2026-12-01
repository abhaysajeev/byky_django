"""Joins the customer counter (0032, which depends only on 0028 so it could ship
to live on its own, 1 Dec 2026) with 0029-0031. Changes nothing."""

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("rental", "0031_payment_status_balance_due"),
        ("rental", "0032_customer_counter"),
    ]

    operations = []
