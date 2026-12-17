"""ERPNext > ERPNext Inbox and Privileges (design/10-erpnext-integration.md §17, §20).

The inbox shows what ERPNext sent, organised per record and in RMS words
(owner, 30 Nov 2026): the list has one row per ERPNext record (its newest
message), the detail shows only the fields RMS uses, what approval would change
in RMS, the problems, and the record's history. Nothing reaches an RMS table
but by Approve (pipeline.py).
"""

import json

from django.db.models import Count, OuterRef, Q, Subquery
from django.http import Http404, JsonResponse
from django.urls import reverse

from apps.company.writes import WriteView, _payload
from apps.integrations import mapping, pipeline
from apps.integrations.erpnext import DOCTYPES
from apps.integrations.models import ErpnextMessage, MessageStatus
from apps.monitoring.views import _page
from apps.portal.permissions import PagePermissionMixin
from apps.portal.screens import PrivilegeScreenView
from apps.portal.services import has_permission
from theme.views import ThemedTemplateView

PAGE = "integrations.erpnext_inbox"
ACTION_BADGES = {"create": "approved", "update": "pending", "deactivate": "inactive", "link": "pending",
                 "skip": "rejected"}
STATUS_BADGES = {
    MessageStatus.RECEIVED: "pending", MessageStatus.PENDING: "pending", MessageStatus.WAITING: "inactive",
    MessageStatus.PROBLEM: "rejected", MessageStatus.FAILED: "rejected", MessageStatus.APPROVED: "approved",
    MessageStatus.REJECTED: "inactive", MessageStatus.STALE: "inactive", MessageStatus.SUPERSEDED: "inactive",
    MessageStatus.APPLIED: "approved",
}
# The list's tabs: what a person needs to act on first.
TABS = [
    ("pending", "To approve", (MessageStatus.PENDING, MessageStatus.RECEIVED)),
    ("waiting", "Waiting", (MessageStatus.WAITING,)),
    ("problem", "Problems", (MessageStatus.PROBLEM,)),
    ("failed", "Failed", (MessageStatus.FAILED,)),
    ("approved", "Approved", (MessageStatus.APPROVED, MessageStatus.APPLIED)),
    ("rejected", "Rejected", (MessageStatus.REJECTED,)),
    ("older", "Older / replaced", (MessageStatus.STALE, MessageStatus.SUPERSEDED)),
]
TAB_STATUSES = {value: statuses for value, _label, statuses in TABS}
NOUNS = {"Serial No": "Vehicle", "Item": "Vehicle Type", "Item Group": "Category"}


class _InboxView(PagePermissionMixin, ThemedTemplateView):
    page_code = PAGE
    required_action = "read"


def _action_label(message):
    mapped = message.mapped or {}
    action = mapped.get("action") or message.action or ""
    if action == "update":
        count = len([c for c in message.changes or [] if not c.get("kept")])
        return f"Update · {count} field{'s' if count != 1 else ''}" if count else "Update · no change"
    return {"create": "Create", "deactivate": "Deactivate", "link": "Link", "skip": "Nothing to apply"}.get(
        action, action.capitalize() or "—")


def _decorate(messages):
    for message in messages:
        mapped = message.mapped or {}
        message.title = mapped.get("title") or f"{NOUNS.get(message.doctype, message.doctype) or 'Unknown'} · {message.erp_name or '—'}"
        message.summary = mapped.get("summary") or []
        message.change = _action_label(message)
        message.badge = ACTION_BADGES.get(mapped.get("action") or message.action, "rejected")
        message.status_badge = STATUS_BADGES.get(message.status, "pending")
        message.needs_input = bool(mapped.get("needs_input"))
        message.problem_list = [p.removeprefix("RMS: ") for p in message.problems or []]
        message.noun = NOUNS.get(message.doctype, message.doctype)
    return messages


