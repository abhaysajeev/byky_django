"""RMS -> ERPNext: Service Requests and Vehicle Transfer Requests.

The contract is ERPNext's "RMS and ERPNext APIs" spec (26 Nov 2026):
POST <ERPNEXT_BASE_URL>/api/method/byky_app.rms_inbound.<service_request |
vehicle_transfer_request>, header `Authorization: token <key>:<secret>`, body
{event_id, action: "create", sent_at, data}. Replies:

  200 received / duplicate -> delivered        401 / 403 / 422 -> rejected, not retried
  500 / 502 / 503 / 504 / timeout -> retried later with the same event_id

First sample (owner, 26 Nov 2026): proves data reaches ERPNext. To be polished:
which service requests are eligible, the transfer screen, ERPNext's status pings.
"""

import datetime
import json
import logging
import urllib.error
import urllib.request
import uuid

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.integrations.models import ErpnextOutbound, OutboundKind, OutboundStatus
from core.timezones import zone_for

log = logging.getLogger(__name__)

METHODS = {
    OutboundKind.SERVICE_REQUEST: "byky_app.rms_inbound.service_request",
    OutboundKind.VEHICLE_TRANSFER: "byky_app.rms_inbound.vehicle_transfer_request",
}
TIMEOUT = 15                       # seconds
RETRYABLE = {500, 502, 503, 504}
TIME = "%Y-%m-%d %H:%M:%S"


def enabled():
    return bool(settings.ERPNEXT_BASE_URL and settings.ERPNEXT_API_KEY and settings.ERPNEXT_API_SECRET)


def _local(moment, company):
    return timezone.localtime(moment, zone_for(company)).strftime(TIME)


def _queue(kind, ref, data, company, action="create"):
    """Store the message and send it after the caller's transaction commits."""
    event_id = uuid.uuid4()
    row = ErpnextOutbound.objects.create(
        event_id=event_id, kind=kind, ref=ref,
        payload={"event_id": str(event_id), "action": action, "sent_at": "", "data": data},
    )
    transaction.on_commit(lambda: hand_to_worker(row.pk))
    return row


def hand_to_worker(event_id):
    """Send it from the worker -- when ERPNext is set up; else it waits queued
    (the screens say so) and is sent once the settings exist and it is retried."""
    if not enabled():
        return
    from apps.integrations import tasks

    try:
        tasks.send_outbound.apply_async(args=[str(event_id)])
    except Exception:  # noqa: BLE001 -- a broker outage must not fail the change that caused it
        log.warning("could not queue ERPNext message %s", event_id, exc_info=True)


def resend(row):
    """Try a failed or rejected message again (Retry send on the screens)."""
    ErpnextOutbound.objects.filter(pk=row.pk).update(status=OutboundStatus.PENDING, last_error="")
    row.refresh_from_db()
    reflect(row)
    hand_to_worker(row.pk)
    return row


# -- What RMS sends ------------------------------------------------------------------------


def queue_service_request(req):
    """A service request on a vehicle, at approval. service_id = RMS- + the
    request number (unique, never reused)."""
    vehicle = req.vehicle
    detail = " -- ".join(part for part in (req.issue_type.name if req.issue_type_id else "", req.issue) if part)
    data = {
        "service_id": f"RMS-{req.request_no}",
        "vehicle_number": vehicle.vehicle_code,
        "complaint_type": "Regular",
        "complaint_details": detail,
    }
    if vehicle.rfid_epc:
        data["rfid_epc"] = vehicle.rfid_epc
    return _queue(OutboundKind.SERVICE_REQUEST, data["service_id"], data, req.company)


def queue_transfer(transfer):
    """An Inventory Transfer (owner, 30 Nov 2026): one request, every vehicle.
    ERPNext names its document by `transfer_id`; branches go by their **code**,
    which is the ERPNext Branch name (§18). Nothing moves in RMS here."""
    data = {
        "transfer_id": transfer.transfer_no,
        "source_branch": transfer.from_branch.short_code,
        "target_branch": transfer.to_branch.short_code,
        "requested_on": _local(transfer.requested_at, transfer.company),
        "remarks": transfer.remarks,
        "vehicles": [
            {"vehicle_number": line.vehicle.vehicle_code, **({"rfid_epc": line.vehicle.rfid_epc}
                                                            if line.vehicle.rfid_epc else {})}
            for line in transfer.lines.select_related("vehicle").order_by("id")
        ],
    }
    return _queue(OutboundKind.VEHICLE_TRANSFER, transfer.transfer_no, data, transfer.company)


