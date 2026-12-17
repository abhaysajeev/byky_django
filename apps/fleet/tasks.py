"""Inventory jobs for the Celery worker."""

from celery import shared_task


@shared_task(name="apps.fleet.tasks.transfer_sweep", ignore_result=True)
def transfer_sweep():
    """Vehicles a confirmed transfer holds that are no longer on rent move (apps/fleet/transfers.py)."""
    from apps.fleet import transfers

    return transfers.sweep()
