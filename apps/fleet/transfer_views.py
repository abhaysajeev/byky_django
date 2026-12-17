"""Inventory -> Inventory Transfer, on the web (owner, 30 Nov 2026). Views only
read and translate; the rules are in apps/fleet/transfers.py.

List: every transfer by status tab, with the Raise drawer. A transfer's page:
its vehicles and what happened; Cancel (pending ERPNext), Confirm (approved by
ERPNext) and Retry send (ERPNext has not got it) -- all on the create right.
"""

from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.http import Http404, JsonResponse
from django.urls import reverse
from django.views import View

from apps.company.scoping import branches_for, companies_for
from apps.company.writes import WriteView, _payload
from apps.fleet import transfers
from apps.fleet.models import (
    OPEN_TRANSFER_LINE,
    InventoryTransfer,
    InventoryTransferLine,
    TransferLineStatus,
    TransferSendState,
    TransferStatus,
    Vehicle,
)
from apps.fleet.views import FleetScreenView
from apps.portal.permissions import PagePermissionMixin
from core.scoping import scoped_to
from core.timezones import zone_for

PAGE = "fleet.inventory_transfer"
PER_PAGE = 50

# (tab, label, statuses) -- what someone has to act on first.
TABS = [
    ("pending", "Pending ERPNext", (TransferStatus.PENDING_ERPNEXT,)),
    ("approved", "To confirm", (TransferStatus.ERPNEXT_APPROVED,)),
    ("confirmed", "Confirmed", (TransferStatus.CONFIRMED,)),
    ("closed", "Rejected / cancelled", (TransferStatus.REJECTED, TransferStatus.CANCELLED)),
]
STATUS_BADGES = {
    TransferStatus.PENDING_ERPNEXT: "pending", TransferStatus.ERPNEXT_APPROVED: "approved",
    TransferStatus.CONFIRMED: "active", TransferStatus.REJECTED: "rejected", TransferStatus.CANCELLED: "inactive",
}
LINE_BADGES = {
    TransferLineStatus.PENDING: "pending", TransferLineStatus.APPROVED: "approved",
    TransferLineStatus.WAITING_RETURN: "pending", TransferLineStatus.MOVED: "active",
    TransferLineStatus.REJECTED: "rejected", TransferLineStatus.CANCELLED: "inactive",
}


def _rows(user):
    return scoped_to(InventoryTransfer.objects.all(), user).select_related(
        "from_branch", "to_branch", "requested_by")


def _name(user):
    return (user.display_name or user.username) if user else ""


class TransferListView(FleetScreenView):
    template_name = "fleet/transfer_list.html"
    page_code = PAGE

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user, params = self.request.user, self.request.GET
        zone = zone_for(getattr(user, "company", None))
        tabs = {value: statuses for value, _, statuses in TABS}
        tab = params.get("tab") if params.get("tab") in tabs else "pending"
        rows = _rows(user)
        if params.get("branch", "").isdigit():
            branch = int(params["branch"])
            rows = rows.filter(Q(from_branch_id=branch) | Q(to_branch_id=branch))
        text = params.get("q", "").strip()
        if text:
            rows = rows.filter(Q(transfer_no__icontains=text) | Q(remarks__icontains=text)
                               | Q(lines__vehicle__vehicle_code__icontains=text)).distinct()
        counts = dict(rows.order_by().values_list("status").annotate(n=Count("pk", distinct=True)))
        listed = rows.filter(status__in=tabs[tab]).annotate(vehicle_count=Count("lines", distinct=True))
        page = Paginator(listed.order_by("-requested_at", "-pk"), PER_PAGE).get_page(params.get("page"))
        query = params.copy()
        query.pop("page", None)
        filter_query = query.copy()
        filter_query.pop("tab", None)
        branches = branches_for(user).filter(is_active=True).order_by("name")
        context.update({
            "tab": tab, "tab_label": dict((v, label) for v, label, _ in TABS)[tab],
            "tabs": [{"value": v, "label": label, "count": sum(counts.get(s, 0) for s in statuses)}
                     for v, label, statuses in TABS],
            "rows": [{
                "transfer_no": t.transfer_no, "from": t.from_branch.name, "to": t.to_branch.name,
                "vehicles": t.vehicle_count, "status": t.status, "status_label": t.get_status_display(),
                "badge": STATUS_BADGES.get(t.status, "inactive"),
                "send_failed": t.status == TransferStatus.PENDING_ERPNEXT and t.send_state == TransferSendState.FAILED,
                "requested_by": _name(t.requested_by), "requested_at": t.requested_at.astimezone(zone),
                "detail_url": reverse("fleet-transfer-detail", args=[t.pk]),
            } for t in page.object_list],
            "branches": list(branches.values("id", "name")),
            "page": page, "query": query.urlencode(), "filter_query": filter_query.urlencode(), "params": params,
            "filtered": any(params.get(k) for k in ("q", "branch")),
            "transfer_branches_list": list(branches.values("id", "name")),
            "transfer_no_vehicles": [],
            "save_url_transfer": reverse("fleet-transfer-raise"),
            "vehicles_url": reverse("fleet-transfer-vehicles"),
        })
        return context


