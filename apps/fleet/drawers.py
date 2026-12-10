"""Drawer specs for the fleet module's screens."""

BRAND = {
    "drawer_id": "drawerBrand",
    "scr_name": "brand",
    "model": "fleet.Brand",
    "add_label": "Add Brand",
    "title_field": "brand_name",
    "sections": [
        {
            "title": "",
            "fields": [
                {
                    "id": "company",
                    "label": "Company",
                    "kind": "select",
                    "required": True,
                    "options_from": "companies_list",
                    "option_key": "name",
                    "system_only": True,
                },
                {
                    "id": "brand_code",
                    "label": "Brand Code",
                    "kind": "text",
                    "required": True,
                },
                {
                    "id": "brand_name",
                    "label": "Brand Name",
                    "kind": "text",
                    "required": True,
                },
                {
                    "id": "description",
                    "label": "Description",
                    "kind": "textarea",
                    "required": False,
                },
                {
                    "id": "manufacturer",
                    "label": "Manufacturer",
                    "kind": "text",
                    "required": False,
                },
                {
                    "id": "website_link",
                    "label": "Website Link",
                    "kind": "text",
                    "required": False,
                    "placeholder": "https://",
                },
            ],
        }
    ],
}

CATEGORY = {
    "drawer_id": "drawerCategory",
    "scr_name": "category",
    "model": "fleet.Category",
    "add_label": "Add Category",
    "title_field": "category_name",
    "sections": [
        {
            "title": "",
            "fields": [
                {
                    "id": "company",
                    "label": "Company",
                    "kind": "select",
                    "required": True,
                    "options_from": "companies_list",
                    "option_key": "name",
                    "system_only": True,
                },
                {
                    "id": "category_code",
                    "label": "Category Code",
                    "kind": "text",
                    "required": True,
                },
                {
                    "id": "category_name",
                    "label": "Category Name",
                    "kind": "text",
                    "required": True,
                },
                {
                    "id": "description",
                    "label": "Description",
                    "kind": "textarea",
                    "required": False,
                },
            ],
        }
    ],
}

VEHICLE_TYPE = {
    "drawer_id": "drawerVehicleType",
    "scr_name": "vehicle_type",
    "model": "fleet.VehicleType",
    "add_label": "Add Vehicle Type",
    "title_field": "vehicle_type_name",
    "sections": [
        {
            "title": "",
            "fields": [
                {
                    "id": "company",
                    "label": "Company",
                    "kind": "select",
                    "required": True,
                    "options_from": "companies_list",
                    "option_key": "name",
                    "system_only": True,
                },
                {
                    "id": "category",
                    "label": "Category",
                    "kind": "select",
                    "required": True,
                    "options_from": "categories_list",
                    "option_key": "category_name",
                },
                {
                    "id": "brand",
                    "label": "Brand",
                    "kind": "select",
                    "required": True,
                    "options_from": "brands_list",
                    "option_key": "brand_name",
                },
                {
                    "id": "vehicle_type_code",
                    "label": "Vehicle Type Code",
                    "kind": "text",
                    "required": False,
                },
                {
                    "id": "vehicle_type_name",
                    "label": "Vehicle Type Name",
                    "kind": "text",
                    "required": True,
                },
                {
                    "id": "description",
                    "label": "Description",
                    "kind": "textarea",
                    "required": False,
                },
                {
                    "id": "tax_percentage",
                    "label": "Tax Percentage",
                    "kind": "number",
                    "required": False,
                },
                {
                    "id": "other_tax",
                    "label": "Other Tax",
                    "kind": "number",
                    "required": False,
                },
                {
                    "id": "is_direct_rent",
                    "label": "Direct Rent",
                    "kind": "checkbox",
                    "required": False,
                },
            ],
        }
    ],
}

