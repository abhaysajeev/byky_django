"""Every screen the software has.

`Module` and `Page` are developer data: they describe what exists, not who may
use it. Granting stays a separate, deliberate act (`sync_role_pages`), so a new
company never inherits access because a screen shipped.

One file rather than a data migration per module, so the whole list is readable
at once. `manage.py sync_pages` writes it, and is safe to re-run.

**A retired screen stays listed, marked retired.** Deleting the row would take
its RolePermission rows with it -- and those are the record of who could once
open it. It also keeps the fact visible here rather than buried in a migration.

Adding a screen: add a line, run `sync_pages`. The sidebar picks it up from the
role's permissions; nothing else to wire.
"""

CRUD = ["create", "read", "update", "delete"]
CRUD_PRINT = CRUD + ["print"]
CRUD_PRINT_APPROVE = CRUD_PRINT + ["approve"]

DASHBOARD_SVG = "M3 10.5 12 3l9 7.5"
DASHBOARD_SVG2 = "M5 9.8V20a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V9.8"
# A shield with a tick: who may open the dashboard (owner, 27 Nov 2026).
DASHBOARD_PRIVILEGES_SVG = "M12 3 4 6v6c0 5 3.4 8.7 8 9 4.6-.3 8-4 8-9V6l-8-3"
DASHBOARD_PRIVILEGES_SVG2 = "M9 12l2 2 4-4"
COMPANY_SVG = (
    "M4 21V4a1 1 0 0 1 1-1h9a1 1 0 0 1 1 1v17M15 9h4a1 1 0 0 1 1 1v11"
    "M3 21h18M8 7h3M8 11h3M8 15h3"
)
CREW_SVG = "M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8M4 21a8 8 0 0 1 16 0"
DEVICES_SVG = "M7 2h10a1 1 0 0 1 1 1v18a1 1 0 0 1-1 1H7a1 1 0 0 1-1-1V3a1 1 0 0 1 1-1M10.5 18h3"
SYSTEM_SVG = "M12 3 4 6v6c0 5 3.4 8.7 8 9 4.6-.3 8-4 8-9V6l-8-3M12 11a2 2 0 1 0 0-4 2 2 0 0 0 0 4M12 11v4"
# A packing box -- lid seam plus the front vertical seam, matching the other
# modules' two/three-stroke visual weight.
FLEET_SVG = "M12 3 4 7l8 4 8-4-8-4M4 7v10l8 4 8-4V7M12 11v10"
# A price tag -- the tag outline plus its hole.
FARE_SVG = "M3 12V4a1 1 0 0 1 1-1h8l9 9-9 9-9-9M7.5 7.5h.01"
# A document with lines -- the server's own logs.
LOGS_SVG = "M14 3H6a1 1 0 0 0-1 1v16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V8l-5-5M14 3v5h5M9 13h6M9 17h6"
# A person and an ID card -- the customer this module is built around,
# distinct from Crew's plain person glyph.
RENTAL_SVG = (
    "M9 12a3 3 0 1 0 0-6 3 3 0 0 0 0 6M3 20a6 6 0 0 1 10-4.5"
    "M14 14h7a1 1 0 0 1 1 1v5a1 1 0 0 1-1 1h-7a1 1 0 0 1-1-1v-5a1 1 0 0 1 1-1M16.5 18h2"
)
# A credit card -- the wireframe's own Discount Card icon, path unchanged.
DISCOUNT_SVG = "M3 6a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2zM3 10h18M7 15h4"
# A column chart on its baseline -- the client's web reports.
REPORTS_SVG = "M4 20h16M7 16v-5M12 16V6M17 16v-8"
# A coin with a rising arrow -- the staff incentive paid on a met target.
INCENTIVES_SVG = "M9 21a6 6 0 1 0 0-12 6 6 0 0 0 0 12M9 13v4M15 3h6v6M21 3l-7 7"
# An antenna mast with its signal arcs -- the RFID readers.
TRACKING_SVG = "M12 13a2 2 0 1 0 0-4 2 2 0 0 0 0 4M12 13v8M8.5 7.5a5 5 0 0 0 0 7M15.5 7.5a5 5 0 0 1 0 7M5.5 4.5a9 9 0 0 0 0 13M18.5 4.5a9 9 0 0 1 0 13"
# A target: three rings and the centre -- station targets.
TARGETS_SVG = "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18M12 17a5 5 0 1 0 0-10 5 5 0 0 0 0 10M12 13a1 1 0 1 0 0-2 1 1 0 0 0 0 2"

