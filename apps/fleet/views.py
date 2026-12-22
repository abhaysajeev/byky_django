"""Vehicle Management screens.

Follows the same shape as apps/company's screens: a shared *ScreenView base
per module, a generic drawer resolved in render_to_response, and the write
endpoints reused straight from apps.company.writes rather than redefined here
-- Brand needs nothing that generic save/delete doesn't already do.
"""

import csv

from django.core.paginator import Paginator
from django.db.models import Q
from django.http import StreamingHttpResponse
from django.urls import reverse
from django.utils import timezone

from apps.company import writes as company_writes
from apps.company.scoping import branches_for, companies_for
from apps.crew.scoping import employees_for
from apps.fleet import drawers, forms, scoping
from apps.fleet.models import (
    SERVICE_OPEN,
    UOM,
    Asset,
    AssetType,
    Brand,
    Category,
    IssueTarget,
    IssueType,
    ServiceRequest,
    ServiceRequestStatus,
    Vehicle,
    VehicleType,
)
from apps.portal.permissions import PagePermissionMixin
from apps.portal.screens import PrivilegeScreenView
from apps.portal.services import has_permission
from core.ordering import recent_first
from theme import drawers as theme_drawers
from theme.views import ThemedTemplateView

ACTIONS = ("create", "read", "update", "delete", "print")


def _open_service(**target):
    """{vehicle or asset id: {request_no, url, warehouse}} of the open service
    requests (pending or under maintenance) on the given vehicles or assets.
    `warehouse`: approved and needs warehouse service -- the vehicle is off rent."""
    key = "vehicle_id" if "vehicle_id__in" in target else "asset_id"
    return {
        row[key]: {"request_no": row["request_no"], "url": reverse("fleet-service-request-detail", args=[row["pk"]]),
                   "warehouse": row["needs_warehouse_service"] and row["status"] == ServiceRequestStatus.APPROVED}
        for row in ServiceRequest.objects.filter(status__in=SERVICE_OPEN, **target)
        .values("pk", "request_no", "needs_warehouse_service", "status", key)
    }


class FleetScreenView(PagePermissionMixin, ThemedTemplateView):
    """Shared by every screen in this module: the reference lists its drawers
    resolve against, and the permission flags its buttons check."""

    drawer_specs = drawers.SPECS

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        context.update({
            "companies_list": list(companies_for(user).filter(is_active=True).values("id", "name")),
            "categories_list": list(
                scoping.categories_for(user).filter(is_active=True).values("id", "category_name")
            ),
            "brands_list": list(
                scoping.brands_for(user).filter(is_active=True).values("id", "brand_name")
            ),
            "asset_types_list": list(
                scoping.asset_types_for(user).filter(is_active=True).values("id", "asset_type_name")
            ),
            "employees_list": [
                {"id": e.pk, "name": f"{e.employee_code} — {e.full_name}"}
                for e in employees_for(user).filter(is_active=True)
            ],
            "branches_list": list(branches_for(user).filter(is_active=True).values("id", "name")),
            "issue_targets_list": [{"id": value, "name": label} for value, label in IssueTarget.choices],
            "vehicle_types_list": list(
                scoping.vehicle_types_for(user).filter(is_active=True)
                .values("id", "vehicle_type_name", "category_id", "brand_id", "company_id")
            ),
            "uoms_list": list(
                scoping.uoms_for(user).filter(is_active=True).values("id", "uom_name")
            ),
            "perm": {action: has_permission(user, self.page_code, action) for action in ACTIONS},
        })
        context.update(vehicle_filter_lists(context["vehicle_types_list"], user))
        return context

    def render_to_response(self, context, **response_kwargs):
        # Resolved here, not in get_context_data, so a subclass's own lists are
        # already in context when a drawer's dropdowns are filled.
        specs = theme_drawers.all_for_user(
            self.drawer_specs, self.request.user.sees_every_company
        )
        context.update(theme_drawers.resolve_all(specs, context))
        return super().render_to_response(context, **response_kwargs)