UOM = {
    "drawer_id": "drawerUom",
    "scr_name": "uom",
    "model": "fleet.UOM",
    "add_label": "Add UOM",
    "title_field": "uom_name",
    "sections": [
        {
            "title": "",
            "fields": [
                {
                    "id": "company",
                    "label": "Company",
                    "kind": "select",
                    "required": True,
                    "options_from": "companies_list",
                    "option_key": "name",
                    "system_only": True,
                },
                {
                    "id": "uom_code",
                    "label": "UOM Code",
                    "kind": "text",
                    "required": True,
                },
                {
                    "id": "uom_name",
                    "label": "UOM Name",
                    "kind": "text",
                    "required": True,
                },
                {
                    "id": "description",
                    "label": "Description",
                    "kind": "textarea",
                    "required": False,
                },
            ],
        }
    ],
}

ASSET_TYPE = {
    "drawer_id": "drawerAssetType",
    "scr_name": "asset_type",
    "model": "fleet.AssetType",
    "add_label": "Add Asset Type",
    "title_field": "asset_type_name",
    "sections": [
        {
            "title": "",
            "fields": [
                {
                    "id": "company",
                    "label": "Company",
                    "kind": "select",
                    "required": True,
                    "options_from": "companies_list",
                    "option_key": "name",
                    "system_only": True,
                },
                {
                    "id": "asset_type_code",
                    "label": "Asset Type Code",
                    "kind": "text",
                    "required": False,
                },
                {
                    "id": "asset_type_name",
                    "label": "Asset Type",
                    "kind": "text",
                    "required": True,
                },
                {
                    "id": "description",
                    "label": "Description",
                    "kind": "textarea",
                    "required": False,
                },
            ],
        }
    ],
}

ISSUE_TYPE = {
    "drawer_id": "drawerIssueType",
    "scr_name": "issue_type",
    "model": "fleet.IssueType",
    "add_label": "Add Issue Type",
    "title_field": "name",
    "sections": [
        {
            "title": "",
            "fields": [
                {
                    "id": "company",
                    "label": "Company",
                    "kind": "select",
                    "required": True,
                    "options_from": "companies_list",
                    "option_key": "name",
                    "system_only": True,
                },
                {"id": "name", "label": "Issue Type", "kind": "text", "required": True},
                {"id": "code", "label": "Code", "kind": "text", "required": False},
                {
                    "id": "applies_to", "label": "Applies To", "kind": "select", "required": True,
                    "options_from": "issue_targets_list", "option_key": "name",
                },
                # Vehicle issue types only (owner, 29 Oct 2026): approved, the
                # vehicle is off rent until it is back in service.
                {
                    "id": "needs_warehouse_service", "label": "Needs Warehouse Service", "kind": "checkbox",
                    "required": False, "show_if": "applies_to:vehicle",
                },
                {"id": "description", "label": "Description", "kind": "textarea", "required": False},
            ],
        }
    ],
}

