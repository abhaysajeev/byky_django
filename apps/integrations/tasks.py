"""ERPNext jobs for the Celery worker (config/celery.py)."""

from celery import shared_task

from apps.integrations import outbound
from apps.integrations.models import ErpnextOutbound, OutboundStatus

MAX_ATTEMPTS = 8


@shared_task(name="apps.integrations.tasks.send_outbound", bind=True, ignore_result=True, max_retries=MAX_ATTEMPTS)
def send_outbound(self, event_id):
    """Send one RMS -> ERPNext message; retry with backoff while ERPNext is busy
    or down (same event_id every time, so ERPNext never makes two)."""
    row = ErpnextOutbound.objects.filter(pk=event_id).first()
    if row is None or row.status != OutboundStatus.PENDING:
        return
    try:
        outbound.send(row)
    except outbound.Retry as error:
        if self.request.retries >= MAX_ATTEMPTS:
            ErpnextOutbound.objects.filter(pk=event_id).update(status=OutboundStatus.FAILED)
            return
        raise self.retry(exc=error, countdown=min(60 * 2 ** self.request.retries, 3600)) from error