def queue_transfer_cancel(transfer):
    """RMS cancelled a transfer still pending in ERPNext: discard the draft."""
    data = {"transfer_id": transfer.transfer_no, "reason": transfer.cancel_reason}
    return _queue(OutboundKind.VEHICLE_TRANSFER, f"{transfer.transfer_no}/cancel", data, transfer.company,
                  action="cancel")


# -- Sending -------------------------------------------------------------------------------


class Retry(Exception):
    """ERPNext busy or down: try again later with the same event_id."""


def send(row):
    """POST one message. Returns the row; raises Retry when it should be tried again."""
    if row.status == OutboundStatus.DELIVERED:
        return row
    body = dict(row.payload)
    body["sent_at"] = datetime.datetime.now(zone_for(None)).strftime(TIME)
    url = f"{settings.ERPNEXT_BASE_URL}/api/method/{METHODS[row.kind]}"
    request = urllib.request.Request(
        url, data=json.dumps(body).encode(), method="POST",
        headers={"Authorization": f"token {settings.ERPNEXT_API_KEY}:{settings.ERPNEXT_API_SECRET}",
                 "Content-Type": "application/json", "Accept": "application/json"},
    )
    row.attempts += 1
    row.sent_at = timezone.now()
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            code, raw = response.status, response.read()
    except urllib.error.HTTPError as error:
        code, raw = error.code, error.read()
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        row.last_error = f"Network: {error}"
        row.save()
        raise Retry(row.last_error) from error

    try:
        reply = json.loads(raw or b"{}")
    except ValueError:
        reply = {"raw": raw[:2000].decode("utf-8", "replace")}
    reply = reply.get("message", reply) if isinstance(reply, dict) else {"raw": str(reply)}   # Frappe wraps in "message"
    row.http_status, row.response = code, reply

    status = reply.get("status") if isinstance(reply, dict) else None
    if code == 200 and status in ("received", "duplicate"):
        row.status, row.erp_name, row.last_error = OutboundStatus.DELIVERED, reply.get("name") or "", ""
    elif code in (401, 403, 422) or (code == 200 and status == "rejected"):
        row.status = OutboundStatus.REJECTED
        row.last_error = "; ".join(reply.get("errors") or []) if isinstance(reply, dict) else str(reply)
    else:
        row.last_error = f"HTTP {code}: {reply}"
        row.save()
        if code in RETRYABLE or code >= 500:
            raise Retry(row.last_error)
        row.status = OutboundStatus.REJECTED
    row.save()
    reflect(row)
    return row


def reflect(row):
    """Show the send's state on the RMS record it is for."""
    from apps.fleet.models import (
        InventoryTransfer,
        ServiceErpState,
        ServiceRequest,
        TransferSendState,
    )

    delivered = row.status == OutboundStatus.DELIVERED
    gave_up = row.status in (OutboundStatus.REJECTED, OutboundStatus.FAILED)
    if row.kind == OutboundKind.VEHICLE_TRANSFER and "/" not in row.ref:
        state = (TransferSendState.SENT if delivered else TransferSendState.FAILED if gave_up
                 else TransferSendState.QUEUED)
        values = {"send_state": state, "send_error": "" if delivered else (row.last_error or "")[:2000]}
        if delivered and row.erp_name:
            values["erp_name"] = row.erp_name
        InventoryTransfer.objects.filter(transfer_no=row.ref).update(**values)
    elif row.kind == OutboundKind.SERVICE_REQUEST:
        req_no = row.ref.removeprefix("RMS-")
        # Only while ERPNext has not answered yet (a callback outranks a send result).
        waiting = ServiceRequest.objects.filter(request_no=req_no,
                                                erp_state__in=(ServiceErpState.QUEUED, ServiceErpState.SENT,
                                                               ServiceErpState.FAILED))
        state = (ServiceErpState.SENT if delivered else ServiceErpState.FAILED if gave_up else ServiceErpState.QUEUED)
        values = {"erp_state": state}
        if delivered and row.erp_name:
            values["erp_name"] = row.erp_name
        if gave_up:
            values["erp_note"] = (row.last_error or "")[:500]
        waiting.update(**values)
