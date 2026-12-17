"""Step 2: prepare, approve, reject (design/10-erpnext-integration.md §20).

  receive (services.py) -> prepare: what approval would do, shown to a person
                        -> approve: written to RMS exactly as shown, or nothing
                        -> reject:  nothing written, with the reason

Nothing reaches an RMS table but by a person's Approve (owner, 30 Nov 2026).

Order and safety:
- One record at a time: an advisory lock on (doctype, ERPNext name) around
  prepare and approve, so two messages for one record never interleave.
- ERPNext's `modified` (its server's local time, ERPNEXT_TIMEZONE) orders
  messages: one older than what is applied is stale; a newer undecided one
  supersedes the older.
- Approval works the plan out again inside its transaction; if what RMS holds
  changed since the approver looked, it refuses and shows the new difference.
- A write that fails rolls back whole and leaves the message `failed` with the
  error, for Retry.
"""

import datetime
import logging
import zoneinfo

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.utils import timezone

from apps.integrations import callbacks, mapping
from apps.integrations.callbacks import CALLBACK_ACTIONS
from apps.integrations.models import OPEN_STATUSES, ErpnextLink, ErpnextMessage, MessageStatus
from core.enums import ApprovalStatus

log = logging.getLogger(__name__)

FINAL = (MessageStatus.APPROVED, MessageStatus.REJECTED, MessageStatus.STALE, MessageStatus.SUPERSEDED,
         MessageStatus.APPLIED)


class Refused(Exception):
    """An approve / reject / retry that cannot be done; `message` is shown as it is."""

    def __init__(self, message):
        super().__init__(message)
        self.message = message


# -- Helpers --------------------------------------------------------------------------------


def parse_modified(text):
    """ERPNext's `modified` ("2026-11-19 10:42:07.123456", server-local) as an
    aware datetime, or None."""
    if not text:
        return None
    try:
        moment = datetime.datetime.fromisoformat(str(text).strip())
    except ValueError:
        return None
    if timezone.is_naive(moment):
        moment = moment.replace(tzinfo=zoneinfo.ZoneInfo(settings.ERPNEXT_TIMEZONE))
    return moment