# Two arrows passing each other -- the ERPNext integration (apps/integrations).
ERPNEXT_SVG = "M4 8h13M13 4l4 4-4 4M20 16H7M11 12l-4 4 4 4"

# code, name, menu header (blank = no divider), sort order, is_flat, svg, svg2
MODULES = [
    ("general", "General", "", 0, True, "", ""),
    ("company", "Company", "Operations", 10, False, COMPANY_SVG, ""),
    ("crew", "Crew", "Operations", 20, False, CREW_SVG, ""),
    ("devices", "Devices", "Operations", 30, False, DEVICES_SVG, ""),
    ("fleet", "Inventory", "Operations", 40, False, FLEET_SVG, ""),
    ("fare", "Fare & Packages", "Operations", 50, False, FARE_SVG, ""),
    ("rental", "Rental", "Operations", 60, False, RENTAL_SVG, ""),
    ("discount", "Discount Card", "Operations", 65, False, DISCOUNT_SVG, ""),
    ("tracking", "Tracking", "Operations", 68, False, TRACKING_SVG, ""),
    ("targets", "Targets", "Operations", 69, False, TARGETS_SVG, ""),
    ("incentives", "Incentives", "Operations", 70, False, INCENTIVES_SVG, ""),
    ("reports", "Reports", "Operations", 72, False, REPORTS_SVG, ""),
    ("integrations", "ERPNext", "System", 80, False, ERPNEXT_SVG, ""),
    ("system", "Users & Roles", "System", 90, False, SYSTEM_SVG, ""),
    ("monitoring", "Logs", "System", 95, False, LOGS_SVG, ""),
]

# A page carries its own icon only when its module is flat, i.e. it draws as a
# top-level sidebar link rather than inside a group.
PAGE_ICONS = {
    "general.dashboard": (DASHBOARD_SVG, DASHBOARD_SVG2),
    "general.privileges": (DASHBOARD_PRIVILEGES_SVG, DASHBOARD_PRIVILEGES_SVG2),
}

