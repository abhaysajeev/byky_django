"""Send RMS -> ERPNext requests by hand and see what ERPNext answered (sample, 26 Nov 2026).

  manage.py erpnext_send transfer <transfer_no>                     an Inventory Transfer (e.g. RMS-VT-00001)
  manage.py erpnext_send service <request_no>                       a Service Request (e.g. SRV-ZP1-00001)
  manage.py erpnext_send retry <ref>                                 send a stored message again
  manage.py erpnext_send list                                        the last 20 messages

Sends at once (no worker needed) and prints ERPNext's reply.
"""

import json

from django.core.management.base import BaseCommand, CommandError

from apps.fleet.models import InventoryTransfer, ServiceRequest
from apps.integrations import outbound
from apps.integrations.models import ErpnextOutbound


class Command(BaseCommand):
    help = "Send a Service Request or Vehicle Transfer Request to ERPNext and print the reply."

    def add_arguments(self, parser):
        parser.add_argument("what", choices=["transfer", "service", "retry", "list"])
        parser.add_argument("args", nargs="*")

    def handle(self, *args, what=None, **options):
        args = options["args"]
        if what == "list":
            for row in ErpnextOutbound.objects.all()[:20]:
                self.stdout.write(f"{row.created_at:%d %b %H:%M} {row.kind:<16} {row.ref:<24} {row.status:<9} "
                                  f"http={row.http_status} erp={row.erp_name} {row.last_error[:120]}")
            return
        if not outbound.enabled():
            raise CommandError("Set ERPNEXT_BASE_URL, ERPNEXT_API_KEY and ERPNEXT_API_SECRET first.")

        if what == "transfer":
            if len(args) != 1:
                raise CommandError("transfer <transfer_no>  (raise it on the Inventory Transfer screen first)")
            transfer = InventoryTransfer.objects.select_related("from_branch", "to_branch", "company").filter(
                transfer_no__iexact=args[0]).first()
            if transfer is None:
                raise CommandError(f"No transfer {args[0]}.")
            row = ErpnextOutbound.objects.filter(ref=transfer.transfer_no).first() or \
                outbound.queue_transfer(transfer)
            row.status = "pending"
        elif what == "service":
            if len(args) != 1:
                raise CommandError("service <request_no>")
            req = ServiceRequest.objects.select_related("vehicle", "issue_type", "company").filter(
                request_no__iexact=args[0]).first()
            if req is None or req.vehicle_id is None:
                raise CommandError(f"No vehicle service request {args[0]}.")
            row = ErpnextOutbound.objects.filter(ref=f"RMS-{req.request_no}").first() or \
                outbound.queue_service_request(req)
        else:
            if len(args) != 1:
                raise CommandError("retry <ref>")
            row = ErpnextOutbound.objects.filter(ref=args[0]).first()
            if row is None:
                raise CommandError(f"No message {args[0]}.")
            row.status = "pending"

        self.stdout.write("Sending:\n" + json.dumps(row.payload["data"], indent=1))
        try:
            outbound.send(row)
        except outbound.Retry as error:
            self.stdout.write(self.style.WARNING(f"Not delivered, will retry: {error}"))
            return
        style = self.style.SUCCESS if row.status == "delivered" else self.style.ERROR
        self.stdout.write(style(f"{row.status.upper()} (HTTP {row.http_status}) {row.erp_name}"))
        self.stdout.write(json.dumps(row.response, indent=1, default=str))
