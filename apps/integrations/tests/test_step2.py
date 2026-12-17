"""Step 2 (owner, 30 Nov 2026): ERPNext records reach RMS tables only on
Approve, exactly as the preview showed (design/10-erpnext-integration.md §20)."""

import datetime
import json
import uuid
from decimal import Decimal

import pytest

from apps.company.models import Branch, BranchType, Company, Country, Department, Location, State
from apps.crew.models import Designation, Employee
from apps.fleet.models import UOM, Brand, Category, Vehicle, VehicleType
from apps.integrations import pipeline, services
from apps.integrations.erpnext import SLUGS
from apps.integrations.models import ErpnextLink, ErpnextMessage, MessageStatus
from core.models import User

SLUG_OF = {doctype: slug for slug, doctype in SLUGS.items()}
T0 = datetime.datetime(2026, 11, 30, 10, 0, 0)


@pytest.fixture
def world(db):
    uae = Country.objects.create(short_code="AE", name="United Arab Emirates")
    dubai = State.objects.create(country=uae, short_code="DXB", name="Dubai")
    byky = Company.objects.create(short_code="BYKY", name="BYKY", country=uae, state=dubai,
                                  phone_number="+9710000000", email="ops@byky.test")
    zabeel = Location.objects.create(country=uae, state=dubai, short_code="ZBL", name="Zabeel")
    nos = UOM.objects.create(company=byky, uom_code="NOS", uom_name="Nos")
    approver = User.objects.create_user("approver", "Byky#2026", display_name="Approver", company=byky)
    return {"uae": uae, "dubai": dubai, "company": byky, "zabeel": zabeel, "nos": nos, "user": approver}