ASSET = {
    "drawer_id": "drawerAsset",
    "scr_name": "asset",
    "model": "fleet.Asset",
    "add_label": "Add Asset",
    "title_field": "asset_code",
    "sections": [
        {
            "title": "",
            "fields": [
                {
                    "id": "company",
                    "label": "Company",
                    "kind": "select",
                    "required": True,
                    "options_from": "companies_list",
                    "option_key": "name",
                    "system_only": True,
                },
                {
                    "id": "asset_code",
                    "label": "Asset Code",
                    "kind": "text",
                    "required": True,
                },
                {
                    "id": "asset_type",
                    "label": "Asset Type",
                    "kind": "select",
                    "required": True,
                    "options_from": "asset_types_list",
                    "option_key": "asset_type_name",
                },
                {
                    "id": "brand",
                    "label": "Brand",
                    "kind": "select",
                    "required": False,
                    "options_from": "brands_list",
                    "option_key": "brand_name",
                },
                {
                    "id": "serial_no",
                    "label": "Serial No",
                    "kind": "text",
                    "required": False,
                },
                {
                    "id": "manufacturer",
                    "label": "Manufacturer",
                    "kind": "text",
                    "required": False,
                },
                {
                    "id": "custodian",
                    "label": "Custodian",
                    "kind": "select",
                    "required": False,
                    "options_from": "employees_list",
                    "option_key": "name",
                },
                {
                    "id": "supplier",
                    "label": "Supplier",
                    "kind": "text",
                    "required": False,
                },
                {
                    "id": "purchase_invoice_no",
                    "label": "Purchase Invoice No",
                    "kind": "text",
                    "required": False,
                },
                {
                    "id": "description",
                    "label": "Description",
                    "kind": "textarea",
                    "required": False,
                },
                {
                    "id": "warranty_from_date",
                    "label": "Warranty From Date",
                    "kind": "date",
                    "required": False,
                },
                {
                    "id": "warranty_to_date",
                    "label": "Warranty To Date",
                    "kind": "date",
                    "required": False,
                },
                {
                    "id": "branch",
                    "label": "Branch",
                    "kind": "select",
                    "required": False,
                    "options_from": "branches_list",
                    "option_key": "name",
                },
            ],
        }
    ],
}

VEHICLE = {
    "drawer_id": "drawerVehicle",
    "scr_name": "vehicle",
    "model": "fleet.Vehicle",
    "add_label": "Add Vehicle",
    "title_field": "vehicle_code",
    "sections": [
        {
            "title": "",
            "fields": [
                {
                    "id": "company",
                    "label": "Company",
                    "kind": "select",
                    "required": True,
                    "options_from": "companies_list",
                    "option_key": "name",
                    "system_only": True,
                },
                {
                    # Issued by the database on save; shown, never typed.
                    "id": "identifier",
                    "label": "Vehicle Identifier",
                    "kind": "text",
                    "required": False,
                    "readonly": True,
                    "placeholder": "Assigned on save",
                },
                {
                    "id": "vehicle_code",
                    "label": "Vehicle Code",
                    "kind": "text",
                    "required": True,
                },
                {
                    "id": "vehicle_name",
                    "label": "Vehicle Name",
                    "kind": "text",
                    "required": True,
                },
                # Category and Brand only narrow the Vehicle Type list (owner,
                # 22 Nov 2026): a vehicle stores its type alone, and its
                # category and brand are the type's -- never saved here.
                {
                    "id": "category",
                    "label": "Category",
                    "kind": "select",
                    "required": False,
                    "filter_only": True,
                    "empty_label": "All categories",
                    "options_from": "vehicle_categories_list",
                    "option_key": "category_name",
                    "parents": [{"field": "company", "key": "company_id"}],
                },
                {
                    "id": "brand",
                    "label": "Brand",
                    "kind": "select",
                    "required": False,
                    "filter_only": True,
                    "empty_label": "All brands",
                    "options_from": "vehicle_brands_list",
                    "option_key": "brand_name",
                    "parents": [{"field": "company", "key": "company_id"},
                                {"field": "category", "key": "category_ids"}],
                },
                {
                    "id": "vehicle_type",
                    "label": "Vehicle Type",
                    "kind": "select",
                    "required": True,
                    "options_from": "vehicle_types_list",
                    "option_key": "vehicle_type_name",
                    "help": "Pick a category and brand to narrow the vehicle types.",
                    "parents": [{"field": "company", "key": "company_id"},
                                {"field": "category", "key": "category_id"},
                                {"field": "brand", "key": "brand_id"}],
                },
                {
                    "id": "uom",
                    "label": "UOM",
                    "kind": "select",
                    "required": True,
                    "options_from": "uoms_list",
                    "option_key": "uom_name",
                },
                {
                    "id": "rfid_epc",
                    "label": "RFID Tag EPC",
                    "kind": "text",
                    "required": False,
                },
                {
                    "id": "current_branch",
                    "label": "Current Branch",
                    "kind": "select",
                    "required": False,
                    "options_from": "branches_list",
                    "option_key": "name",
                },
                {
                    "id": "is_available",
                    "label": "Available",
                    "kind": "checkbox",
                    "required": False,
                    "checked": True,
                },
            ],
        }
    ],
}