def _lock_record(doctype, erp_name):
    """Serialise all work on one ERPNext record (released at transaction end)."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", [f"erpnext:{doctype}:{erp_name}"])


def _when(message):
    """How a message sorts against others for the same record."""
    return (message.erp_modified_at or message.received_at, message.received_at, message.pk)


def _record_key(message):
    return f"{message.doctype}: {message.erp_name}"


def _serialise_plan(p):
    return {
        "action": p.action,
        "title": p.title,
        "summary": p.summary,
        "display": p.display,
        "extras": p.extras,
        "fills": [{"name": f.name, "label": f.label, "kind": f.kind, "options": f.options, "value": f.value,
                   "note": f.note} for f in p.fills],
        "needs_input": p.needs_input,
        "warehouse": p.warehouse,
        "link_to": getattr(p.link_to, "pk", None),
        "row": getattr(p.obj, "pk", None),
    }


def _now_side(changes):
    """What RMS held when the preview was made: the part that must not have changed."""
    return {c["field"]: c["now"] for c in changes or [] if c.get("field")}


def _rms_changed(before, after):
    """Did a value RMS holds change between the preview and now? Only fields in
    both count: a fill-in or a released parent adds rows, it changes nothing."""
    return any(before[field] != after[field] for field in before.keys() & after.keys())


# -- Prepare --------------------------------------------------------------------------------


def queue_prepare(message_id):
    """Hand one message to the worker; the sweep catches it if the broker is down."""
    from apps.integrations import tasks

    try:
        tasks.prepare_message.apply_async(args=[message_id])
    except Exception:  # noqa: BLE001 -- receiving must never fail because Redis is down
        log.warning("could not queue prepare for ERPNext message %s", message_id, exc_info=True)


def prepare(message_id):
    """Work out what approving one message would do and file it under its
    status. Safe to run any number of times. Returns the message."""
    with transaction.atomic():
        message = ErpnextMessage.objects.select_for_update().filter(pk=message_id).first()
        if message is None or message.status in FINAL:
            return message
        if message.doctype and message.erp_name:
            _lock_record(message.doctype, message.erp_name)
        _prepare(message)
        message.save()
        return message


def _prepare(message):
    """Fill the message's step-2 fields in place (caller saves)."""
    message.prepared_at = timezone.now()
    message.erp_modified_at = parse_modified(message.erp_modified)
    message.waiting_on, message.waiting_message, message.error = "", None, ""

    # A message whose envelope is faulty never gets further than its problems.
    envelope = [p for p in (message.problems or []) if not str(p).startswith("RMS: ")]
    if envelope or not message.doctype or not message.erp_name:
        message.status = MessageStatus.PROBLEM
        message.mapped = {"title": f"{message.doctype or 'Unknown'} · {message.erp_name or '—'}", "envelope": True}
        return
    if message.doctype in CALLBACK_ACTIONS:      # ERPNext answering RMS's own request: applied at once
        callbacks.apply(message)
        return
    if message.doctype in mapping.NOT_APPLIED:
        message.status = MessageStatus.PROBLEM
        message.problems = ["RMS: " + mapping.NOT_APPLIED[message.doctype]]
        message.mapped = {"title": f"{message.doctype} · {message.erp_name}", "not_applied": True}
        return
    if mapping.spec_for(message.doctype) is None:
        message.status = MessageStatus.PROBLEM
        message.problems = [f"RMS: {message.doctype} is not a record RMS takes from ERPNext."]
        message.mapped = {"title": f"{message.doctype} · {message.erp_name}"}
        return

    # Stale: older than (or the same as) what RMS last applied for this record.
    link = ErpnextLink.objects.filter(doctype=message.doctype, erp_name=message.erp_name).first()
    if link and link.last_modified_at and message.erp_modified_at and message.erp_modified_at <= link.last_modified_at:
        message.status = MessageStatus.STALE
        message.mapped = {"title": f"{message.doctype} · {message.erp_name}"}
        message.problems = ["RMS: RMS already has a newer change of this record."]
        return

    # Supersede: one undecided message per record -- the newest.
    others = (ErpnextMessage.objects.filter(doctype=message.doctype, erp_name=message.erp_name,
                                            status__in=OPEN_STATUSES)
              .exclude(pk=message.pk))
    mine = _when(message)
    newer = [o for o in others if _when(o) > mine]
    if newer:
        message.status = MessageStatus.SUPERSEDED
        message.superseded_by = max(newer, key=_when)
        message.mapped = {"title": f"{message.doctype} · {message.erp_name}"}
        message.problems = ["RMS: a newer change of this record came in; that one is the one to decide."]
        return
    older = [o.pk for o in others if _when(o) < mine]
    if older:
        ErpnextMessage.objects.filter(pk__in=older).update(status=MessageStatus.SUPERSEDED, superseded_by=message)

    ctx = mapping.Context(company=mapping.resolve_company(message), filled=dict(message.filled or {}))
    p = mapping.plan(message, ctx)
    _file(message, p)


def _file(message, p):
    message.mapped = _serialise_plan(p)
    message.changes = p.changes
    message.problems = ["RMS: " + text for text in p.problems]
    if p.waiting_on:
        message.status = MessageStatus.WAITING
        message.waiting_on, message.waiting_message = p.waiting_on, p.waiting_message
    elif p.problems:
        message.status = MessageStatus.PROBLEM
    else:
        message.status = MessageStatus.PENDING


def _children_of(doctype):
    """The record types that can name a `doctype` record as a parent."""
    children = {spec.doctype for spec in mapping.SPECS.values()
                if any(parent.doctype == doctype for parent in spec.parents)}
    if doctype == "Branch":
        children.add("Warehouse")                 # a warehouse names its branch
    return children


def _worth_another_look(queryset):
    """Waiting / problem messages that a new parent could change. A faulty
    envelope or a record type RMS does not take never changes. (Filtered in
    Python: a JSON-key exclude would drop rows that lack the key.)"""
    rows = queryset.filter(status__in=(MessageStatus.WAITING, MessageStatus.PROBLEM)).values_list("pk", "mapped")[:500]
    return [pk for pk, mapped in rows
            if not (mapped or {}).get("envelope") and not (mapped or {}).get("not_applied")]


def prepare_waiting_on(doctype, erp_name):
    """A record was just applied: look again at the messages that may have
    needed it -- waiting on it, or a problem because it was not in RMS yet."""
    key = f"{doctype}: {erp_name}"
    ids = set(ErpnextMessage.objects.filter(status=MessageStatus.WAITING, waiting_on=key)
              .values_list("pk", flat=True))
    ids |= set(_worth_another_look(ErpnextMessage.objects.filter(doctype__in=_children_of(doctype))))
    for pk in sorted(ids):
        prepare(pk)