def vehicle_filter_lists(types, user):
    """The Vehicle drawer's Category and Brand dropdowns (filters for Vehicle
    Type, owner 22 Nov 2026): only categories and brands that have an active
    vehicle type, each brand with the categories it has types in."""
    by_brand = {}
    for row in types:
        if row.get("brand_id"):
            by_brand.setdefault(row["brand_id"], set()).add(row["category_id"])
    category_ids = {row["category_id"] for row in types}
    categories = list(scoping.categories_for(user).filter(is_active=True, pk__in=category_ids)
                      .values("id", "category_name", "company_id"))
    brands = [{**row, "category_ids": sorted(by_brand.get(row["id"], ()))}
              for row in scoping.brands_for(user).filter(is_active=True, pk__in=list(by_brand))
              .values("id", "brand_name", "company_id")]
    return {"vehicle_categories_list": categories, "vehicle_brands_list": brands}


class BrandListView(FleetScreenView):
    template_name = "fleet/brand_list.html"
    page_code = "fleet.brand"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        rows = []
        for i, brand in enumerate(recent_first(scoping.brands_for(self.request.user))):
            rows.append({
                "code": brand.brand_code,
                "name": brand.brand_name,
                "manufacturer": brand.manufacturer,
                "website": brand.website_link,
                "active": brand.is_active,
                "pk": brand.pk,
                "json_id": f"scr-record-brand-{i}",
                "fields_json": {
                    "pk": brand.pk,
                    "company": brand.company_id,
                    "brand_code": brand.brand_code,
                    "brand_name": brand.brand_name,
                    "description": brand.description,
                    "manufacturer": brand.manufacturer,
                    "website_link": brand.website_link,
                    "is_active": brand.is_active,
                },
            })
        context["brands"] = rows
        context["save_url_brand"] = reverse("fleet-brand-save")
        context["delete_url_brand"] = reverse("fleet-brand-delete", args=[0])
        context["noun_brand"] = "Brand"
        return context


class BrandSave(company_writes.EntitySaveView):
    model = Brand
    form_class = forms.BrandForm
    page_code = "fleet.brand"
    noun = "Brand"


class BrandDelete(company_writes.EntityDeleteView):
    model = Brand
    page_code = "fleet.brand"
    noun = "Brand"


class CategoryListView(FleetScreenView):
    template_name = "fleet/category_list.html"
    page_code = "fleet.category"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        rows = []
        for i, category in enumerate(recent_first(scoping.categories_for(self.request.user))):
            rows.append({
                "code": category.category_code,
                "name": category.category_name,
                "active": category.is_active,
                "pk": category.pk,
                "json_id": f"scr-record-category-{i}",
                "fields_json": {
                    "pk": category.pk,
                    "company": category.company_id,
                    "category_code": category.category_code,
                    "category_name": category.category_name,
                    "description": category.description,
                    "is_active": category.is_active,
                },
            })
        context["categories"] = rows
        context["save_url_category"] = reverse("fleet-category-save")
        context["delete_url_category"] = reverse("fleet-category-delete", args=[0])
        context["noun_category"] = "Category"
        return context


class CategorySave(company_writes.EntitySaveView):
    model = Category
    form_class = forms.CategoryForm
    page_code = "fleet.category"
    noun = "Category"


class CategoryDelete(company_writes.EntityDeleteView):
    model = Category
    page_code = "fleet.category"
    noun = "Category"


