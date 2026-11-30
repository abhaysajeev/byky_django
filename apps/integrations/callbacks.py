"""ERPNext's answers to what RMS sent it (owner, 30 Nov 2026).

They come in ERPNext's usual envelope, to the usual receiver, kept in the inbox
like any message -- but they answer RMS's own request, so they are applied at
once, with no approval:

  POST .../erpnext/vehicle-transfer-request   doctype "Vehicle Transfer Request"
      name   = our transfer_id (RMS-VT-00001)
      action = "approved" | "rejected"
      data   = {"vehicles": ["MO447", ...] or [{"vehicle_number": "MO447"}, ...],
                "remarks": "..."}         approved: the vehicles ERPNext approved

  POST .../erpnext/service-request            doctype "Service Request"
      name   = our service_id (RMS-SRV-ZP1-00001)
      action = "serviced" | "closed"
      data   = {"remarks": "..."}         closed: why (e.g. no fault found)

An answer that does not fit -- an unknown or cancelled transfer, one already
answered -- is kept with a problem; ERPNext is still answered 200.
"""

from django.utils import timezone

from apps.integrations.models import MessageStatus

TRANSFER, SERVICE = "Vehicle Transfer Request", "Service Request"
CALLBACK_ACTIONS = {TRANSFER: ("approved", "rejected"), SERVICE: ("serviced", "closed")}


def _data(message):
    data = (message.payload or {}).get("data")
    return data if isinstance(data, dict) else {}


def _vehicle_codes(data):
    codes = []
    for item in data.get("vehicles") or []:
        code = item.get("vehicle_number") if isinstance(item, dict) else item
        if code:
            codes.append(str(code))
    return codes


def apply(message):
    """File a callback message in place (the caller saves)."""
    data, at = _data(message), message.erp_modified_at or timezone.now()
    note = str(data.get("remarks") or data.get("reason") or "")
    if message.doctype == TRANSFER:
        from apps.fleet import transfers

        transfer, problem = transfers.erpnext_answered(message.erp_name, message.action, _vehicle_codes(data),
                                                       note, at)
        title = f"Transfer · {message.erp_name}"
        model, pk = ("fleet.InventoryTransfer", transfer.pk) if transfer else ("", "")
    else:
        transfer, problem, title, model, pk = None, "", f"Service request · {message.erp_name}", "", ""
        from apps.fleet import service_requests
        from apps.fleet.models import ServiceRequest, ServiceRequestStatus

        req_no = message.erp_name.removeprefix("RMS-")
        req = ServiceRequest.objects.filter(request_no=req_no).first()
        if req is None:
            problem = f"No service request {req_no} in RMS."
        elif not req.erp_state:
            problem = f"Service request {req_no} was never sent to ERPNext."
        elif req.status != ServiceRequestStatus.APPROVED:
            problem = (f"Service request {req_no} is already {req.get_status_display().lower()}; "
                       f"this answer changed nothing.")
        else:
            service_requests.erpnext_answered(req, message.action, note, at)
            model, pk = "fleet.ServiceRequest", str(req.pk)

    message.mapped = {"title": title, "callback": True}
    if problem:
        message.status = MessageStatus.PROBLEM
        message.problems = ["RMS: " + problem]
    else:
        message.status = MessageStatus.APPLIED
        message.problems = []
    message.applied_model, message.applied_pk = model, str(pk or "")