def sweep():
    """Messages not yet prepared (the broker was down), and waiting / problem
    ones whose parents may have arrived since. Run by beat."""
    cutoff = timezone.now() - datetime.timedelta(minutes=1)
    ids = list(ErpnextMessage.objects.filter(status=MessageStatus.RECEIVED, received_at__lt=cutoff)
               .values_list("pk", flat=True)[:500])
    ids += _worth_another_look(ErpnextMessage.objects.all())
    for pk in ids:
        prepare(pk)
    return len(ids)


# -- Approve / reject / retry ------------------------------------------------------------------


def approve(message_id, user, filled=None):
    """Write one message into RMS exactly as its plan says. Returns the message.
    Raises Refused when it cannot be approved (nothing written to RMS; the
    message keeps its fresh preview so the approver sees why)."""
    refusal = None
    with transaction.atomic():
        message = ErpnextMessage.objects.select_for_update().filter(pk=message_id).first()
        if message is None:
            raise Refused("No such message.")
        _lock_record(message.doctype, message.erp_name)
        if message.status not in (MessageStatus.PENDING, MessageStatus.FAILED):
            raise Refused(f"This message is {message.get_status_display().lower()}; only pending ones can be approved.")

        before = _now_side(message.changes)
        if filled:
            message.filled = {**(message.filled or {}), **{k: str(v) for k, v in filled.items() if v not in (None, "")}}
        _prepare(message)                              # the plan again, now
        if message.status != MessageStatus.PENDING:
            refusal = _why_not(message)
        elif message.mapped.get("needs_input"):
            missing = [f["label"] for f in message.mapped["fills"] if not f["value"]]
            refusal = "Fill in first: " + ", ".join(missing) + "."
        elif _rms_changed(before, _now_side(message.changes)):
            refusal = "The record changed in RMS since you looked. Review the new difference and approve again."
        if refusal:
            # Kept (committed): the fresh preview and any fill-ins, so the
            # approver sees why and the next Approve compares against it.
            message.save()
        else:
            return _apply(message, user)               # same transaction, same locks
    raise Refused(refusal)


def _apply(message, user):
    """Write the (just re-checked) plan. Inside approve()'s transaction."""
    ctx = mapping.Context(company=mapping.resolve_company(message), filled=dict(message.filled or {}))
    p = mapping.plan(message, ctx)
    savepoint = transaction.savepoint()
    try:
        row = _write(message, p, user)
    except ValidationError as error:
        transaction.savepoint_rollback(savepoint)
        return _failed(message, "; ".join(error.messages))
    except Exception as error:  # noqa: BLE001 -- recorded on the message for Retry, never half-written
        transaction.savepoint_rollback(savepoint)
        log.exception("ERPNext message %s failed to apply", message.pk)
        return _failed(message, f"{type(error).__name__}: {error}")
    transaction.savepoint_commit(savepoint)

    message.status = MessageStatus.APPROVED
    message.decided_by, message.decided_at = user, timezone.now()
    if row is not None:
        message.applied_model, message.applied_pk = message_model_label(p, row), str(row.pk)
    message.save()
    doctype, erp_name = message.doctype, message.erp_name
    transaction.on_commit(lambda: prepare_waiting_on(doctype, erp_name))
    return message


def message_model_label(p, row):
    return f"{row._meta.app_label}.{row._meta.object_name}"


def _failed(message, text):
    message.status, message.error = MessageStatus.FAILED, text
    message.save()
    return message


def _why_not(message):
    if message.status == MessageStatus.WAITING:
        return f"Waiting for {message.waiting_on} to be approved first."
    if message.status == MessageStatus.STALE:
        return "RMS already has a newer change of this record."
    if message.status == MessageStatus.SUPERSEDED:
        return "A newer change of this record came in; decide that one."
    problems = [p.removeprefix("RMS: ") for p in message.problems or []]
    return "Cannot be approved: " + " ".join(problems)


def reject(message_id, user, note):
    note = (note or "").strip()
    if not note:
        raise Refused("Give the reason for rejecting.")
    with transaction.atomic():
        message = ErpnextMessage.objects.select_for_update().filter(pk=message_id).first()
        if message is None:
            raise Refused("No such message.")
        if message.status in FINAL:
            raise Refused(f"This message is already {message.get_status_display().lower()}.")
        message.status = MessageStatus.REJECTED
        message.decided_by, message.decided_at, message.decision_note = user, timezone.now(), note[:500]
        message.save()
        return message