class VehicleTypeListView(FleetScreenView):
    template_name = "fleet/vehicle_type_list.html"
    page_code = "fleet.vehicle_type"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        rows = []
        vehicle_types = (
            recent_first(scoping.vehicle_types_for(self.request.user)).select_related("category", "brand")
        )
        for i, vehicle_type in enumerate(vehicle_types):
            rows.append({
                "code": vehicle_type.vehicle_type_code,
                "name": vehicle_type.vehicle_type_name,
                "category": vehicle_type.category.category_name,
                "brand": vehicle_type.brand.brand_name,
                "direct_rent": vehicle_type.is_direct_rent,
                "active": vehicle_type.is_active,
                "pk": vehicle_type.pk,
                "json_id": f"scr-record-vehicle-type-{i}",
                "fields_json": {
                    "pk": vehicle_type.pk,
                    "company": vehicle_type.company_id,
                    "category": vehicle_type.category_id,
                    "brand": vehicle_type.brand_id,
                    "vehicle_type_code": vehicle_type.vehicle_type_code,
                    "vehicle_type_name": vehicle_type.vehicle_type_name,
                    "description": vehicle_type.description,
                    "tax_percentage": (
                        str(vehicle_type.tax_percentage) if vehicle_type.tax_percentage is not None else ""
                    ),
                    "other_tax": (
                        str(vehicle_type.other_tax) if vehicle_type.other_tax is not None else ""
                    ),
                    "is_direct_rent": vehicle_type.is_direct_rent,
                    "is_active": vehicle_type.is_active,
                },
            })
        context["vehicle_types"] = rows
        context["save_url_vehicle_type"] = reverse("fleet-vehicle-type-save")
        context["delete_url_vehicle_type"] = reverse("fleet-vehicle-type-delete", args=[0])
        context["noun_vehicle_type"] = "Vehicle Type"
        return context


class VehicleTypeSave(company_writes.EntitySaveView):
    model = VehicleType
    form_class = forms.VehicleTypeForm
    page_code = "fleet.vehicle_type"
    noun = "Vehicle Type"


class VehicleTypeDelete(company_writes.EntityDeleteView):
    model = VehicleType
    page_code = "fleet.vehicle_type"
    noun = "Vehicle Type"


class UOMListView(FleetScreenView):
    template_name = "fleet/uom_list.html"
    page_code = "fleet.uom"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        rows = []
        for i, uom in enumerate(recent_first(scoping.uoms_for(self.request.user))):
            rows.append({
                "code": uom.uom_code,
                "name": uom.uom_name,
                "active": uom.is_active,
                "pk": uom.pk,
                "json_id": f"scr-record-uom-{i}",
                "fields_json": {
                    "pk": uom.pk,
                    "company": uom.company_id,
                    "uom_code": uom.uom_code,
                    "uom_name": uom.uom_name,
                    "description": uom.description,
                    "is_active": uom.is_active,
                },
            })
        context["uoms"] = rows
        context["save_url_uom"] = reverse("fleet-uom-save")
        context["delete_url_uom"] = reverse("fleet-uom-delete", args=[0])
        context["noun_uom"] = "UOM"
        return context


class UOMSave(company_writes.EntitySaveView):
    model = UOM
    form_class = forms.UOMForm
    page_code = "fleet.uom"
    noun = "UOM"


class UOMDelete(company_writes.EntityDeleteView):
    model = UOM
    page_code = "fleet.uom"
    noun = "UOM"


class AssetTypeListView(FleetScreenView):
    template_name = "fleet/asset_type_list.html"
    page_code = "fleet.asset_type"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        rows = []
        for i, asset_type in enumerate(recent_first(scoping.asset_types_for(self.request.user))):
            rows.append({
                "code": asset_type.asset_type_code,
                "name": asset_type.asset_type_name,
                "active": asset_type.is_active,
                "pk": asset_type.pk,
                "json_id": f"scr-record-asset-type-{i}",
                "fields_json": {
                    "pk": asset_type.pk,
                    "company": asset_type.company_id,
                    "asset_type_code": asset_type.asset_type_code,
                    "asset_type_name": asset_type.asset_type_name,
                    "description": asset_type.description,
                    "is_active": asset_type.is_active,
                },
            })
        context["asset_types"] = rows
        context["save_url_asset_type"] = reverse("fleet-asset-type-save")
        context["delete_url_asset_type"] = reverse("fleet-asset-type-delete", args=[0])
        context["noun_asset_type"] = "Asset Type"
        return context


