"""ERPNext record -> RMS row: one spec per DocType (design/10-erpnext-integration.md §20).

A spec says how an ERPNext record is found in RMS (the link table, then the
shared code: ERPNext name = RMS code, §18), which RMS fields it writes, which
parents it needs, what the approver must fill in that ERPNext does not send,
what RMS owns and never lets ERPNext overwrite, and how the record reads on the
inbox screens. `plan()` works it all out without writing anything; approval
(apply.py) writes exactly what the plan says, nothing else.

Nothing here decides whether to write: every write waits for a person's
Approve (owner, 30 Nov 2026).
"""

from dataclasses import dataclass, field

from django.db.models import Q

from apps.integrations.models import ErpnextLink, ErpnextMessage, MessageStatus

LINKED, PENDING, MISSING = "linked", "pending", "missing"


@dataclass
class Parent:
    """A link field: the ERPNext key in `data` naming another ERPNext record."""

    key: str
    doctype: str
    label: str
    attr: str = ""                 # the RMS FK it fills ("" = only shown / used by code)
    required: bool = True


@dataclass
class Fill:
    """A value RMS needs that ERPNext does not send; the approver gives it."""

    name: str
    label: str
    kind: str                      # "text" | "choice"
    options: list = field(default_factory=list)       # [(value, label)]
    value: str = ""                # suggested, or what the approver chose
    note: str = ""


@dataclass
class Plan:
    """What approving one message would do."""

    spec: "Spec"
    action: str                    # create / update / deactivate / link / skip
    obj: object = None             # the RMS row (update / deactivate)
    values: dict = field(default_factory=dict)        # RMS field -> value to write
    changes: list = field(default_factory=list)       # [{field, label, now, new, kept}]
    display: list = field(default_factory=list)       # [{label, value, state, note}]
    extras: list = field(default_factory=list)        # ERPNext fields RMS does not use
    problems: list = field(default_factory=list)
    fills: list = field(default_factory=list)          # [Fill]
    waiting_on: str = ""
    waiting_message: object = None
    title: str = ""
    summary: list = field(default_factory=list)       # 2-3 key details for the list
    link_to: object = None         # Warehouse: the branch it belongs to
    warehouse: str = ""            # Branch: its ERPNext warehouse, linked to it on approval

    @property
    def needs_input(self):
        return any(not f.value for f in self.fills)


# -- Context -------------------------------------------------------------------------------


@dataclass
class Context:
    company: object
    filled: dict = field(default_factory=dict)


def resolve_company(message):
    """The RMS company a message belongs to: by name, else the only one (one
    company in ERPNext and RMS -- owner, 23 Nov 2026)."""
    from apps.company.models import Company

    name = (message.company_name or "").strip()
    if name:
        found = Company.objects.filter(Q(name__iexact=name) | Q(short_code__iexact=name)).first()
        if found:
            return found
    companies = list(Company.objects.filter(is_active=True)[:2])
    return companies[0] if len(companies) == 1 else None


# -- Specs ---------------------------------------------------------------------------------


@dataclass
class Spec:
    doctype: str
    model_label: str               # "fleet.Vehicle"
    noun: str                      # how a person calls it
    code_attr: str                 # the RMS field holding the shared code
    code_keys: tuple               # data keys giving the code, first non-empty wins
    name_attr: str = ""            # the RMS name field also matched (Country, State)
    company_scoped: bool = True
    fields: list = field(default_factory=list)        # [(data key, RMS attr, label)]
    parents: list = field(default_factory=list)       # [Parent]
    owned: list = field(default_factory=list)         # RMS-owned labels, shown as "kept"
    list_keys: tuple = ()          # data keys / parent keys shown as the list's key details
    order: int = 0                 # bulk approval order (parents first)

    @property
    def model(self):
        from django.apps import apps

        return apps.get_model(self.model_label)


def _max(model, attr):
    return model._meta.get_field(attr).max_length


SPECS = {}


def _spec(spec):
    SPECS[spec.doctype] = spec
    return spec


_spec(Spec("Country", "company.Country", "country", "short_code", ("code",), name_attr="name",
           company_scoped=False, fields=[("country_name", "name", "Country Name")],
           list_keys=("code",), order=1))
_spec(Spec("State", "company.State", "state", "short_code", ("state_code",), name_attr="name",
           company_scoped=False, fields=[("state_name", "name", "State Name")],
           parents=[Parent("country", "Country", "Country", "country")], list_keys=("country",), order=2))