# code, module, name, url name, actions, sort order, retired
PAGES = [
    ("general.dashboard", "general", "Dashboard", "dashboard", ["read"], 0, False),
    # Which roles may open the dashboard (owner, 27 Nov 2026).
    ("general.privileges", "general", "Dashboard Privileges", "dashboard-privileges", ["read", "update"], 1,
     False),

    ("company.country_state", "company", "Country & State", "company-country-state-list", CRUD_PRINT, 1, False),
    ("company.company", "company", "Company", "company-company-list", CRUD_PRINT_APPROVE, 2, False),
    ("company.location", "company", "Location", "company-location-list", CRUD_PRINT, 3, False),
    ("company.department", "company", "Department", "company-department-list", CRUD_PRINT, 4, False),
    ("company.branch", "company", "Branch", "company-branch-list", CRUD_PRINT_APPROVE, 5, False),
    ("company.branch_working_time", "company", "Branch Working Time",
     "company-branch-working-time-edit", ["create", "read", "update"], 6, False),
    # Report day start and money per country (owner, 3 Nov 2026 -- CR1).
    ("company.configurations", "company", "Configurations", "company-configurations", ["read", "update"], 7, False),
    ("company.privileges", "company", "Privileges", "company-privileges", ["read", "update"], 9, False),
    # Retired: both edited data that already lives on Branch.
    ("company.branch_address", "company", "Station Address Mapping", "", CRUD, 90, True),
    ("company.branch_department", "company", "Branch Department Mapping", "", CRUD, 91, True),

    ("crew.employee", "crew", "Employee", "crew-employee-list", CRUD_PRINT, 1, False),
    ("crew.designation", "crew", "Designation", "crew-designation-list", CRUD_PRINT, 2, False),
    ("crew.employee_address", "crew", "Employee Address", "crew-address-list", CRUD, 3, False),
    ("crew.block_unblock", "crew", "Block / Unblock", "crew-block-unblock", ["read", "update"], 4, False),
    ("crew.attendance", "crew", "Attendance", "crew-attendance-list", ["read", "print"], 5, False),
    # No "delete": a day is edited by re-saving its week, never removed --
    # the plan a week held is worth keeping even once it is in the past.
    ("crew.duty_roster", "crew", "Duty Roster", "crew-duty-roster-list",
     ["create", "read", "update"], 6, False),
    ("crew.leave_type", "crew", "Leave Type", "crew-leave-type-list", CRUD, 7, False),
    # approve = approve or reject a leave request (as in the manager app).
    ("crew.leave_request", "crew", "Leave Requests", "crew-leave-request-list", ["read", "approve"], 8, False),
    ("crew.privileges", "crew", "Privileges", "crew-privileges", ["read", "update"], 9, False),

    # Approval has no "create": a device joins the queue by registering itself,
    # and an admin who could create one by hand could invent a station's
    # identity. No "delete" either -- a device is retired, never deleted.
    ("devices.device_approval", "devices", "Device Approval", "devices-device-approval",
     ["read", "update", "approve", "print"], 1, False),
    ("devices.device_mapping", "devices", "Device Mapping", "devices-device-mapping",
     CRUD_PRINT, 2, False),
    # No "delete" on releases: a build is withdrawn, and its rows stay as the
    # record of what each branch ran. Mapping rows are switched off, never
    # deleted, for the same reason.
    ("devices.app_release", "devices", "App Releases", "devices-app-release",
     ["create", "read", "update", "print"], 3, False),
    ("devices.app_release_mapping", "devices", "App Mapping", "devices-app-mapping",
     ["create", "read", "update"], 4, False),
    # No "delete": settings are deactivated, never removed -- bill_continuity
    # copied the prefix, and receipts printed under it are still out there.
    ("devices.device_settings", "devices", "Device Settings", "devices-device-settings",
     ["create", "read", "update", "print"], 5, False),
    # Per-device settings at a multi-device branch -- For Rent / For Receive
    # (owner, 5 Nov 2026). Rows are never created or deleted here.
    ("devices.branch_device_config", "devices", "Branch-Device Config", "devices-branch-device-config",
     ["read", "update"], 6, False),
    ("devices.privileges", "devices", "Privileges", "devices-privileges", ["read", "update"], 9, False),

    ("fleet.brand", "fleet", "Brand", "fleet-brand-list", CRUD_PRINT, 1, False),
    ("fleet.category", "fleet", "Category", "fleet-category-list", CRUD_PRINT, 2, False),
    ("fleet.vehicle_type", "fleet", "Vehicle Type", "fleet-vehicle-type-list", CRUD_PRINT, 3, False),
    ("fleet.uom", "fleet", "UOM", "fleet-uom-list", CRUD_PRINT, 4, False),
    ("fleet.asset_type", "fleet", "Asset Type", "fleet-asset-type-list", CRUD_PRINT, 5, False),
    ("fleet.asset", "fleet", "Asset", "fleet-asset-list", CRUD_PRINT, 6, False),
    ("fleet.vehicle", "fleet", "Vehicle", "fleet-vehicle-list", CRUD_PRINT, 7, False),
    # approve = approve or reject a report (web and manager app); update = back in service.
    ("fleet.service_request", "fleet", "Service & Maintenance", "fleet-service-request-list",
     ["read", "approve", "update"], 8, False),
    # Inventory Transfer (owner, 30 Nov 2026): create = raise, cancel and confirm.
    ("fleet.inventory_transfer", "fleet", "Inventory Transfer", "fleet-transfer-list", ["read", "create"], 8, False),
    # What can be wrong -- the list the tablet offers when reporting.
    ("fleet.issue_type", "fleet", "Issue Type", "fleet-issue-type-list", CRUD_PRINT, 5, False),
    # Inspections from the tablet, with photos: view only.
    ("fleet.asset_check", "fleet", "Asset Checks", "fleet-asset-check-list", ["read"], 8, False),
    ("fleet.privileges", "fleet", "Privileges", "fleet-privileges", ["read", "update"], 9, False),

    ("fare.fare", "fare", "Fares", "fare-fare-list", CRUD_PRINT, 1, False),
    ("fare.package", "fare", "Packages", "fare-package-list", CRUD_PRINT, 2, False),
    ("fare.privileges", "fare", "Privileges", "fare-privileges", ["read", "update"], 9, False),

    # The day's orders, updating themselves (websocket) -- legacy Live Monitoring.
    ("rental.live", "rental", "Live Monitoring", "rental-live", ["read"], 0, False),
    ("rental.order", "rental", "Orders", "rental-order-list", ["read"], 0, False),
    # Free test rides from the tablets: view only.
    ("rental.test_ride", "rental", "Test Rides", "rental-test-ride-list", ["read"], 1, False),
    ("rental.invoice", "rental", "Invoices", "rental-invoice-list", ["read", "print"], 1, False),
    # create = issue directly on the web; approve = approve or reject a tablet's request.
    ("rental.credit_note", "rental", "Credit Notes", "rental-credit-note-list",
     ["create", "read", "print", "approve"], 2, False),
    # approve = approve, reject or revoke an operator's request (web and manager app).
    ("rental.request", "rental", "Requests", "rental-request-list", ["read", "approve"], 2, False),
    ("rental.customer", "rental", "Customer", "rental-customer-list", CRUD_PRINT, 2, False),
    # Who is blocked now and every block / unblock (owner, 3 Nov 2026); Block
    # and Unblock themselves need Customer's Update.
    ("rental.blocked_customer", "rental", "Blocked Customers", "rental-blocked-customer-list",
     ["read", "print"], 2, False),
    # Photos with remarks from the tablet: view, and delete. Listed under
    # Rental since 22 Nov 2026 (client); the code keeps "fleet." so every
    # role's grant carries over.
    ("fleet.image_share", "rental", "Image Sharing", "fleet-image-share-list", ["read", "delete"], 2, False),
    # Owner, 26 Nov 2026: Delete is Cancel (entries are never deleted), Approve is Resolve.
    ("rental.suspense", "rental", "Suspense Entries", "rental-suspense-list",
     ["create", "read", "update", "delete", "approve"], 2, False),
    ("rental.payment_mode", "rental", "Payment Mode", "rental-payment-mode-list", CRUD_PRINT, 3, False),
    ("rental.privileges", "rental", "Privileges", "rental-privileges", ["read", "update"], 9, False),
    ("discount.card_type", "discount", "Card Type", "discount-card-type-list", CRUD_PRINT, 1, False),
    ("discount.card_grade", "discount", "Card Grade", "discount-card-grade-list", CRUD_PRINT, 2, False),
    ("discount.card_discount", "discount", "Card Discount", "discount-card-discount-list", CRUD_PRINT, 3, False),
    ("discount.approval", "discount", "Card Discount Approval", "discount-approval-list",
     ["read", "approve", "print"], 4, False),
    ("discount.redemption", "discount", "Redemption History", "discount-redemption-list", ["read", "print"], 5, False),
    ("discount.privileges", "discount", "Privileges", "discount-privileges", ["read", "update"], 9, False),

    # Antenna Tracking (design/07-tracking.md). Read on Missing & Alerts is also
    # what shows a user the navbar bell (section 7.1).
    ("tracking.status", "tracking", "Status Tracking", "tracking-status", ["read"], 1, False),
    # update = acknowledge an alert.
    ("tracking.alerts", "tracking", "Missing & Alerts", "tracking-alerts", ["read", "update"], 2, False),
    # approve = approve or block a reader; create = add one in advance by its id.
    ("tracking.readers", "tracking", "Reader CPU Approval", "tracking-readers", ["create", "read", "update", "approve"], 3, False),
    # update = run a calibration; approve = approve its limits.
    ("tracking.antennas", "tracking", "Antennas & Calibration", "tracking-antennas",
     ["read", "update", "approve"], 4, False),
    ("tracking.raw", "tracking", "Raw Readings", "tracking-raw", ["read"], 5, False),
    ("tracking.settings", "tracking", "Tracking Settings", "tracking-settings", ["read", "update"], 6, False),
    ("tracking.privileges", "tracking", "Privileges", "tracking-privileges", ["read", "update"], 9, False),

    # Station targets (design/08-targets.md §6, design/11-target-profiles.md §6). A station's
    # page and a target's detail open from Overview and share its read right; making,
    # editing and removing profiles, and editing one period, need Target Profiles.
    ("targets.overview", "targets", "Overview", "targets-overview", ["read"], 1, False),
    ("targets.daily", "targets", "Daily Progress", "targets-daily", ["read"], 2, False),
    ("targets.profiles", "targets", "Target Profiles", "targets-profiles", ["create", "read", "update", "delete"], 3,
     False),
    # Which branches a profile covers, and each one's amount (owner, 20 Nov 2026: its own page).
    ("targets.mapping", "targets", "Target Branch Mapping", "targets-mapping", ["read", "update"], 4, False),
    # Replaced by Target Profiles (20 Nov 2026); its link redirects there.
    ("targets.manage", "targets", "Set Targets", "targets-manage", ["create", "read", "update", "delete"], 3, True),
    ("targets.privileges", "targets", "Privileges", "targets-privileges", ["read", "update"], 9, False),

    # Staff incentives on a met sales target (design/09-incentives.md section 8).
    # Calculate: create = calculate / recalculate a draft, approve = make it final,
    # print = Excel. A run opens from Calculate and uses its read right.
    ("incentives.calculate", "incentives", "Calculate", "incentives-calculate",
     ["create", "read", "approve", "print"], 1, False),
    ("incentives.employees", "incentives", "By Employee", "incentives-employees", ["read", "print"], 2, False),
    ("incentives.schemes", "incentives", "Schemes", "incentives-schemes", CRUD, 3, False),
    ("incentives.privileges", "incentives", "Privileges", "incentives-privileges", ["read", "update"], 9, False),

    # The client's web reports (apps/reports): read to see, print to export to Excel.
    ("reports.rent_summary", "reports", "Rent Summary", "reports-rent-summary", ["read", "print"], 1, False),
    ("reports.consolidated", "reports", "Consolidated", "reports-consolidated", ["read", "print"], 2, False),
    ("reports.rent_details", "reports", "Rent Details", "reports-rent-details", ["read", "print"], 3, False),
    ("reports.replacement_details", "reports", "Replacement Details", "reports-replacement-details",
     ["read", "print"], 4, False),
    ("reports.card_discount_details", "reports", "Card Discount Details", "reports-card-discount-details",
     ["read", "print"], 5, False),
    # The regular, manager-approved discount (client, 14 Dec 2026).
    ("reports.discount_details", "reports", "Discount Details", "reports-discount-details",
     ["read", "print"], 6, False),
    ("reports.credit_note_details", "reports", "Credit Note Details", "reports-credit-note-details",
     ["read", "print"], 7, False),
    ("reports.customer_wise_rent", "reports", "Customer Wise Rent", "reports-customer-wise-rent",
     ["read", "print"], 8, False),
    # Sidebar name shortened to fit; the page and its export keep the client's full title.
    ("reports.customer_wise_card", "reports", "Customer Discount Cards", "reports-customer-wise-card",
     ["read", "print"], 9, False),
    ("reports.vehicle_details", "reports", "Vehicle Details", "reports-vehicle-details", ["read", "print"], 10, False),
    ("reports.asset_details", "reports", "Asset Details", "reports-asset-details", ["read", "print"], 11, False),
    # Settled bills a system administrator cancelled (owner, 6 Nov 2026): the one
    # place their money is shown -- it counts nowhere else.
    ("reports.cancelled_invoices", "reports", "Cancelled Invoices", "reports-cancelled-invoices",
     ["read", "print"], 12, False),
    # Orders cancelled before settle, and rides given free (client, 14 Dec 2026).
    ("reports.cancelled_orders", "reports", "Cancelled Orders", "reports-cancelled-orders",
     ["read", "print"], 13, False),
    ("reports.complimentary_orders", "reports", "Complimentary Orders", "reports-complimentary-orders",
     ["read", "print"], 14, False),
    # Which roles see which reports (owner, 3 Nov 2026: company admins use custom roles).
    ("reports.privileges", "reports", "Privileges", "reports-privileges", ["read", "update"], 99, False),

    ("system.role", "system", "Roles", "portal-role-list", CRUD, 1, False),
    ("system.user", "system", "Users", "portal-user-list", CRUD, 2, False),
    # What ERPNext has sent (design/10-erpnext-integration.md §17): read now;
    # approve is registered ahead of step 2, which writes approved records.
    ("integrations.erpnext_inbox", "integrations", "ERPNext Inbox", "integrations-erpnext-inbox",
     ["read", "approve"], 1, False),
    ("integrations.privileges", "integrations", "Privileges", "integrations-privileges", ["read", "update"], 9, False),

    # Which roles may manage roles and users (owner, 3 Nov 2026).
    ("system.privileges", "system", "Privileges", "system-privileges", ["read", "update"], 9, False),

    # Read only: logs are written by the server, never by a person.
    ("monitoring.request_log", "monitoring", "Device Requests", "monitoring-request-list", ["read"], 1, False),
    ("monitoring.error_log", "monitoring", "Error Logs", "monitoring-error-list", ["read"], 2, False),
    # Parked tablet calls: read, and update = Replay / Dismiss (apps/sync) --
    # update is honoured for system admins only.
    ("monitoring.sync_issues", "monitoring", "Sync Issues", "sync-issue-list", ["read", "update"], 3, False),
]

# Screens only a system-scope user may open: a company user is refused whatever
# their role ticks, and never sees them in the sidebar (services.has_permission).
# Sync Issues left this list on 1 Nov 2026: a company user with its Read tick
# sees their own company's parked calls; Replay and Dismiss stay with system
# admins (apps/sync/views.may_act).
SYSTEM_ONLY = {
    "monitoring.request_log",
    "monitoring.error_log",
    # Every read a reader sent: for troubleshooting only (owner, 9 Nov 2026).
    "tracking.raw",
}

# A page listed inside another page: left out of the sidebar for anyone who
# can open that other page (it still grants its own actions). Card-discount
# requests are listed in Requests (owner, 3 Nov 2026); a card-only approver
# keeps the Card Discount Approval entry, which now opens Requests.
MENU_FOLDED_INTO = {"discount.approval": "rental.request"}

# page code -> the URL name its sidebar entry links to.
MENU_URL = {row[0]: row[3] for row in PAGES}
