"""Inventory Transfer: vehicles from one branch to one other branch.

Owner decisions, 29-30 Nov 2026 (plan "ERPNext step 2, Inventory Transfer,
Service bridge"):
- one From branch, one To branch, many vehicles; numbered RMS-VT-00001, one
  series for every company -- ERPNext names its document by it;
- raised in RMS, sent to ERPNext (apps/integrations/outbound.queue_transfer);
  ERPNext approves (some or all vehicles) or rejects through its callback
  (apps/integrations/callbacks.py);
- then an RMS user **confirms** -- acknowledge only, no refusal, same
  permission as raising -- and only then do the vehicles move;
- a vehicle out on rent at confirmation moves when it comes back
  (release_waiting, called by the rental flows; a 5-minute sweep catches any
  left over);
- vehicles stay rentable while a transfer is pending;
- a vehicle is never on two open transfers (database constraint), and its
  branch cannot be changed by hand while it is on one (VehicleForm);
- cancel only while pending ERPNext; the cancel goes to ERPNext too.
"""

import logging

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.fleet.models import (
    OPEN_TRANSFER_LINE,
    InventoryTransfer,
    InventoryTransferLine,
    TransferCounter,
    TransferLineStatus,
    TransferSendState,
    TransferStatus,
    Vehicle,
)

log = logging.getLogger(__name__)


class TransferRefused(Exception):
    """Shown to the user as it is."""

    def __init__(self, message, field=""):
        super().__init__(message)
        self.message, self.field = message, field


def transfer_no(number):
    return f"RMS-VT-{number:05d}"


def open_transfer_of(vehicle_id):
    """The open transfer a vehicle is on, or ''."""
    return (InventoryTransferLine.objects.filter(vehicle_id=vehicle_id, status__in=OPEN_TRANSFER_LINE)
            .values_list("transfer__transfer_no", flat=True).first() or "")


def _next_number():
    counter, _ = TransferCounter.objects.select_for_update().get_or_create(key="transfer")
    counter.last_number += 1
    counter.save(update_fields=["last_number"])
    return counter.last_number


def _send(transfer, cancel=False):
    """Queue it for ERPNext -- never failing the change that caused it."""
    try:
        from apps.integrations import outbound

        with transaction.atomic():
            (outbound.queue_transfer_cancel if cancel else outbound.queue_transfer)(transfer)
    except Exception:  # noqa: BLE001
        log.exception("ERPNext transfer message not queued for %s", transfer.transfer_no)
        if not cancel:
            InventoryTransfer.objects.filter(pk=transfer.pk).update(
                send_state=TransferSendState.FAILED, send_error="Could not be queued for ERPNext.")


# -- Raise ------------------------------------------------------------------------------


def raise_transfer(user, from_branch, to_branch, vehicle_ids, remarks=""):
    if from_branch is None:
        raise TransferRefused("Pick the branch the vehicles leave.", "from_branch")
    if to_branch is None:
        raise TransferRefused("Pick the branch the vehicles go to.", "to_branch")
    if from_branch.pk == to_branch.pk:
        raise TransferRefused("The vehicles must go to another branch.", "to_branch")
    if from_branch.company_id != to_branch.company_id:
        raise TransferRefused("Both branches must belong to the same company.", "to_branch")
    ids = sorted({int(v) for v in vehicle_ids or []})
    if not ids:
        raise TransferRefused("Pick at least one vehicle.", "vehicles")

    with transaction.atomic():
        vehicles = list(Vehicle.objects.select_for_update().filter(pk__in=ids).order_by("pk"))
        if len(vehicles) != len(ids):
            raise TransferRefused("A vehicle picked no longer exists.", "vehicles")
        for v in vehicles:
            if v.current_branch_id != from_branch.pk:
                raise TransferRefused(f"{v.vehicle_code} is not at {from_branch.name}.", "vehicles")
            if not v.is_active:
                raise TransferRefused(f"{v.vehicle_code} is inactive.", "vehicles")
            on = open_transfer_of(v.pk)
            if on:
                raise TransferRefused(f"{v.vehicle_code} is already on transfer {on}.", "vehicles")
        number = _next_number()
        transfer = InventoryTransfer.objects.create(
            company_id=from_branch.company_id, number=number, transfer_no=transfer_no(number),
            from_branch=from_branch, to_branch=to_branch, remarks=(remarks or "").strip(),
            requested_by=user, requested_at=timezone.now(), created_by=user, modified_by=user,
        )
        try:
            with transaction.atomic():
                InventoryTransferLine.objects.bulk_create(
                    [InventoryTransferLine(transfer=transfer, vehicle=v) for v in vehicles])
        except IntegrityError as error:              # raced another transfer
            raise TransferRefused("A vehicle picked went on another transfer just now. Try again.",
                                  "vehicles") from error
        _send(transfer)
    return transfer