_spec(Spec("Branch", "company.Branch", "branch", "short_code", ("branch_code",), name_attr="name",
           fields=[("branch", "name", "Branch Name")],
           parents=[Parent("state", "State", "State", required=False)],
           owned=["Working times", "Device settings", "Multi-device", "Test rides", "Hotel", "Address",
                  "Coordinates", "Contact no", "Order prefix"],
           list_keys=("state", "warehouse"), order=3))
_spec(Spec("Warehouse", "company.Branch", "warehouse", "", (), list_keys=("branch",), order=4))
_spec(Spec("Brand", "fleet.Brand", "brand", "brand_code", (), fields=[("brand", "brand_name", "Brand Name"),
                                                                       ("description", "description", "Description")],
           order=5))
_spec(Spec("Item Group", "fleet.Category", "category", "category_code", ("code",),
           fields=[("item_group_name", "category_name", "Category Name")],
           list_keys=("parent_item_group",), order=6))
_spec(Spec("Item", "fleet.VehicleType", "vehicle type", "vehicle_type_code", ("item_code",),
           fields=[("item_name", "vehicle_type_name", "Vehicle Type Name"),
                   ("description", "description", "Description")],
           parents=[Parent("item_group", "Item Group", "Category", "category"),
                    Parent("brand", "Brand", "Brand", "brand")],
           owned=["Tax", "Direct rent"], list_keys=("item_group", "brand"), order=7))
_spec(Spec("Serial No", "fleet.Vehicle", "vehicle", "vehicle_code", ("serial_no",),
           fields=[("item_name", "vehicle_name", "Vehicle Name"), ("rfid_epc", "rfid_epc", "RFID Tag EPC")],
           parents=[Parent("item_code", "Item", "Vehicle Type", "vehicle_type"),
                    Parent("warehouse", "Warehouse", "Warehouse (branch)", required=False)],
           owned=["Availability", "Current branch (after it is created)"],
           list_keys=("item_code", "warehouse"), order=8))
_spec(Spec("Department", "company.Department", "department", "short_code", (), name_attr="name",
           fields=[("department_name", "name", "Department Name")], list_keys=("parent_department",), order=9))
_spec(Spec("Designation", "crew.Designation", "designation", "code", (), name_attr="title",
           fields=[("designation_name", "title", "Designation Title"), ("description", "description", "Description")],
           owned=["Roster category", "Rank", "Attendance method", "Team scope"], order=10))
_spec(Spec("Employee", "crew.Employee", "employee", "employee_code", (),
           fields=[("cell_number", "mobile", "Mobile Number")],
           parents=[Parent("designation", "Designation", "Designation", "designation"),
                    Parent("branch", "Branch", "Branch", "branch", required=False),
                    Parent("department", "Department", "Department", required=False)],
           owned=["Photo", "Date of birth", "Gender", "Nationality", "Email", "Emergency contact",
                  "Attendance method", "Blocked"],
           list_keys=("designation", "branch"), order=11))

# Sent by ERPNext but not applied in this step (owner, 30 Nov 2026).
NOT_APPLIED = {
    "Branch Type": "Branch types are fixed in RMS (Head Office / Depot / Station); nothing to apply.",
    "Event Location": "Event locations are handled in a later step.",
    "Asset": "Assets are handled in a later step.",
}


def spec_for(doctype):
    return SPECS.get(doctype)


# -- Finding RMS rows ------------------------------------------------------------------------


def _scoped(spec, company):
    qs = spec.model.objects.all()
    return qs.filter(company=company) if spec.company_scoped and company is not None else qs


def find_row(spec, erp_name, code, company):
    """The RMS row for an ERPNext record: the link, else the shared code (or
    name). Returns (row, how) -- how is "link" / "code" / None."""
    link = ErpnextLink.objects.filter(doctype=spec.doctype, erp_name=erp_name).first()
    if link is not None:
        row = spec.model.objects.filter(pk=link.object_id).first()
        if row is not None:
            return row, "link"
    if not spec.code_attr:
        return None, None
    qs = _scoped(spec, company)
    for value in dict.fromkeys(v for v in (code, erp_name) if v):
        row = qs.filter(**{f"{spec.code_attr}__iexact": value}).first()
        if row is None and spec.name_attr:
            row = qs.filter(**{f"{spec.name_attr}__iexact": value}).first()
        if row is not None:
            return row, "code"
    return None, None