def msg(doctype, name, data=None, *, action="create", minutes=0, prepare=True):
    """A message as ERPNext sends it, received and (by default) prepared."""
    body = {"event_id": str(uuid.uuid4()), "doctype": doctype, "name": name, "action": action,
            "modified": (T0 + datetime.timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S.%f"),
            "sent_at": "2026-11-30 10:00:01", "company": "BYKY", "data": {"name": name, **(data or {})}}
    message, _ = services.receive(SLUG_OF[doctype], json.dumps(body).encode(), token=None, source_ip="10.0.0.1",
                                  user_agent="byky_app")
    return pipeline.prepare(message.pk) if prepare else message


def fresh(message):
    return ErpnextMessage.objects.get(pk=message.pk)


# -- Prepare ------------------------------------------------------------------------------


def test_a_new_record_waits_as_pending_with_what_would_be_written(world):
    m = msg("Brand", "BERG", {"brand": "Berg Toys", "description": "Karts"})
    assert m.status == MessageStatus.PENDING
    assert m.mapped["action"] == "create" and m.mapped["title"] == "Brand · BERG — Berg Toys"
    assert {(c["label"], c["new"]) for c in m.changes if not c["kept"]} >= {("Brand code", "BERG"),
                                                                            ("Brand name", "Berg Toys")}
    assert not Brand.objects.exists()                       # nothing written before Approve


def test_approve_writes_exactly_the_preview_and_links_the_record(world):
    m = msg("Brand", "BERG", {"brand": "Berg Toys"})
    done = pipeline.approve(m.pk, world["user"])
    brand = Brand.objects.get()
    assert (done.status, brand.brand_code, brand.brand_name, brand.company) == (
        MessageStatus.APPROVED, "BERG", "Berg Toys", world["company"])
    assert (done.decided_by, done.applied_pk) == (world["user"], str(brand.pk))
    link = ErpnextLink.objects.get(doctype="Brand", erp_name="BERG")
    assert link.object_id == str(brand.pk) and link.last_modified_at is not None


def test_an_update_shows_only_what_differs_and_keeps_rms_fields(world):
    branch = Branch.objects.create(company=world["company"], location=world["zabeel"], short_code="ZP1",
                                   name="Zabeel 1", branch_type=BranchType.STATION, is_multi_device=True)
    m = msg("Branch", "ZP1", {"branch": "ZABEEL PARK 1", "branch_code": "ZP1", "branch_type": "Station",
                              "state": "Dubai"}, action="update")
    assert m.status == MessageStatus.PENDING and m.mapped["action"] == "update"
    changed = [c for c in m.changes if not c["kept"]]
    assert changed == [{"field": "name", "label": "Branch name", "now": "Zabeel 1", "new": "ZABEEL PARK 1",
                        "kept": False}]
    assert any(c["kept"] and c["label"] == "Multi-device" for c in m.changes)
    pipeline.approve(m.pk, world["user"])
    branch.refresh_from_db()
    assert (branch.name, branch.is_multi_device, branch.location) == ("ZABEEL PARK 1", True, world["zabeel"])


def test_an_older_message_is_stale_once_a_newer_one_is_applied(world):
    pipeline.approve(msg("Brand", "BERG", {"brand": "Berg 2"}, minutes=5).pk, world["user"])
    old = msg("Brand", "BERG", {"brand": "Berg 1"}, minutes=1, action="update")
    assert old.status == MessageStatus.STALE
    assert Brand.objects.get().brand_name == "Berg 2"


def test_a_newer_undecided_message_supersedes_the_older(world):
    first = msg("Brand", "BERG", {"brand": "Berg 1"}, minutes=1)
    second = msg("Brand", "BERG", {"brand": "Berg 2"}, minutes=2)
    assert fresh(first).status == MessageStatus.SUPERSEDED and fresh(first).superseded_by_id == second.pk
    late_old = msg("Brand", "BERG", {"brand": "Berg 0"}, minutes=0)   # arrives last, but older
    assert late_old.status == MessageStatus.SUPERSEDED and late_old.superseded_by_id == second.pk


def test_a_child_waits_for_its_parent_and_is_released_on_approval(world, django_capture_on_commit_callbacks):
    group = msg("Item Group", "KARTS", {"item_group_name": "Karts", "code": "KRT"})
    brand = msg("Brand", "BERG", {"brand": "Berg"})
    item = msg("Item", "BERG-X", {"item_code": "BERG-X", "item_name": "Berg X", "item_group": "KARTS",
                                  "brand": "BERG", "has_serial_no": 1, "stock_uom": "Nos"})
    assert item.status == MessageStatus.WAITING and item.waiting_on in ("Item Group: KARTS", "Brand: BERG")
    with django_capture_on_commit_callbacks(execute=True):
        pipeline.approve(group.pk, world["user"])
    with django_capture_on_commit_callbacks(execute=True):
        pipeline.approve(brand.pk, world["user"])
    item = fresh(item)
    assert item.status == MessageStatus.PENDING
    pipeline.approve(item.pk, world["user"])
    vt = VehicleType.objects.get()
    assert (vt.vehicle_type_code, vt.category.category_code, vt.brand.brand_code) == ("BERG-X", "KRT", "BERG")


def test_a_missing_parent_is_a_problem(world):
    m = msg("State", "Sharjah", {"state_name": "Sharjah", "state_code": "SHJ", "country": "Narnia"})
    assert m.status == MessageStatus.PROBLEM
    assert any("Narnia" in p for p in m.problems)


def test_records_rms_does_not_take_yet_are_problems_not_writes(world):
    for doctype in ("Branch Type", "Event Location", "Asset"):
        m = msg(doctype, f"X-{doctype}", {})
        assert m.status == MessageStatus.PROBLEM and m.mapped.get("not_applied")


def test_a_group_record_is_not_applied(world):
    m = msg("Item Group", "All Item Groups", {"item_group_name": "All", "is_group": 1})
    assert m.status == MessageStatus.PROBLEM and m.mapped["action"] == "skip"


# -- Fill-ins -----------------------------------------------------------------------------


def test_a_new_branch_takes_the_only_location_in_its_state_and_links_its_warehouse(world):
    m = msg("Branch", "CP1", {"branch": "CREEK PARK 1", "branch_code": "CP1", "branch_type": "Station",
                              "state": "Dubai", "warehouse": "Creek Park 1 - BYKY"})
    assert m.status == MessageStatus.PENDING and not m.mapped["needs_input"]
    assert m.mapped["fills"][0]["value"] == str(world["zabeel"].pk)
    pipeline.approve(m.pk, world["user"])
    branch = Branch.objects.get(short_code="CP1")
    assert branch.location == world["zabeel"]
    assert ErpnextLink.objects.get(doctype="Warehouse", erp_name="Creek Park 1 - BYKY").object_id == str(branch.pk)


def test_approval_waits_for_a_needed_fill_in(world):
    Location.objects.create(country=world["uae"], state=world["dubai"], short_code="JBR", name="JBR")
    m = msg("Branch", "CP2", {"branch": "CREEK PARK 2", "branch_code": "CP2", "state": "Dubai"})
    assert m.mapped["needs_input"]
    with pytest.raises(pipeline.Refused, match="Location"):
        pipeline.approve(m.pk, world["user"])
    pipeline.approve(m.pk, world["user"], filled={"location": world["zabeel"].pk})
    assert Branch.objects.get(short_code="CP2").location == world["zabeel"]


def test_a_code_too_long_for_rms_is_asked_for(world):
    m = msg("Department", "Customer Operations - BYKY", {"department_name": "Customer Operations"})
    assert m.mapped["needs_input"] and m.mapped["fills"][0]["name"] == "code"
    pipeline.approve(m.pk, world["user"], filled={"code": "COPS"})
    assert Department.objects.get().short_code == "COPS"
    assert ErpnextLink.objects.filter(doctype="Department", erp_name="Customer Operations - BYKY").exists()


def test_a_new_vehicle_starts_at_its_warehouse_branch(world):
    branch = Branch.objects.create(company=world["company"], location=world["zabeel"], short_code="ZP1",
                                   name="Zabeel 1")
    ErpnextLink.objects.create(doctype="Warehouse", erp_name="Zabeel 1 - BYKY", model="company.Branch",
                               object_id=str(branch.pk))
    category = Category.objects.create(company=world["company"], category_code="KRT", category_name="Karts")
    brand = Brand.objects.create(company=world["company"], brand_code="BERG", brand_name="Berg")
    VehicleType.objects.create(company=world["company"], category=category, brand=brand,
                               vehicle_type_code="BERG-X", vehicle_type_name="Berg X")
    m = msg("Serial No", "MO900", {"serial_no": "MO900", "item_code": "BERG-X", "item_name": "Berg X",
                                   "warehouse": "Zabeel 1 - BYKY", "status": "Active", "rfid_epc": "E200001"})
    assert m.status == MessageStatus.PENDING and not m.mapped["needs_input"]     # the only UOM is suggested
    pipeline.approve(m.pk, world["user"])
    vehicle = Vehicle.objects.get()
    assert (vehicle.vehicle_code, vehicle.current_branch, vehicle.uom, vehicle.rfid_epc) == (
        "MO900", branch, world["nos"], "E200001")


# -- Deactivate ---------------------------------------------------------------------------


def test_deactivate_turns_the_row_inactive_never_deletes(world):
    brand = Brand.objects.create(company=world["company"], brand_code="BERG", brand_name="Berg")
    m = msg("Brand", "BERG", {"brand": "Berg", "disabled": 1}, action="deactivate")
    pipeline.approve(m.pk, world["user"])
    brand.refresh_from_db()
    assert brand.is_active is False and Brand.objects.count() == 1


def test_an_employee_punched_in_is_not_deactivated(world):
    from apps.crew.models import Attendance, AttendanceSource, PunchType
    from core.ids import uuid7

    designation = Designation.objects.create(company=world["company"], code="OP", title="Operator")
    employee = Employee.objects.create(company=world["company"], employee_code="BYKY113", first_name="Ismail",
                                       designation=designation)
    Attendance(id=uuid7(), source=AttendanceSource.SELF, punch_type=PunchType.PUNCH_IN, employee=employee,
               employee_code="BYKY113", employee_name="Ismail", rms_installation_id="phone-1",
               rms_scan_time=T0.replace(tzinfo=datetime.UTC)).save(force_insert=True)
    m = msg("Employee", "BYKY113", {"status": "Left"}, action="deactivate")
    assert m.status == MessageStatus.PROBLEM and any("punched in" in p for p in m.problems)


# -- Employees ----------------------------------------------------------------------------


def test_an_employee_is_created_with_a_designation_posting(world):
    pipeline.approve(msg("Designation", "OP", {"designation_name": "Operator"}).pk, world["user"])
    m = msg("Employee", "BYKY200", {"employee_name": "Jaib Babu", "designation": "OP", "status": "Active",
                                    "cell_number": "0501234567"})
    pipeline.approve(m.pk, world["user"])
    employee = Employee.objects.get()
    assert (employee.first_name, employee.last_name, employee.mobile, employee.designation.code) == (
        "Jaib", "Babu", "0501234567", "OP")
    assert employee.postings.filter(to_date__isnull=True, designation__code="OP").exists()


# -- Safety -------------------------------------------------------------------------------


def test_approval_refuses_when_rms_changed_since_the_preview(world):
    Brand.objects.create(company=world["company"], brand_code="BERG", brand_name="Berg")
    m = msg("Brand", "BERG", {"brand": "Berg Toys"}, action="update")
    Brand.objects.filter(brand_code="BERG").update(brand_name="Changed by hand")
    with pytest.raises(pipeline.Refused, match="changed in RMS"):
        pipeline.approve(m.pk, world["user"])
    assert Brand.objects.get().brand_name == "Changed by hand"
    pipeline.approve(m.pk, world["user"])                    # reviewed again: now it goes through
    assert Brand.objects.get().brand_name == "Berg Toys"


def test_a_failed_write_leaves_nothing_and_can_be_retried(world):
    Department.objects.create(company=world["company"], short_code="OPS", name="Operations")
    m = msg("Department", "OPS2", {"department_name": "Operations"})      # name already taken in RMS
    done = pipeline.approve(m.pk, world["user"])
    assert done.status == MessageStatus.FAILED and "already exists" in done.error
    assert Department.objects.count() == 1
    Department.objects.update(name="Old Operations")
    assert pipeline.retry(m.pk).status == MessageStatus.PENDING
    assert pipeline.approve(m.pk, world["user"]).status == MessageStatus.APPROVED


def test_reject_needs_a_reason_and_writes_nothing(world):
    m = msg("Brand", "BERG", {"brand": "Berg"})
    with pytest.raises(pipeline.Refused):
        pipeline.reject(m.pk, world["user"], "")
    done = pipeline.reject(m.pk, world["user"], "Test data")
    assert done.status == MessageStatus.REJECTED and not Brand.objects.exists()
    with pytest.raises(pipeline.Refused):
        pipeline.approve(m.pk, world["user"])


def test_bulk_approve_applies_parents_first(world, django_capture_on_commit_callbacks):
    item = msg("Item", "BERG-X", {"item_code": "BERG-X", "item_name": "Berg X", "item_group": "KARTS",
                                  "brand": "BERG", "has_serial_no": 1})
    group = msg("Item Group", "KARTS", {"item_group_name": "Karts", "code": "KRT"})
    brand = msg("Brand", "BERG", {"brand": "Berg"})
    with django_capture_on_commit_callbacks(execute=True):
        first = pipeline.bulk_approve([item.pk, group.pk, brand.pk], world["user"])
    assert set(first["approved"]) == {group.pk, brand.pk}           # the item was still waiting
    assert fresh(item).status == MessageStatus.PENDING              # released by its parents
    second = pipeline.bulk_approve([item.pk], world["user"])
    assert second["approved"] == [item.pk] and VehicleType.objects.count() == 1


def test_a_faulty_envelope_stays_a_problem(world):
    message, _ = services.receive("brand", b'{"doctype": "Brand"}', token=None, source_ip=None, user_agent="")
    assert pipeline.prepare(message.pk).status == MessageStatus.PROBLEM


def test_modified_is_read_in_erpnext_time_zone(settings):
    settings.ERPNEXT_TIMEZONE = "Asia/Dubai"
    moment = pipeline.parse_modified("2026-11-30 10:00:00.000001")
    assert moment.utcoffset() == datetime.timedelta(hours=4) and moment.hour == 10
    assert pipeline.parse_modified("nonsense") is None
    assert Decimal  # noqa: B018 -- imported for symmetry with the other tests