class TransferDetailView(FleetScreenView):
    template_name = "fleet/transfer_detail.html"
    page_code = PAGE

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        transfer = _rows(self.request.user).select_related("confirmed_by", "cancelled_by").filter(
            pk=self.kwargs["pk"]).first()
        if transfer is None:
            raise Http404("No such transfer.")
        zone = zone_for(transfer.company)

        def local(moment):
            return moment.astimezone(zone) if moment else None

        lines = list(transfer.lines.select_related("vehicle", "vehicle__vehicle_type", "vehicle__current_branch"))
        pending = transfer.status == TransferStatus.PENDING_ERPNEXT
        context.update({
            "t": transfer, "badge": STATUS_BADGES.get(transfer.status, "inactive"),
            "lines": [{
                "code": line.vehicle.vehicle_code, "name": line.vehicle.vehicle_name,
                "model": line.vehicle.vehicle_type.vehicle_type_name,
                "now_at": line.vehicle.current_branch.name if line.vehicle.current_branch_id else "",
                "status": line.status, "status_label": line.get_status_display(),
                "badge": LINE_BADGES.get(line.status, "inactive"), "moved_at": local(line.moved_at),
                "url": f"{reverse('fleet-vehicle-list')}?q={line.vehicle.vehicle_code}",
            } for line in lines],
            "counts": {s: sum(1 for line in lines if line.status == s) for s in TransferLineStatus.values},
            "requested_at": local(transfer.requested_at), "erpnext_at": local(transfer.erpnext_at),
            "confirmed_at": local(transfer.confirmed_at), "cancelled_at": local(transfer.cancelled_at),
            "can_cancel": pending, "can_confirm": transfer.status == TransferStatus.ERPNEXT_APPROVED,
            "can_retry": pending and transfer.send_state != TransferSendState.SENT,
            "list_url": reverse("fleet-transfer-list"),
            "cancel_url": reverse("fleet-transfer-cancel", args=[transfer.pk]),
            "confirm_url": reverse("fleet-transfer-confirm", args=[transfer.pk]),
            "retry_url": reverse("fleet-transfer-retry", args=[transfer.pk]),
        })
        return context


class TransferVehicles(PagePermissionMixin, View):
    """GET ?branch= -> the branch's active vehicles not on an open transfer,
    for the Raise drawer's picker."""

    page_code = PAGE

    def get(self, request, *args, **kwargs):
        branch_id = request.GET.get("branch", "")
        branch = branches_for(request.user).filter(pk=int(branch_id)).first() if branch_id.isdigit() else None
        if branch is None:
            return JsonResponse({"ok": True, "vehicles": []})
        busy = InventoryTransferLine.objects.filter(status__in=OPEN_TRANSFER_LINE).values("vehicle_id")
        vehicles = (Vehicle.objects.filter(current_branch=branch, is_active=True).exclude(pk__in=busy)
                    .select_related("vehicle_type").order_by("vehicle_code"))
        return JsonResponse({"ok": True, "vehicles": [
            {"id": v.pk, "name": f"{v.vehicle_code} — {v.vehicle_name} ({v.vehicle_type.vehicle_type_name})"}
            for v in vehicles]})


class _TransferWrite(WriteView):
    model = InventoryTransfer
    page_code = PAGE

    def company_ids(self):
        return list(companies_for(self.request.user).values_list("id", flat=True))

    def refusal(self, refused):
        return JsonResponse({"ok": False, "code": "invalid",
                             "errors": [{"field": refused.field.replace("_", " ").capitalize(),
                                         "message": refused.message}]}, status=400)

    def answer(self, act, message):
        if not self.may("create"):
            return self.refused()
        try:
            transfer = act(_payload(self.request))
        except transfers.TransferRefused as refused:
            return self.refusal(refused)
        return JsonResponse({"ok": True, "message": message,
                             "redirect": reverse("fleet-transfer-detail", args=[transfer.pk])})


def _branch(user, value):
    value = str(value or "")
    return branches_for(user).filter(pk=int(value)).first() if value.isdigit() else None


class TransferRaise(_TransferWrite):
    def post(self, request, *args, **kwargs):
        def act(data):
            vehicles = data.get("vehicles") or []
            if isinstance(vehicles, str):
                vehicles = [v for v in vehicles.split(",") if v]
            try:
                ids = [int(v) for v in vehicles]
            except (TypeError, ValueError):
                raise transfers.TransferRefused("Pick the vehicles from the list.", "vehicles") from None
            return transfers.raise_transfer(request.user, _branch(request.user, data.get("from_branch")),
                                            _branch(request.user, data.get("to_branch")), ids,
                                            str(data.get("remarks") or ""))
        return self.answer(act, "Transfer raised and sent to ERPNext.")


class TransferCancel(_TransferWrite):
    def post(self, request, pk, *args, **kwargs):
        return self.answer(lambda data: transfers.cancel(request.user, pk, self.company_ids(),
                                                         str(data.get("reason") or "")),
                           "Transfer cancelled. ERPNext is told.")


class TransferConfirm(_TransferWrite):
    def post(self, request, pk, *args, **kwargs):
        if not self.may("create"):
            return self.refused()
        try:
            transfer = transfers.confirm(request.user, pk, self.company_ids())
        except transfers.TransferRefused as refused:
            return self.refusal(refused)
        waiting = transfer.lines.filter(status=TransferLineStatus.WAITING_RETURN).count()
        message = (f"Confirmed. {waiting} out on rent move{'s' if waiting == 1 else ''} when returned."
                   if waiting else "Confirmed: the vehicles moved.")
        return JsonResponse({"ok": True, "message": message,
                             "redirect": reverse("fleet-transfer-detail", args=[transfer.pk])})


class TransferRetry(_TransferWrite):
    def post(self, request, pk, *args, **kwargs):
        return self.answer(lambda data: transfers.retry_send(request.user, pk, self.company_ids()),
                           "Sent to ERPNext again.")