class IssueTypeListView(FleetScreenView):
    """What can be wrong with a vehicle or an asset -- the list the tablet
    offers when reporting (owner, 27 Oct 2026)."""

    template_name = "fleet/issue_type_list.html"
    page_code = "fleet.issue_type"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        rows = []
        for i, issue_type in enumerate(recent_first(scoping.issue_types_for(self.request.user))):
            rows.append({
                "name": issue_type.name,
                "code": issue_type.code,
                "applies_to": issue_type.get_applies_to_display(),
                "warehouse": issue_type.needs_warehouse_service,
                "active": issue_type.is_active,
                "pk": issue_type.pk,
                "json_id": f"scr-record-issue-type-{i}",
                "fields_json": {
                    "pk": issue_type.pk,
                    "company": issue_type.company_id,
                    "name": issue_type.name,
                    "code": issue_type.code,
                    "applies_to": issue_type.applies_to,
                    "needs_warehouse_service": issue_type.needs_warehouse_service,
                    "description": issue_type.description,
                    "is_active": issue_type.is_active,
                },
            })
        context["issue_types"] = rows
        context["save_url_issue_type"] = reverse("fleet-issue-type-save")
        context["delete_url_issue_type"] = reverse("fleet-issue-type-delete", args=[0])
        context["noun_issue_type"] = "Issue Type"
        return context


class IssueTypeSave(company_writes.EntitySaveView):
    model = IssueType
    form_class = forms.IssueTypeForm
    page_code = "fleet.issue_type"
    noun = "Issue Type"


class IssueTypeDelete(company_writes.EntityDeleteView):
    model = IssueType
    page_code = "fleet.issue_type"
    noun = "Issue Type"


class AssetTypeSave(company_writes.EntitySaveView):
    model = AssetType
    form_class = forms.AssetTypeForm
    page_code = "fleet.asset_type"
    noun = "Asset Type"


class AssetTypeDelete(company_writes.EntityDeleteView):
    model = AssetType
    page_code = "fleet.asset_type"
    noun = "Asset Type"


class AssetListView(FleetScreenView):
    template_name = "fleet/asset_list.html"
    page_code = "fleet.asset"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        rows = []
        assets = list(
            recent_first(scoping.assets_for(self.request.user))
            .select_related("asset_type", "brand", "custodian", "branch")
        )
        reported = _open_service(asset_id__in=[a.pk for a in assets])
        from apps.fleet.asset_checks import last_checks

        checked = last_checks(a.pk for a in assets)
        for i, asset in enumerate(assets):
            rows.append({
                "code": asset.asset_code,
                "asset_type": asset.asset_type.asset_type_name,
                "brand": asset.brand.brand_name if asset.brand_id else "",
                "custodian": asset.custodian.full_name if asset.custodian_id else "",
                "branch": asset.branch.name if asset.branch_id else "",
                "active": asset.is_active,
                "reported": reported.get(asset.pk),
                "last_check": checked.get(asset.pk),
                "pk": asset.pk,
                "json_id": f"scr-record-asset-{i}",
                "fields_json": {
                    "pk": asset.pk,
                    "company": asset.company_id,
                    "asset_code": asset.asset_code,
                    "asset_type": asset.asset_type_id,
                    "brand": asset.brand_id or "",
                    "serial_no": asset.serial_no,
                    "manufacturer": asset.manufacturer,
                    "custodian": asset.custodian_id or "",
                    "supplier": asset.supplier,
                    "purchase_invoice_no": asset.purchase_invoice_no,
                    "description": asset.description,
                    "warranty_from_date": (
                        asset.warranty_from_date.isoformat() if asset.warranty_from_date else ""
                    ),
                    "warranty_to_date": (
                        asset.warranty_to_date.isoformat() if asset.warranty_to_date else ""
                    ),
                    "branch": asset.branch_id or "",
                    "is_active": asset.is_active,
                },
            })
        context["assets"] = rows
        context["save_url_asset"] = reverse("fleet-asset-save")
        context["delete_url_asset"] = reverse("fleet-asset-delete", args=[0])
        context["noun_asset"] = "Asset"
        return context


