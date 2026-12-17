"""Inventory -> Service & Maintenance and Image Sharing, on the web. Views only
read and translate; the rules are in apps/fleet/service_requests.py and
apps/fleet/image_shares.py (design/inventory/service-and-image-sharing.md).

Service & Maintenance: every report, by status tab; a report's page shows the
photo and what happened; Approve / Reject (approve right) a pending one, Back
in service (update right) an approved one -- the web is the only place for
that. Image Sharing: the shared photos, view and delete (delete right).
"""

import datetime

from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.http import Http404, JsonResponse
from django.urls import reverse
from django.utils import timezone
from django.views import View

from apps.company.models import State
from apps.company.scoping import branches_for, companies_for
from apps.company.writes import WriteView, _payload
from apps.fleet import asset_checks, drawers, image_shares, service_requests
from apps.fleet.models import (
    SERVICE_OPEN,
    SERVICE_WAITING_ON_ERPNEXT,
    AssetCheck,
    AssetCheckStatus,
    ImageShare,
    IssueTarget,
    IssueType,
    ServiceErpState,
    ServiceRequest,
    ServiceRequestStatus,
    Vehicle,
)
from apps.portal.permissions import PagePermissionMixin
from apps.portal.services import has_permission
from apps.rental.models import DecisionChannel
from core.scoping import scoped_to
from core.timezones import business_date_for, zone_for
from theme import drawers as theme_drawers
from theme.views import ThemedTemplateView

SERVICE_PAGE, SHARE_PAGE, CHECK_PAGE = "fleet.service_request", "fleet.image_share", "fleet.asset_check"
PER_PAGE = 50

# (tab, label, statuses) -- Pending first: what someone has to act on.
SERVICE_TABS = [
    ("pending", "Pending", (ServiceRequestStatus.PENDING,)),
    ("approved", "Under maintenance", (ServiceRequestStatus.APPROVED,)),
    ("completed", "Completed", (ServiceRequestStatus.COMPLETED,)),
    ("rejected", "Rejected", (ServiceRequestStatus.REJECTED,)),
]


def _date(value):
    try:
        return datetime.date.fromisoformat(value) if value else None
    except ValueError:
        return None


def _day_start(day, zone):
    return datetime.datetime.combine(day, datetime.time.min, tzinfo=zone)