class InboxListView(_InboxView):
    template_name = "integrations/inbox_list.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        params = self.request.GET
        tab = params.get("tab") if params.get("tab") in TAB_STATUSES else "pending"
        statuses = TAB_STATUSES[tab]
        base = ErpnextMessage.objects.all()
        doctype = params.get("doctype") if params.get("doctype") in DOCTYPES else ""
        text = params.get("q", "").strip()

        scoped = base.filter(status__in=statuses)
        if doctype:
            scoped = scoped.filter(doctype=doctype)
        if text:
            match = Q(erp_name__icontains=text) | Q(mapped__title__icontains=text)
            if text.isdigit():
                match |= Q(pk=int(text))
            scoped = scoped.filter(match)
        # One row per ERPNext record: its newest message in this tab.
        newest = (scoped.order_by("doctype", "erp_name", "-received_at", "-id")
                  .distinct("doctype", "erp_name").values("pk"))
        earlier = (ErpnextMessage.objects.filter(doctype=OuterRef("doctype"), erp_name=OuterRef("erp_name"))
                   .exclude(pk=OuterRef("pk")).order_by().values("doctype")
                   .annotate(n=Count("pk")).values("n"))
        rows = (ErpnextMessage.objects.filter(pk__in=Subquery(newest))
                .annotate(earlier=Subquery(earlier)).defer("payload", "raw_body")
                .order_by("-received_at", "-id"))
        page, query = _page(self.request, rows)

        tab_counts = {}
        for value, _label, tab_statuses in TABS:
            qs = base.filter(status__in=tab_statuses)
            if doctype:
                qs = qs.filter(doctype=doctype)
            tab_counts[value] = qs.values("doctype", "erp_name").distinct().count()
        type_counts = dict(base.filter(status__in=statuses).values_list("doctype").annotate(n=Count("id")))
        user = self.request.user
        context.update({
            "page": page, "rows": _decorate(list(page.object_list)), "query": query, "params": params,
            "tab": tab, "tabs": [(value, label, tab_counts[value]) for value, label, _s in TABS],
            "types": [(d, NOUNS.get(d, d), type_counts.get(d, 0)) for d in DOCTYPES if type_counts.get(d)],
            "doctype": doctype, "filtered": bool(doctype or text),
            "filter_query": "&".join(f"{k}={v}" for k, v in (("doctype", doctype), ("q", text)) if v),
            "can_approve": has_permission(user, PAGE, "approve"),
            "bulk_url": reverse("integrations-erpnext-bulk"),
        })
        return context


class InboxDetailView(_InboxView):
    template_name = "integrations/inbox_detail.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        message = ErpnextMessage.objects.select_related("token", "decided_by", "waiting_message").filter(
            pk=kwargs["pk"]).first()
        if message is None:
            raise Http404("No such message.")
        _decorate([message])
        mapped = message.mapped or {}
        history = _decorate(list(
            ErpnextMessage.objects.filter(doctype=message.doctype, erp_name=message.erp_name)
            .select_related("decided_by").defer("payload", "raw_body").order_by("-received_at", "-id")))
        user = self.request.user
        decidable = message.status in (MessageStatus.PENDING, MessageStatus.FAILED, MessageStatus.WAITING,
                                       MessageStatus.PROBLEM, MessageStatus.RECEIVED)
        context.update({
            "message": message,
            "display": mapped.get("display") or [],
            "extras": mapped.get("extras") or [],
            "fills": mapped.get("fills") or [],
            "changes": [c for c in message.changes or [] if not c.get("kept")],
            "kept": [c for c in message.changes or [] if c.get("kept")],
            "history": history,
            "row_link": _row_link(message),
            "body": json.dumps(message.payload, indent=2, ensure_ascii=False, sort_keys=True)
            if message.payload is not None else message.raw_body,
            "can_approve": has_permission(user, PAGE, "approve") and decidable,
            "can_retry": has_permission(user, PAGE, "approve") and message.status == MessageStatus.FAILED,
            "approve_url": reverse("integrations-erpnext-approve", args=[message.pk]),
            "reject_url": reverse("integrations-erpnext-reject", args=[message.pk]),
            "retry_url": reverse("integrations-erpnext-retry", args=[message.pk]),
            "personal": message.doctype == "Employee",
        })
        return context