class AssetSave(company_writes.EntitySaveView):
    model = Asset
    form_class = forms.AssetForm
    page_code = "fleet.asset"
    noun = "Asset"


class AssetDelete(company_writes.EntityDeleteView):
    model = Asset
    page_code = "fleet.asset"
    noun = "Asset"


PER_PAGE = 50


def filtered_vehicles(request):
    """The vehicles a list or export shows: the user's own, narrowed by the
    query string. One function for both, so an export is exactly what the
    screen was showing.

      q          identifier, code, name, vehicle type, RFID tag or branch
      category   a vehicle category id (its vehicle type's category)
      vehicle    one vehicle's id -- the Vehicle Number pick-list (client, 22 Dec 2026)
      type       a vehicle type id
      branch     a branch id, or "none" for vehicles at no station
      available  "yes" / "no"
      status     "active" / "inactive"
    """
    params = request.GET
    vehicles = scoping.vehicles_for(request.user).select_related("vehicle_type", "uom", "current_branch")
    text = params.get("q", "").strip()
    if text:
        vehicles = vehicles.filter(
            Q(identifier__icontains=text) | Q(vehicle_code__icontains=text) | Q(vehicle_name__icontains=text)
            | Q(vehicle_type__vehicle_type_name__icontains=text) | Q(rfid_epc__icontains=text)
            | Q(current_branch__name__icontains=text)
        )
    if params.get("category", "").isdigit():
        vehicles = vehicles.filter(vehicle_type__category_id=int(params["category"]))
    if params.get("vehicle", "").isdigit():
        vehicles = vehicles.filter(pk=int(params["vehicle"]))
    if params.get("type", "").isdigit():
        vehicles = vehicles.filter(vehicle_type_id=int(params["type"]))
    if params.get("branch") == "none":
        vehicles = vehicles.filter(current_branch__isnull=True)
    elif params.get("branch", "").isdigit():
        vehicles = vehicles.filter(current_branch_id=int(params["branch"]))
    if params.get("available") in ("yes", "no"):
        vehicles = vehicles.filter(is_available=params["available"] == "yes")
    if params.get("status") in ("active", "inactive"):
        vehicles = vehicles.filter(is_active=params["status"] == "active")
    return recent_first(vehicles)