def _length(delta):
    """'2 d 4 h', '3 h 10 m', '25 m' -- how long something has been out."""
    minutes = max(int(delta.total_seconds() // 60), 0)
    days, rest = divmod(minutes, 1440)
    hours, mins = divmod(rest, 60)
    if days:
        return f"{days} d {hours} h"
    return f"{hours} h {mins} m" if hours else f"{mins} m"


class _InventoryScreen(PagePermissionMixin, ThemedTemplateView):
    actions = ("read",)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        branches = branches_for(user).filter(is_active=True)
        context.update({
            "perm": {a: has_permission(user, self.page_code, a) for a in self.actions},
            "branches": list(branches.order_by("name").values("id", "name", "location__state_id")),
            "states": list(State.objects.filter(locations__branches__in=branches).distinct()
                           .order_by("name").values("id", "name")),
        })
        return context


def _where(rows, params):
    """The shared filters: emirate, station, date range (company time)."""
    if params.get("state", "").isdigit():
        rows = rows.filter(branch__location__state_id=int(params["state"]))
    if params.get("branch", "").isdigit():
        rows = rows.filter(branch_id=int(params["branch"]))
    return rows


# -- Service & Maintenance ---------------------------------------------------------------


def _service_rows(request, zone):
    params = request.GET
    rows = _where(scoped_to(ServiceRequest.objects.all(), request.user), params)
    if params.get("target") == "vehicle":
        rows = rows.filter(vehicle__isnull=False)
    elif params.get("target") == "asset":
        rows = rows.filter(asset__isnull=False)
    if params.get("warehouse") == "1":
        rows = rows.filter(needs_warehouse_service=True)
    text = params.get("q", "").strip()
    if text:
        rows = rows.filter(Q(request_no__icontains=text) | Q(issue_type__name__icontains=text)
                           | Q(vehicle__vehicle_name__icontains=text)
                           | Q(vehicle__vehicle_code__icontains=text) | Q(asset__asset_code__icontains=text)
                           | Q(issue__icontains=text) | Q(requested_by__display_name__icontains=text))
    start, end = _date(params.get("from")), _date(params.get("to"))
    if start:
        rows = rows.filter(requested_at__gte=_day_start(start, zone))
    if end:
        rows = rows.filter(requested_at__lt=_day_start(end + datetime.timedelta(days=1), zone))
    return rows


def _target(req):
    if req.vehicle_id:
        return {"kind": "Vehicle", "name": req.vehicle.vehicle_name, "code": req.vehicle.identifier}
    return {"kind": "Asset", "name": req.asset.asset_code, "code": req.asset.asset_type.asset_type_name}


# ERPNext column (owner, 10 Dec 2026): where a warehouse request sent there stands.
ERP_BADGES = {
    ServiceErpState.QUEUED: "pending", ServiceErpState.SENT: "pending", ServiceErpState.FAILED: "rejected",
    ServiceErpState.SERVICED: "active", ServiceErpState.CLOSED: "active",
}


def _erp(req):
    if not req.needs_warehouse_service:
        return None
    if not req.erp_state:
        return {"label": "Not sent", "badge": "inactive"}
    return {"label": req.get_erp_state_display(), "badge": ERP_BADGES.get(req.erp_state, "inactive")}


def _out_for(req, now):
    """How long the vehicle or asset has been out of service (to now while
    open, to back in service once completed); nothing once rejected."""
    if req.status == ServiceRequestStatus.REJECTED:
        return None
    return _length((req.completed_at or now) - req.requested_at)


class ServiceRequestListView(_InventoryScreen):
    template_name = "fleet/service_request_list.html"
    page_code = SERVICE_PAGE
    actions = ("read", "approve")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user, params = self.request.user, self.request.GET
        company = getattr(user, "company", None)
        zone = zone_for(company)
        tabs = {value: statuses for value, _, statuses in SERVICE_TABS}
        tab = params.get("tab") if params.get("tab") in tabs else "pending"
        rows = _service_rows(self.request, zone)
        counts = dict(rows.order_by().values_list("status").annotate(n=Count("pk")))
        listed = service_requests.with_rows(rows.filter(status__in=tabs[tab])).order_by(
            "requested_at" if tab == "pending" else "-requested_at", "pk")   # the oldest waiting first
        page = Paginator(listed, PER_PAGE).get_page(params.get("page"))
        now = timezone.now()
        query = params.copy()
        query.pop("page", None)
        filter_query = query.copy()
        filter_query.pop("tab", None)
        scope = scoped_to(ServiceRequest.objects.all(), user)
        month_start = _day_start(business_date_for(company).replace(day=1), zone)
        context.update({
            "tab": tab, "tab_label": dict((v, label) for v, label, _ in SERVICE_TABS)[tab],
            "tabs": [{"value": v, "label": label, "count": sum(counts.get(s, 0) for s in statuses)}
                     for v, label, statuses in SERVICE_TABS],
            "kpis": [
                {"label": "Pending", "value": scope.filter(status=ServiceRequestStatus.PENDING).count()},
                {"label": "Under maintenance", "value": scope.filter(status=ServiceRequestStatus.APPROVED).count()},
                {"label": "Back in service this month", "value": scope.filter(
                    status=ServiceRequestStatus.COMPLETED, completed_at__gte=month_start).count()},
            ],
            "rows": [{
                "request_no": r.request_no, "station": r.branch.name, "target": _target(r), "issue": service_requests.summary(r),
                "requested_by": r.requested_by.display_name if r.requested_by_id else "",
                "requested_at": r.requested_at.astimezone(zone), "status": r.status,
                "warehouse": r.needs_warehouse_service, "erp": _erp(r), "web": not r.device_id,
                "out_for": _out_for(r, now), "detail_url": reverse("fleet-service-request-detail", args=[r.pk]),
            } for r in page.object_list],
            "page": page, "query": query.urlencode(), "filter_query": filter_query.urlencode(), "params": params,
            "filtered": any(params.get(k) for k in ("q", "state", "branch", "target", "warehouse", "from", "to")),
            # Raise warehouse service drawer (approve right): station -> its vehicles (JS) -> issue type.
            "service_branches_list": context["branches"],
            "service_no_vehicles": [],
            "warehouse_issue_types": list(IssueType.objects.filter(
                company__in=companies_for(user), is_active=True, applies_to=IssueTarget.VEHICLE,
                needs_warehouse_service=True).order_by("name").values("id", "name")),
            "save_url_service_request": reverse("fleet-service-request-raise"),
            "vehicles_url": reverse("fleet-service-request-vehicles"),
        })
        return context

    def render_to_response(self, context, **response_kwargs):
        specs = theme_drawers.all_for_user({"drawer_service_request": drawers.SERVICE_REQUEST},
                                           self.request.user.sees_every_company)
        context.update(theme_drawers.resolve_all(specs, context))
        return super().render_to_response(context, **response_kwargs)


class ServiceRequestDetailView(_InventoryScreen):
    template_name = "fleet/service_request_detail.html"
    page_code = SERVICE_PAGE
    actions = ("read", "approve", "update")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        req = service_requests.with_rows(scoped_to(ServiceRequest.objects.all(), self.request.user)
                                         .filter(pk=self.kwargs["pk"])).select_related("device").first()
        if req is None:
            raise Http404("No such service request.")
        zone = zone_for(req.company)

        def local(moment):
            return moment.astimezone(zone) if moment else None

        target = _target(req)
        if req.vehicle_id:
            target["url"] = f"{reverse('fleet-vehicle-list')}?q={req.vehicle.vehicle_code}"
        context.update({
            "req": req, "target": target,
            "requested_at": local(req.requested_at), "decided_at": local(req.decided_at),
            "completed_at": local(req.completed_at), "out_for": _out_for(req, timezone.now()),
            "tablet": req.device.device_registration_id if req.device_id else "",
            "photo": reverse("photo", args=[req.photo_id, "display"]) if req.photo_id else None,
            "photo_full": reverse("photo", args=[req.photo_id, "original"]) if req.photo_id else None,
            "list_url": reverse("fleet-service-request-list"),
            "approve_url": reverse("fleet-service-request-approve", args=[req.pk]),
            "reject_url": reverse("fleet-service-request-reject", args=[req.pk]),
            "complete_url": reverse("fleet-service-request-complete", args=[req.pk]),
            "retry_url": reverse("fleet-service-request-erp-retry", args=[req.pk]),
            "erp_waiting": req.erp_state in SERVICE_WAITING_ON_ERPNEXT,
            "erp_retry": req.erp_state in (ServiceErpState.FAILED, ServiceErpState.QUEUED),
            "erp_at": local(req.erp_at),
        })
        return context


class _ServiceWrite(WriteView):
    model = ServiceRequest
    page_code = SERVICE_PAGE
    action = "approve"

    def company_ids(self):
        return list(companies_for(self.request.user).values_list("id", flat=True))

    def answer(self, act, message):
        if not self.may(self.action):
            return self.refused()
        try:
            req = act(_payload(self.request))
        except service_requests.ServiceRefused as refused:
            return JsonResponse({"ok": False, "code": "invalid", "errors": [{"field": "", "message": refused.message}]},
                                status=400)
        return JsonResponse({"ok": True, "message": message,
                             "redirect": reverse("fleet-service-request-detail", args=[req.pk])})


class ServiceRequestApprove(_ServiceWrite):
    def post(self, request, pk):
        return self.answer(lambda data: service_requests.approve(
            request.user, pk, self.company_ids(), DecisionChannel.WEB, str(data.get("note") or "")),
            "Approved: under maintenance.")


class ServiceRequestReject(_ServiceWrite):
    def post(self, request, pk):
        return self.answer(lambda data: service_requests.reject(
            request.user, pk, self.company_ids(), DecisionChannel.WEB, str(data.get("note") or "")),
            "Rejected.")


class ServiceRequestErpRetry(_ServiceWrite):
    action = "update"

    def post(self, request, pk):
        return self.answer(lambda data: service_requests.retry_erpnext(request.user, pk, self.company_ids()),
                           "Sent to ERPNext again.")


class ServiceRequestRaise(_ServiceWrite):
    """Raise warehouse service (web): approved at once and sent to ERPNext."""

    def post(self, request, *args, **kwargs):
        def act(data):
            branch_id = str(data.get("branch") or "")
            branch = branches_for(request.user).filter(pk=int(branch_id)).first() if branch_id.isdigit() else None
            return service_requests.raise_on_web(request.user, self.company_ids(), branch, data.get("vehicle"),
                                                 data.get("issue_type"), str(data.get("issue") or ""))
        return self.answer(act, "Raised: under maintenance and sent to ERPNext.")


class ServiceRequestVehicles(PagePermissionMixin, View):
    """GET ?branch= -> that station's active vehicles with no open service
    request, for the Raise warehouse service drawer."""

    page_code = SERVICE_PAGE

    def get(self, request, *args, **kwargs):
        branch_id = request.GET.get("branch", "")
        branch = branches_for(request.user).filter(pk=int(branch_id)).first() if branch_id.isdigit() else None
        if branch is None:
            return JsonResponse({"ok": True, "vehicles": []})
        busy = ServiceRequest.objects.filter(status__in=SERVICE_OPEN, vehicle__isnull=False).values("vehicle_id")
        vehicles = (Vehicle.objects.filter(current_branch=branch, is_active=True).exclude(pk__in=busy)
                    .select_related("vehicle_type").order_by("vehicle_code"))
        return JsonResponse({"ok": True, "vehicles": [
            {"id": v.pk, "name": f"{v.vehicle_code} — {v.vehicle_name} ({v.vehicle_type.vehicle_type_name})"}
            for v in vehicles]})


class ServiceRequestComplete(_ServiceWrite):
    action = "update"

    def post(self, request, pk):
        return self.answer(lambda data: service_requests.complete(
            request.user, pk, self.company_ids(), str(data.get("note") or "")), "Back in service.")


# -- Image Sharing -----------------------------------------------------------------------


class AssetCheckListView(_InventoryScreen):
    """Every asset check, newest first -- read only (owner, 27 Oct 2026: just
    recorded, nothing to approve). A photo opens full size with its details."""

    template_name = "fleet/asset_check_list.html"
    page_code = CHECK_PAGE

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user, params = self.request.user, self.request.GET
        zone = zone_for(getattr(user, "company", None))
        rows = _where(scoped_to(AssetCheck.objects.all(), user), params)
        if params.get("status") in AssetCheckStatus.values:
            rows = rows.filter(status=params["status"])
        text = params.get("q", "").strip()
        if text:
            rows = rows.filter(Q(asset__asset_code__icontains=text) | Q(remarks__icontains=text)
                               | Q(checked_by__display_name__icontains=text))
        rows = asset_checks.between(rows, zone, _date(params.get("from")), _date(params.get("to")))
        page = Paginator(asset_checks.with_rows(rows).order_by("-checked_at", "-pk"), PER_PAGE).get_page(
            params.get("page"))
        query = params.copy()
        query.pop("page", None)
        context.update({
            "rows": [{
                "asset": c.asset.asset_code, "asset_type": c.asset.asset_type.asset_type_name,
                "status": c.status, "status_label": c.get_status_display(), "remarks": c.remarks,
                "station": c.branch.name, "emirate": c.branch.location.state.name,
                "checked_by": (c.checked_by.display_name or c.checked_by.username) if c.checked_by_id else "",
                "tablet": c.device.device_registration_id if c.device_id else "",
                "checked_at": c.checked_at.astimezone(zone), "received_at": c.created_on.astimezone(zone),
                # A check may have no photo (owner, 4 Nov 2026).
                "thumb": reverse("photo", args=[c.photo_id, "thumb"]) if c.photo_id else "",
                "full": reverse("photo", args=[c.photo_id, "original"]) if c.photo_id else "",
            } for c in page.object_list],
            "statuses": AssetCheckStatus.choices,
            "page": page, "query": query.urlencode(), "params": params,
            "filtered": any(params.get(k) for k in ("q", "state", "branch", "status", "from", "to")),
        })
        return context


class ImageShareListView(_InventoryScreen):
    template_name = "fleet/image_share_list.html"
    page_code = SHARE_PAGE
    actions = ("read", "delete")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user, params = self.request.user, self.request.GET
        zone = zone_for(getattr(user, "company", None))
        rows = _where(image_shares.visible(scoped_to(ImageShare.objects.all(), user)), params)
        text = params.get("q", "").strip()
        if text:
            rows = rows.filter(Q(remarks__icontains=text) | Q(shared_by__display_name__icontains=text)
                               | Q(shared_by__username__icontains=text))
        rows = image_shares.between(rows, zone, _date(params.get("from")), _date(params.get("to")))
        page = Paginator(rows.order_by("-shared_at", "-pk"), PER_PAGE).get_page(params.get("page"))
        query = params.copy()
        query.pop("page", None)
        context.update({
            "rows": [{
                "pk": s.pk, "remarks": s.remarks, "station": s.branch.name,
                "emirate": s.branch.location.state.name,
                "shared_by": (s.shared_by.display_name or s.shared_by.username) if s.shared_by_id else "",
                "tablet": s.device.device_registration_id if s.device_id else "",
                "shared_at": s.shared_at.astimezone(zone), "received_at": s.created_on.astimezone(zone),
                "thumb": reverse("photo", args=[s.photo_id, "thumb"]),
                "full": reverse("photo", args=[s.photo_id, "original"]),
                "delete_url": reverse("fleet-image-share-delete", args=[s.pk]),
            } for s in page.object_list],
            "page": page, "query": query.urlencode(), "params": params,
            "filtered": any(params.get(k) for k in ("q", "state", "branch", "from", "to")),
        })
        return context


class ImageShareDelete(WriteView):
    model = ImageShare
    page_code = SHARE_PAGE

    def post(self, request, pk):
        if not self.may("delete"):
            return self.refused()
        company_ids = list(companies_for(request.user).values_list("id", flat=True))
        try:
            image_shares.delete(request.user, pk, company_ids)
        except image_shares.ShareRefused as refused:
            return JsonResponse({"ok": False, "code": "invalid", "errors": [{"field": "", "message": refused.message}]},
                                status=400)
        return JsonResponse({"ok": True, "message": "Image deleted.", "redirect": reverse("fleet-image-share-list")})