# -- Cancel (pending only) --------------------------------------------------------------


def _locked(transfer_id, company_ids):
    transfer = (InventoryTransfer.objects.select_for_update()
                .filter(pk=transfer_id, company_id__in=company_ids).first())
    if transfer is None:
        raise TransferRefused("No such transfer.")
    return transfer


def cancel(user, transfer_id, company_ids, reason):
    reason = (reason or "").strip()
    if not reason:
        raise TransferRefused("Say why it is cancelled.", "reason")
    with transaction.atomic():
        transfer = _locked(transfer_id, company_ids)
        if transfer.status != TransferStatus.PENDING_ERPNEXT:
            raise TransferRefused(f"Only a transfer pending ERPNext approval can be cancelled; this one is "
                                  f"{transfer.get_status_display().lower()}.")
        now = timezone.now()
        transfer.status, transfer.cancelled_by, transfer.cancelled_at = TransferStatus.CANCELLED, user, now
        transfer.cancel_reason, transfer.modified_by = reason[:500], user
        transfer.save()
        transfer.lines.update(status=TransferLineStatus.CANCELLED)
        _send(transfer, cancel=True)
    return transfer


def retry_send(user, transfer_id, company_ids):
    """Retry send: ERPNext has not got the transfer."""
    from apps.integrations import outbound
    from apps.integrations.models import ErpnextOutbound

    with transaction.atomic():
        transfer = _locked(transfer_id, company_ids)
        if transfer.status != TransferStatus.PENDING_ERPNEXT or transfer.send_state == TransferSendState.SENT:
            raise TransferRefused("Only a transfer ERPNext has not received can be sent again.")
        row = ErpnextOutbound.objects.filter(ref=transfer.transfer_no).first()
        if row is None:
            _send(transfer)
        else:
            outbound.resend(row)
    transfer.refresh_from_db()
    return transfer


# -- ERPNext's answer (apps/integrations/callbacks.py) ----------------------------------


def erpnext_answered(transfer_no, action, vehicle_codes, note, at):
    """approved (with the vehicles ERPNext approved -- the rest are rejected) or
    rejected. Returns (transfer, problem); a problem is stored on the message,
    nothing changes."""
    with transaction.atomic():
        transfer = InventoryTransfer.objects.select_for_update().filter(transfer_no=transfer_no).first()
        if transfer is None:
            return None, f"No transfer {transfer_no} in RMS."
        if transfer.status == TransferStatus.CANCELLED:
            return transfer, f"Transfer {transfer_no} was cancelled in RMS; nothing moved."
        if transfer.status != TransferStatus.PENDING_ERPNEXT:
            return transfer, (f"Transfer {transfer_no} is already {transfer.get_status_display().lower()}; "
                              f"this answer changed nothing.")
        lines = list(transfer.lines.select_related("vehicle"))
        if action == "approved":
            wanted = {str(c).strip().upper() for c in vehicle_codes or []}
            known = {line.vehicle.vehicle_code.upper() for line in lines}
            unknown = sorted(wanted - known)
            if not wanted:
                return transfer, "ERPNext approved it without naming any vehicle."
            if unknown:
                return transfer, f"ERPNext approved vehicles not on this transfer: {', '.join(unknown)}."
            for line in lines:
                line.status = (TransferLineStatus.APPROVED if line.vehicle.vehicle_code.upper() in wanted
                               else TransferLineStatus.REJECTED)
                line.save(update_fields=["status"])
            transfer.status = TransferStatus.ERPNEXT_APPROVED
        else:
            transfer.lines.update(status=TransferLineStatus.REJECTED)
            transfer.status = TransferStatus.REJECTED
        transfer.erpnext_at, transfer.erpnext_note = at, (note or "")[:500]
        transfer.send_state = TransferSendState.SENT
        transfer.save()
    return transfer, ""