def open_message_for(doctype, erp_name):
    """The newest undecided message for a record, if any."""
    return (ErpnextMessage.objects.filter(doctype=doctype, erp_name=erp_name,
                                          status__in=(MessageStatus.PENDING, MessageStatus.WAITING,
                                                      MessageStatus.PROBLEM, MessageStatus.RECEIVED,
                                                      MessageStatus.FAILED))
            .order_by("-erp_modified_at", "-received_at").first())


def resolve_parent(parent, value, company):
    """(state, row, message): linked/pending/missing for one link field."""
    if parent.doctype == "Warehouse":
        branch = warehouse_branch(value)
        if branch is not None:
            return LINKED, branch, None
    else:
        spec = SPECS.get(parent.doctype)
        if spec is not None:
            row, _ = find_row(spec, value, value, company)
            if row is not None:
                return LINKED, row, None
    message = open_message_for(parent.doctype, value)
    return (PENDING, None, message) if message else (MISSING, None, None)


def warehouse_branch(warehouse):
    """The RMS branch an ERPNext warehouse belongs to (its link), or None."""
    from apps.company.models import Branch

    if not warehouse:
        return None
    link = ErpnextLink.objects.filter(doctype="Warehouse", erp_name=warehouse).first()
    return Branch.objects.filter(pk=link.object_id).first() if link else None


# -- Planning -------------------------------------------------------------------------------


def _text(value):
    return "" if value is None else str(value).strip()


def _show(value):
    if value is None or value == "":
        return "—"
    return str(value)


def _row_label(row):
    if row is None:
        return "—"
    for attr in ("name", "title", "category_name", "brand_name", "vehicle_type_name", "vehicle_name"):
        if hasattr(row, attr) and getattr(row, attr):
            code = None
            for code_attr in ("short_code", "code", "category_code", "brand_code", "vehicle_type_code",
                              "vehicle_code", "employee_code"):
                if hasattr(row, code_attr) and getattr(row, code_attr):
                    code = getattr(row, code_attr)
                    break
            label = getattr(row, attr)
            return f"{label} ({code})" if code and code != label else label
    return str(row)


def plan(message, ctx):
    """Work out what approving `message` would do. Writes nothing."""
    spec = SPECS[message.doctype]
    data = (message.payload or {}).get("data") or {}
    action = message.action or "create"
    erp_name = message.erp_name
    p = Plan(spec=spec, action=action)
    used = {"name"}

    # The shared code: the first non-empty code key, else the ERPNext name.
    code = next((_text(data.get(k)) for k in spec.code_keys if _text(data.get(k))), "") or erp_name
    used.update(spec.code_keys)

    row, how = (find_row(spec, erp_name, code, ctx.company) if spec.code_attr else (None, None))
    p.obj = row
    p.title = _title(spec, data, erp_name)

    if spec.doctype == "Warehouse":
        return _plan_warehouse(p, data, ctx, used, erp_name)

    # A group record (ERPNext tree node) is not an RMS row.
    if data.get("is_group") in (1, True, "1"):
        p.action = "skip"
        p.problems.append(f"This {spec.noun} is a group in ERPNext, not a single record: nothing to apply. Reject it.")
        return _finish(p, data, used)
    if spec.doctype == "Item" and data.get("has_serial_no") in (0, False, "0"):
        p.action = "skip"
        p.problems.append("This item has no serial numbers, so it is not a rental vehicle type. Reject it.")
        return _finish(p, data, used)

    if action == "deactivate":
        return _plan_deactivate(p, ctx, used, data)

    if row is None:
        p.action = "create"
    elif action == "create":
        p.action = "update"           # already in RMS (matched by code): this becomes an update

    # The code itself, on create (the shared key never changes on an update).
    model = spec.model
    if p.action == "create" and spec.code_attr:
        limit = _max(model, spec.code_attr)
        if len(code) > limit:
            p.fills.append(Fill("code", f"{model._meta.get_field(spec.code_attr).verbose_name}", "text",
                                value=_text(ctx.filled.get("code")),
                                note=f"ERPNext's “{code}” is longer than {limit} characters; give a short code."))
            code = _text(ctx.filled.get("code"))
        if code:
            p.values[spec.code_attr] = code
        p.display.append({"label": str(model._meta.get_field(spec.code_attr).verbose_name), "value": code or "—",
                          "state": "", "note": ""})

    # Plain fields.
    for key, attr, label in spec.fields:
        used.add(key)
        value = _text(data.get(key))
        if attr == "rfid_epc" and not value:
            continue                   # ERPNext has no tag: keep RMS's
        limit = _max(model, attr)
        if limit and len(value) > limit:
            p.problems.append(f"{label} is longer than {limit} characters.")
        p.values[attr] = value[:limit] if limit else value
        p.display.append({"label": label, "value": _show(value), "state": "", "note": ""})

    # Per-type specifics.
    extra = _EXTRA.get(spec.doctype)
    if extra:
        extra(p, data, ctx, used)

    # Parents.
    for parent in spec.parents:
        used.add(parent.key)
        value = _text(data.get(parent.key))
        if not value:
            if parent.required:
                p.problems.append(f"{parent.label} is missing in ERPNext.")
            p.display.append({"label": parent.label, "value": "—", "state": "", "note": ""})
            continue
        state, prow, pmsg = resolve_parent(parent, value, ctx.company)
        note = {LINKED: "in RMS", PENDING: "waiting for approval", MISSING: "not in RMS"}[state]
        p.display.append({"label": parent.label, "value": value if prow is None else _row_label(prow),
                          "state": state, "note": note, "message": pmsg.pk if pmsg else None})
        if state == LINKED:
            if parent.attr:
                p.values[parent.attr] = prow
            continue
        # Wait for a parent still in the inbox when it is needed: a required link,
        # or a new vehicle's warehouse (it decides the branch it starts at).
        needed = parent.required or (parent.doctype == "Warehouse" and p.action == "create")
        if state == PENDING and needed:
            p.waiting_on, p.waiting_message = f"{parent.doctype}: {value}", pmsg
        elif state == MISSING and parent.required:
            p.problems.append(f"{parent.label} “{value}” is not in RMS and ERPNext has not sent it.")

    # Company.
    if spec.company_scoped:
        if ctx.company is None:
            p.problems.append("Which RMS company this belongs to is not clear.")
        else:
            p.values["company"] = ctx.company

    if p.action == "create" and "is_active" not in p.values:
        p.values["is_active"] = not _disabled(spec, data)

    _diff(p)
    return _finish(p, data, used)