# Inventory Transfer (owner, 30 Nov 2026; apps/fleet/transfers.py). The vehicle
# picker lists the From branch's active vehicles: byky-transfer.js reloads it
# (BykyMulti.setOptions) from fleet-transfer-vehicles when the branch changes.
TRANSFER = {
    "drawer_id": "drawerTransfer",
    "scr_name": "transfer",
    "model": "fleet.InventoryTransfer",
    "add_label": "Raise Transfer",
    "title_field": "transfer_no",
    "hide_active": True,
    "hide_save_new": True,                  # a transfer is raised once, then followed on its page
    "save_label": "Raise and send to ERPNext",
    "sections": [
        {
            "title": "Branches",
            "fields": [
                {"id": "from_branch", "label": "From branch", "kind": "select", "required": True,
                 "options_from": "transfer_branches_list", "option_key": "name", "width": 12},
                {"id": "to_branch", "label": "To branch", "kind": "select", "required": True,
                 "options_from": "transfer_branches_list", "option_key": "name", "width": 12},
            ],
        },
        {
            "title": "Vehicles",
            "fields": [
                {"id": "vehicles", "label": "Vehicles", "kind": "multiselect", "width": 12, "required": True,
                 "options_from": "transfer_no_vehicles", "placeholder": "Pick one or more vehicles",
                 "searchable": True, "search_label": "Search vehicle code or name",
                 "empty_text": "Pick the From branch to list its vehicles.",
                 "help": "Vehicles stay rentable until the transfer is confirmed. One out on rent then "
                         "moves when it is returned."},
                {"id": "remarks", "label": "Remarks", "kind": "textarea", "width": 12},
            ],
        },
    ],
}

# Raise warehouse service (owner, 10 Dec 2026; service_requests.raise_on_web):
# approved at once and sent to ERPNext. The Vehicle list is the station's free
# vehicles -- byky-service-request.js reloads it when the station changes.
SERVICE_REQUEST = {
    "drawer_id": "drawerServiceRequest",
    "scr_name": "service_request",
    "model": "fleet.ServiceRequest",
    "add_label": "Raise Warehouse Service",
    "title_field": "request_no",
    "hide_active": True,
    "hide_save_new": True,                  # raised once, then followed on its page
    "save_label": "Raise and send to ERPNext",
    "sections": [
        {
            "title": "Vehicle",
            "fields": [
                {"id": "branch", "label": "Station", "kind": "select", "required": True,
                 "options_from": "service_branches_list", "option_key": "name", "width": 12},
                {"id": "vehicle", "label": "Vehicle", "kind": "select", "required": True,
                 "options_from": "service_no_vehicles", "option_key": "name", "width": 12,
                 "help": "The station's vehicles with no open service request."},
            ],
        },
        {
            "title": "Issue",
            "fields": [
                {"id": "issue_type", "label": "Issue Type", "kind": "select", "required": True,
                 "options_from": "warehouse_issue_types", "option_key": "name", "width": 12,
                 "help": "Issue types ticked Needs Warehouse Service (Inventory → Issue Types)."},
                {"id": "issue", "label": "Issue", "kind": "textarea", "required": True, "width": 12},
            ],
        },
    ],
}

SPECS = {
    "drawer_transfer": TRANSFER,
    "drawer_brand": BRAND,
    "drawer_category": CATEGORY,
    "drawer_vehicle_type": VEHICLE_TYPE,
    "drawer_uom": UOM,
    "drawer_asset_type": ASSET_TYPE,
    "drawer_issue_type": ISSUE_TYPE,
    "drawer_asset": ASSET,
    "drawer_vehicle": VEHICLE,
}