class VehicleListView(FleetScreenView):
    """The fleet runs to thousands of vehicles, so this list is searched,
    filtered and paged by the server (PER_PAGE rows), not in the browser."""

    template_name = "fleet/vehicle_list.html"
    page_code = "fleet.vehicle"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        page = Paginator(filtered_vehicles(self.request), PER_PAGE).get_page(self.request.GET.get("page"))
        query = self.request.GET.copy()
        query.pop("page", None)
        held = _open_service(vehicle_id__in=[v.pk for v in page.object_list])
        rows = []
        for i, vehicle in enumerate(page.object_list):
            rows.append({
                "identifier": vehicle.identifier,
                "code": vehicle.vehicle_code,
                "name": vehicle.vehicle_name,
                "vehicle_type": vehicle.vehicle_type.vehicle_type_name,
                "uom": vehicle.uom.uom_name,
                "rfid_epc": vehicle.rfid_epc,
                "branch": vehicle.current_branch.name if vehicle.current_branch_id else "",
                "available": vehicle.is_available,
                "maintenance": held.get(vehicle.pk),
                "active": vehicle.is_active,
                "pk": vehicle.pk,
                "json_id": f"scr-record-vehicle-{i}",
                "fields_json": {
                    "pk": vehicle.pk,
                    "company": vehicle.company_id,
                    "identifier": vehicle.identifier,
                    "vehicle_code": vehicle.vehicle_code,
                    "vehicle_name": vehicle.vehicle_name,
                    "vehicle_type": vehicle.vehicle_type_id,
                    "uom": vehicle.uom_id,
                    "rfid_epc": vehicle.rfid_epc,
                    "current_branch": vehicle.current_branch_id or "",
                    "is_available": vehicle.is_available,
                    "is_active": vehicle.is_active,
                },
            })
        # The Vehicle Number pick-list: every vehicle the user may see, by number.
        picker = [{"id": v["id"], "name": v["vehicle_name"], "code": v["vehicle_code"]}
                  for v in scoping.vehicles_for(self.request.user).order_by("vehicle_name", "pk")
                  .values("id", "vehicle_name", "vehicle_code")]
        chosen = self.request.GET.get("vehicle", "")
        chosen_label = next((f"{v['name']} — {v['code']}" if v["code"] else v["name"]
                             for v in picker if chosen.isdigit() and v["id"] == int(chosen)), "")
        context.update({
            "vehicles": rows,
            "vehicle_picker": picker,
            "vehicle_chosen_label": chosen_label,
            "page": page,
            "query": query.urlencode(),
            "params": self.request.GET,
            "filtered": any(self.request.GET.get(k) for k in ("q", "category", "vehicle", "type", "branch",
                                                                 "available", "status")),
            "save_url_vehicle": reverse("fleet-vehicle-save"),
            "delete_url_vehicle": reverse("fleet-vehicle-delete", args=[0]),
            "export_url_vehicle": reverse("fleet-vehicle-export"),
            "noun_vehicle": "Vehicle",
        })
        return context


class _Echo:
    """A file-like that hands back what it is given: csv.writer writes each row
    straight into the streamed response instead of building it in memory."""

    def write(self, value):
        return value


EXPORT_COLUMNS = ("Vehicle Identifier", "Vehicle Code", "Vehicle Name", "Vehicle Type", "UOM",
                  "RFID Tag EPC", "Current Branch", "Available", "Status")


class VehicleExport(FleetScreenView):
    """Every vehicle the list's filters match, as CSV -- all pages, streamed
    row by row, so the size of the fleet never matters. Needs Print."""

    page_code = "fleet.vehicle"
    required_action = "print"

    def get(self, request, *args, **kwargs):
        writer = csv.writer(_Echo())
        vehicles = filtered_vehicles(request).iterator(chunk_size=1000)

        def rows():
            yield "﻿"                                   # BOM: Excel reads the file as UTF-8
            yield writer.writerow(EXPORT_COLUMNS)
            for v in vehicles:
                yield writer.writerow([
                    v.identifier, v.vehicle_code, v.vehicle_name, v.vehicle_type.vehicle_type_name,
                    v.uom.uom_name, v.rfid_epc, v.current_branch.name if v.current_branch_id else "",
                    "Yes" if v.is_available else "No", "Active" if v.is_active else "Inactive",
                ])

        stamp = timezone.localtime().strftime("%Y-%m-%d")
        response = StreamingHttpResponse(rows(), content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="vehicles-{stamp}.csv"'
        return response


class VehicleSave(company_writes.EntitySaveView):
    model = Vehicle
    form_class = forms.VehicleForm
    page_code = "fleet.vehicle"
    noun = "Vehicle"


class VehicleDelete(company_writes.EntityDeleteView):
    model = Vehicle
    page_code = "fleet.vehicle"
    noun = "Vehicle"


class FleetPrivilegeView(PrivilegeScreenView):
    """Inventory's copy of the shared privilege grid."""

    page_code = "fleet.privileges"
    module_code = "fleet"
    module_label = "Vehicle Management"