def _disabled(spec, data):
    if data.get("disabled") in (1, True, "1"):
        return True
    if spec.doctype == "Employee" and _text(data.get("status")) in ("Left", "Inactive", "Suspended"):
        return True
    if spec.doctype == "Serial No" and _text(data.get("status")) and _text(data.get("status")) != "Active":
        return True
    return False


def _title(spec, data, erp_name):
    name = (_text(data.get("employee_name")) or _text(data.get("item_name")) or _text(data.get("branch"))
            or _text(data.get("state_name")) or _text(data.get("country_name")) or _text(data.get("brand"))
            or _text(data.get("item_group_name")) or _text(data.get("department_name"))
            or _text(data.get("designation_name")) or _text(data.get("warehouse_name")))
    noun = {"Serial No": "Vehicle", "Item": "Vehicle Type", "Item Group": "Category"}.get(spec.doctype, spec.doctype)
    if name and name != erp_name:
        return f"{noun} · {erp_name} — {name}"
    return f"{noun} · {erp_name}"


def _plan_deactivate(p, ctx, used, data):
    spec = p.spec
    if p.obj is None:
        p.action = "skip"
        p.problems.append(f"This {spec.noun} is not in RMS, so there is nothing to deactivate. Reject it.")
        return _finish(p, data, used)
    if not getattr(p.obj, "is_active", True):
        p.action = "skip"
        p.problems.append(f"This {spec.noun} is already inactive in RMS. Reject it.")
        return _finish(p, data, used)
    busy = _in_use(spec, p.obj)
    if busy:
        p.problems.append(busy)
    p.values = {"is_active": False}
    p.changes = [{"field": "is_active", "label": "Active", "now": "Yes", "new": "No", "kept": False}]
    p.display.append({"label": "Status in RMS", "value": "Active → Inactive", "state": "", "note": ""})
    return _finish(p, data, used)