def retry(message_id):
    """A failed one: work its plan out again (it may be pending now)."""
    message = ErpnextMessage.objects.filter(pk=message_id).first()
    if message is None or message.status != MessageStatus.FAILED:
        raise Refused("Only a failed message can be retried.")
    ErpnextMessage.objects.filter(pk=message_id).update(status=MessageStatus.RECEIVED, error="")
    return prepare(message_id)


def bulk_approve(message_ids, user):
    """Approve several, parents first (the specs' order), each in its own
    transaction. Ones needing input or not pending are left. Returns
    {"approved": [...], "failed": [(id, why)], "skipped": [(id, why)]}."""
    messages = list(ErpnextMessage.objects.filter(pk__in=message_ids))
    order = {doctype: spec.order for doctype, spec in mapping.SPECS.items()}
    messages.sort(key=lambda m: (order.get(m.doctype, 99), _when(m)))
    result = {"approved": [], "failed": [], "skipped": []}
    for message in messages:
        if message.status != MessageStatus.PENDING:
            result["skipped"].append((message.pk, f"{message.get_status_display()}"))
            continue
        if (message.mapped or {}).get("needs_input"):
            result["skipped"].append((message.pk, "needs input"))
            continue
        try:
            done = approve(message.pk, user)
        except Refused as refusal:
            result["skipped"].append((message.pk, refusal.message))
            continue
        if done.status == MessageStatus.APPROVED:
            result["approved"].append(message.pk)
        else:
            result["failed"].append((message.pk, done.error))
    return result


# -- Writing ---------------------------------------------------------------------------------


def _clean(row):
    """Validate like a form would -- except database-made fields (a vehicle's
    identifier), which cannot be read before the row is saved."""
    from django.db.models import GeneratedField

    row.full_clean(exclude=[f.name for f in row._meta.fields if isinstance(f, GeneratedField)])


def _write(message, p, user):
    """Write the plan. Raises on any failure (the caller rolls back)."""
    modified_at = message.erp_modified_at or message.received_at
    if p.action == "link":                       # a warehouse -> its branch
        _link("Warehouse", message.erp_name, p.link_to, modified_at)
        return p.link_to
    if p.action == "skip":
        raise ValidationError("Nothing to apply for this message.")

    model = p.spec.model
    values = dict(p.values)
    designation = values.pop("designation", None) if p.spec.doctype == "Employee" else None

    if p.action == "deactivate":
        row = p.obj
        row.is_active = False
        if hasattr(row, "modified_by"):
            row.modified_by = user
        row.save()
    elif p.action == "create":
        row = model(**values)
        if designation is not None:
            row.designation = designation
        if hasattr(row, "approval_status"):
            row.approval_status = ApprovalStatus.APPROVED
        if hasattr(row, "created_by"):
            row.created_by = row.modified_by = user
        _clean(row)
        row.save()
        if designation is not None:
            from apps.crew.services import set_designation

            set_designation(row, designation, branch=row.branch, by=user)
    else:                                        # update
        row = model.objects.select_for_update().get(pk=p.obj.pk)
        for attr, value in values.items():
            setattr(row, attr, value)
        if hasattr(row, "modified_by"):
            row.modified_by = user
        _clean(row)
        row.save()
        if designation is not None and row.designation_id != designation.pk:
            from apps.crew.services import set_designation

            set_designation(row, designation, branch=row.branch, by=user)

    _link(message.doctype, message.erp_name, row, modified_at)
    if p.warehouse:                              # a branch: its warehouse belongs to it
        _link("Warehouse", p.warehouse, row, modified_at, keep_modified=True)
    return row


def _link(doctype, erp_name, row, modified_at, keep_modified=False):
    """Record (or move) the ERPNext record -> RMS row link."""
    label = f"{row._meta.app_label}.{row._meta.object_name}"
    link, created = ErpnextLink.objects.get_or_create(
        doctype=doctype, erp_name=erp_name,
        defaults={"model": label, "object_id": str(row.pk), "last_modified_at": None if keep_modified else modified_at},
    )
    if not created:
        link.model, link.object_id = label, str(row.pk)
        if not keep_modified:
            link.last_modified_at = modified_at
        link.save()
    return link