# -- Confirm (acknowledge and move) ----------------------------------------------------


def _move(line, now):
    Vehicle.objects.filter(pk=line.vehicle_id).update(current_branch_id=line.transfer.to_branch_id,
                                                      modified_on=now)
    line.status, line.moved_at = TransferLineStatus.MOVED, now
    line.save(update_fields=["status", "moved_at"])


def confirm(user, transfer_id, company_ids):
    from apps.rental.services import active_rentals

    with transaction.atomic():
        transfer = _locked(transfer_id, company_ids)
        if transfer.status != TransferStatus.ERPNEXT_APPROVED:
            raise TransferRefused("Only a transfer ERPNext has approved can be confirmed.")
        lines = list(transfer.lines.select_related("transfer").filter(status=TransferLineStatus.APPROVED))
        Vehicle.objects.select_for_update().filter(pk__in=[line.vehicle_id for line in lines]).count()
        rented = active_rentals([line.vehicle_id for line in lines])
        now = timezone.now()
        for line in lines:
            if line.vehicle_id in rented:
                line.status = TransferLineStatus.WAITING_RETURN
                line.save(update_fields=["status"])
            else:
                _move(line, now)
        transfer.status, transfer.confirmed_by, transfer.confirmed_at = TransferStatus.CONFIRMED, user, now
        transfer.modified_by = user
        transfer.save()
    return transfer


def release_waiting(vehicle_ids):
    """A vehicle came back (returned, removed, replaced, its order cancelled):
    if a confirmed transfer was holding it, it moves now. Safe to call for any
    vehicle; never fails the rental flow that called it."""
    ids = [v for v in vehicle_ids if v]
    if not ids:
        return 0
    try:
        from apps.rental.services import active_rentals

        with transaction.atomic():
            lines = list(InventoryTransferLine.objects.select_for_update().select_related("transfer")
                         .filter(vehicle_id__in=ids, status=TransferLineStatus.WAITING_RETURN))
            if not lines:
                return 0
            rented = active_rentals([line.vehicle_id for line in lines])
            now, moved = timezone.now(), 0
            for line in lines:
                if line.vehicle_id not in rented:
                    _move(line, now)
                    moved += 1
            return moved
    except Exception:  # noqa: BLE001 -- a transfer must never break a return
        log.exception("transfer release failed for vehicles %s", ids)
        return 0


def sweep():
    """Beat, every 5 minutes: any held vehicle no longer on rent moves."""
    ids = list(InventoryTransferLine.objects.filter(status=TransferLineStatus.WAITING_RETURN)
               .values_list("vehicle_id", flat=True))
    return release_waiting(ids)


def release_after_commit(vehicle_ids):
    """For the rental flows: once their change has committed, move any held
    vehicle among these (rental.services return / replace / remove,
    rental.requests.cancel_order)."""
    ids = [v for v in vehicle_ids if v]
    if ids:
        transaction.on_commit(lambda: release_waiting(ids))