def _in_use(spec, row):
    """Why a record cannot be deactivated right now, or ""."""
    if spec.doctype == "Serial No":
        from apps.rental.models import OrderItem, OrderItemStatus

        if OrderItem.objects.filter(vehicle=row, status=OrderItemStatus.ACTIVE).exists():
            return "The vehicle is out on a rental; approve again once it is returned."
    if spec.doctype == "Branch":
        from apps.rental.models import Order, OrderStatus

        if Order.objects.filter(branch=row, status=OrderStatus.ACTIVE).exists():
            return "The branch has running orders; approve again once they are closed."
    if spec.doctype == "Employee":
        from apps.crew.models import Attendance, PunchType

        if Attendance.objects.filter(employee=row, punch_type=PunchType.PUNCH_IN, punch_out__isnull=True).exists():
            return "The employee is punched in; approve again after they punch out."
    return ""


def _plan_warehouse(p, data, ctx, used, erp_name):
    """A warehouse is not an RMS row: approving it links it to its branch."""
    used.update(("warehouse_name", "warehouse_type", "parent_warehouse", "is_group", "disabled", "branch"))
    p.display.append({"label": "Warehouse", "value": _show(data.get("warehouse_name") or p.title), "state": "",
                      "note": ""})
    if data.get("is_group") in (1, True, "1"):
        p.action = "skip"
        p.problems.append("A group warehouse holds no vehicles: nothing to link. Reject it.")
        return _finish(p, data, used)
    branch_name = _text(data.get("branch"))
    current = warehouse_branch(erp_name)
    if not branch_name:
        p.problems.append("ERPNext did not say which branch this warehouse belongs to (its Branch field).")
        return _finish(p, data, used)
    state, branch, pmsg = resolve_parent(Parent("branch", "Branch", "Branch"), branch_name, ctx.company)
    p.display.append({"label": "Branch", "value": branch_name if branch is None else _row_label(branch),
                      "state": state, "note": {LINKED: "in RMS", PENDING: "waiting for approval",
                                               MISSING: "not in RMS"}[state],
                      "message": pmsg.pk if pmsg else None})
    if state == PENDING:
        p.waiting_on, p.waiting_message = f"Branch: {branch_name}", pmsg
    elif state == MISSING:
        p.problems.append(f"Branch “{branch_name}” is not in RMS and ERPNext has not sent it.")
    else:
        p.action, p.link_to = "link", branch
        p.changes = [{"field": "warehouse", "label": "Warehouse belongs to", "now": _row_label(current),
                      "new": _row_label(branch), "kept": False}]
    return _finish(p, data, used)


# -- Per-type specifics --------------------------------------------------------------------


def _extra_branch(p, data, ctx, used):
    from apps.company.models import BranchType, Location

    used.update(("branch_type", "company", "location", "warehouse"))
    warehouse = _text(data.get("warehouse"))
    if warehouse:
        p.warehouse = warehouse
        owner = warehouse_branch(warehouse)
        note = ("linked to this branch on approval" if owner is None or owner.pk == getattr(p.obj, "pk", None)
                else f"now linked to {_row_label(owner)}; approval moves the link here")
        p.display.append({"label": "Warehouse", "value": warehouse, "state": "", "note": note})
    kind = _text(data.get("branch_type")).lower()
    branch_type = (BranchType.HEAD_OFFICE if "head" in kind else BranchType.DEPOT if "depot" in kind
                   else BranchType.STATION)
    if p.action == "create" or (p.obj is not None and p.obj.branch_type != branch_type):
        p.values["branch_type"] = branch_type
    p.display.append({"label": "Branch Type", "value": BranchType(branch_type).label, "state": "", "note": ""})
    if p.action != "create":
        return                         # an existing branch keeps its RMS location
    # Location: RMS's area, not sent by ERPNext. Suggest the only one in the branch's state.
    locations = Location.objects.filter(is_active=True).select_related("state").order_by("name")
    state_name = _text(data.get("state"))
    if state_name:
        in_state = [loc for loc in locations if state_name.lower() in (loc.state.name.lower(),
                                                                         loc.state.short_code.lower())]
    else:
        in_state = []
    chosen = _text(ctx.filled.get("location")) or (str(in_state[0].pk) if len(in_state) == 1 else "")
    p.fills.append(Fill("location", "Location (RMS area)", "choice",
                        [(str(loc.pk), f"{loc.name} — {loc.state.name}") for loc in locations], chosen,
                        "RMS groups branches by location; ERPNext does not send it."))
    if chosen:
        p.values["location"] = Location.objects.filter(pk=chosen).first()


def _extra_brand(p, data, ctx, used):
    pass