def _row_link(message):
    """Where the applied RMS row lives on the web, if it has a screen."""
    if message.status != MessageStatus.APPROVED or not message.applied_pk:
        return None
    names = {"fleet.Vehicle": "fleet-vehicle-list", "fleet.Brand": "fleet-brand-list",
             "fleet.Category": "fleet-category-list", "fleet.VehicleType": "fleet-vehicle-type-list",
             "company.Branch": "company-branch-list", "company.Department": "company-department-list",
             "crew.Employee": "crew-employee-list", "crew.Designation": "crew-designation-list"}
    name = names.get(message.applied_model)
    try:
        return reverse(name) if name else None
    except Exception:  # noqa: BLE001 -- a screen renamed must not break the inbox
        return None


# -- Writes --------------------------------------------------------------------------------


class _Decide(WriteView):
    page_code = PAGE
    model = ErpnextMessage

    def answer(self, ok, message, *, status=200, pk=None):
        body = {"ok": ok, "message": message} if ok else {
            "ok": False, "errors": [{"field": "", "message": message}]}
        if ok and pk:
            body["redirect"] = reverse("integrations-erpnext-message", args=[pk])
        return JsonResponse(body, status=status)


class ApproveMessage(_Decide):
    def post(self, request, pk):
        if not self.may("approve"):
            return self.refused()
        filled = _payload(request).get("filled") or {}
        try:
            done = pipeline.approve(pk, request.user, filled=filled if isinstance(filled, dict) else {})
        except pipeline.Refused as refusal:
            return self.answer(False, refusal.message, status=409)
        if done.status == MessageStatus.FAILED:
            return self.answer(False, f"Could not be written to RMS: {done.error}", status=409)
        return self.answer(True, "Approved — written to RMS.", pk=pk)


class RejectMessage(_Decide):
    def post(self, request, pk):
        if not self.may("approve"):
            return self.refused()
        try:
            pipeline.reject(pk, request.user, _payload(request).get("note"))
        except pipeline.Refused as refusal:
            return self.answer(False, refusal.message, status=409)
        return self.answer(True, "Rejected — nothing written to RMS.", pk=pk)


class RetryMessage(_Decide):
    def post(self, request, pk):
        if not self.may("approve"):
            return self.refused()
        try:
            done = pipeline.retry(pk)
        except pipeline.Refused as refusal:
            return self.answer(False, refusal.message, status=409)
        return self.answer(True, f"Looked at again: {done.get_status_display().lower()}.", pk=pk)


class BulkApprove(_Decide):
    def post(self, request):
        if not self.may("approve"):
            return self.refused()
        ids = [int(i) for i in (_payload(request).get("ids") or []) if str(i).isdigit()][:500]
        if not ids:
            return self.answer(False, "Select at least one message.", status=400)
        result = pipeline.bulk_approve(ids, request.user)
        approved, failed, skipped = len(result["approved"]), len(result["failed"]), len(result["skipped"])
        text = f"{approved} approved"
        if failed:
            text += f", {failed} failed (see Failed)"
        if skipped:
            text += f", {skipped} left (waiting, a problem or needing input)"
        return JsonResponse({"ok": True, "message": text + ".", "result": result})


class ErpnextPrivilegeView(PrivilegeScreenView):
    """ERPNext's copy of the shared privilege grid: who sees the inbox, and who
    may approve what ERPNext sends."""

    page_code = "integrations.privileges"
    module_code = "integrations"
    module_label = "ERPNext"


__all__ = ["mapping"]
