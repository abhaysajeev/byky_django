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


def _queue(kind, ref, data, company):
    """Store the message and send it after the caller's transaction commits."""
    event_id = uuid.uuid4()
    row = ErpnextOutbound.objects.create(
        event_id=event_id, kind=kind, ref=ref,
        payload={"event_id": str(event_id), "action": "create", "sent_at": "", "data": data},
    )
    if enabled():
        from apps.integrations import tasks

        transaction.on_commit(lambda: tasks.send_outbound.delay(str(row.pk)))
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


def next_transfer_id():
    last = (ErpnextOutbound.objects.filter(kind=OutboundKind.VEHICLE_TRANSFER)
            .order_by("-created_at").values_list("ref", flat=True).first())
    number = int(last.rsplit("-", 1)[1]) + 1 if last else 1
    return f"RMS-VT-{number:05d}"


def queue_vehicle_transfer(vehicle, source_branch, target_branch, requested_on=None):
    """A vehicle to move between branches. Branches go by name (ERPNext accepts
    name or code). Nothing moves in RMS here."""
    data = {
        "transfer_id": next_transfer_id(),
        "vehicle_number": vehicle.vehicle_code,
        "source_branch": source_branch.name,
        "target_branch": target_branch.name,
        "requested_on": _local(requested_on or timezone.now(), vehicle.company),
    }
    if vehicle.rfid_epc:
        data["rfid_epc"] = vehicle.rfid_epc
    return _queue(OutboundKind.VEHICLE_TRANSFER, data["transfer_id"], data, vehicle.company)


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
    return row