def _extra_vehicle(p, data, ctx, used):
    from apps.fleet.models import UOM

    used.update(("status", "serial_no", "description", "purchase_date", "supplier", "warranty_expiry_date",
                 "warranty_period", "amc_expiry_date", "registration_no"))
    if p.action != "create":
        return
    # Its branch, from its warehouse -- on create only (after that RMS owns it).
    branch = warehouse_branch(_text(data.get("warehouse")))
    p.values["current_branch"] = branch
    p.display.append({"label": "Starts at branch", "value": _row_label(branch) if branch else "no branch yet",
                      "state": "", "note": "" if branch else "its warehouse is not a branch (e.g. main warehouse)"})
    # UOM: RMS needs one; ERPNext's Item carries stock_uom.
    uoms = list(UOM.objects.filter(company=ctx.company, is_active=True).order_by("uom_name")) if ctx.company else []
    stock_uom = _item_stock_uom(_text(data.get("item_code")))
    suggested = next((u for u in uoms if stock_uom and stock_uom.lower() in (u.uom_name.lower(), u.uom_code.lower())),
                     uoms[0] if len(uoms) == 1 else None)
    chosen = _text(ctx.filled.get("uom")) or (str(suggested.pk) if suggested else "")
    p.fills.append(Fill("uom", "Unit of Measure", "choice", [(str(u.pk), u.uom_name) for u in uoms], chosen,
                        f"ERPNext's stock unit is “{stock_uom or '—'}”."))
    if chosen:
        p.values["uom"] = UOM.objects.filter(pk=chosen).first()


def _item_stock_uom(item_code):
    if not item_code:
        return ""
    message = (ErpnextMessage.objects.filter(doctype="Item", erp_name=item_code).exclude(payload=None)
               .order_by("-received_at").first())
    return _text(((message.payload or {}).get("data") or {}).get("stock_uom")) if message else ""


def _extra_employee(p, data, ctx, used):
    used.update(("employee_name", "status"))
    full = _text(data.get("employee_name"))
    first, _, last = full.partition(" ")
    p.values["first_name"], p.values["last_name"] = first[:100], last.strip()[:100]
    p.display.insert(0, {"label": "Employee Name", "value": _show(full), "state": "", "note": ""})
    if not first:
        p.problems.append("Employee name is missing.")
    p.display.append({"label": "Status in ERPNext", "value": _show(data.get("status")), "state": "", "note": ""})


def _extra_item(p, data, ctx, used):
    used.update(("stock_uom", "has_serial_no", "serial_no_series", "disabled"))
    p.display.append({"label": "Stock Unit", "value": _show(data.get("stock_uom")), "state": "", "note": ""})


def _extra_item_group(p, data, ctx, used):
    used.update(("parent_item_group", "is_group", "code"))


_EXTRA = {
    "Branch": _extra_branch,
    "Serial No": _extra_vehicle,
    "Employee": _extra_employee,
    "Item": _extra_item,
    "Item Group": _extra_item_group,
}


# -- The difference shown to the approver ----------------------------------------------------


def _diff(p):
    """Field by field: RMS now -> after approval. Only real differences on an
    update; every written field on a create. RMS-owned fields listed as kept."""
    spec, model = p.spec, p.spec.model
    for attr, new in p.values.items():
        if attr in ("company",):
            continue
        try:
            label = str(model._meta.get_field(attr).verbose_name).capitalize()
        except Exception:  # noqa: BLE001 -- a non-field value never reaches here, but stay safe
            label = attr
        new_text = _row_label(new) if hasattr(new, "_meta") else ("Yes" if new is True else "No" if new is False
                                                                  else _show(new))
        if p.obj is None:
            p.changes.append({"field": attr, "label": label, "now": "—", "new": new_text, "kept": False})
            continue
        old = getattr(p.obj, attr, None)
        same = (old == new) if not hasattr(new, "_meta") else (getattr(old, "pk", None) == new.pk)
        if not same:
            old_text = _row_label(old) if hasattr(old, "_meta") else ("Yes" if old is True else "No" if old is False
                                                                      else _show(old))
            p.changes.append({"field": attr, "label": label, "now": old_text, "new": new_text, "kept": False})
    for label in spec.owned:
        p.changes.append({"field": "", "label": label, "now": "kept as in RMS", "new": "", "kept": True})


def _finish(p, data, used):
    for key, value in data.items():
        if key not in used and key not in ("doctype",):
            p.extras.append({"label": key, "value": _show(value)})
    for key in p.spec.list_keys:
        value = _text(data.get(key))
        if value:
            p.summary.append(value)
    return p
