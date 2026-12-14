from __future__ import annotations

from django.contrib import admin
from django.db import transaction

from assets.forms import EquipmentStatusForm
from assets.permissions import EDIT_ROLES, MANAGEMENT_ROLES, equipment_role
from core.models import Business
from ledger.equipment import lock_equipment_business

from assets.models import AircraftModel, Asset, AssetType


class EquipmentAdmin(admin.ModelAdmin):
    def get_queryset(self, request):
        queryset = super().get_queryset(request)
        if request.user.is_superuser:
            return queryset
        return queryset.filter(business=request.business) if request.business else queryset.none()

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if not request.user.is_superuser:
            model = db_field.remote_field.model
            if model is Business:
                kwargs["queryset"] = model.objects.filter(pk=getattr(request.business, "pk", None))
            elif hasattr(model, "business_id"):
                kwargs["queryset"] = model.objects.filter(business=request.business)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def can_write(self, request, roles):
        return request.user.is_superuser or equipment_role(request) in roles

    def has_add_permission(self, request):
        return self.can_write(request, self.edit_roles) and super().has_add_permission(request)

    def has_change_permission(self, request, obj=None):
        return self.can_write(request, self.edit_roles) and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return self.can_write(request, MANAGEMENT_ROLES) and super().has_delete_permission(request, obj)

    edit_roles = MANAGEMENT_ROLES


@admin.register(AircraftModel)
class AircraftModelAdmin(EquipmentAdmin):
    list_display = ("name", "manufacturer", "dji_model_code", "business")
    list_filter = ("manufacturer", "business")
    search_fields = ("name", "manufacturer", "aliases")


@admin.register(AssetType)
class AssetTypeAdmin(EquipmentAdmin):
    list_display = ("name", "is_active", "sort_order", "business")
    list_filter = ("is_active", "business")
    search_fields = ("name",)
    ordering = ("business", "sort_order", "name")
    prepopulated_fields = {"slug": ("name",)}


class EquipmentStatusFilter(admin.SimpleListFilter):
    title = "status"
    parameter_name = "status"
    conditions = {"active": Asset.ACTIVE, "inactive": Asset.INACTIVE, "disposed": Asset.DISPOSED}

    def lookups(self, request, model_admin):
        return [(key, key.title()) for key in self.conditions]

    def queryset(self, request, queryset):
        if self.value() in self.conditions:
            return queryset.filter(self.conditions[self.value()])
        return queryset


@admin.register(Asset)
class AssetAdmin(EquipmentAdmin):
    form = EquipmentStatusForm
    edit_roles = EDIT_ROLES

    def get_readonly_fields(self, request, obj=None):
        fields = list(super().get_readonly_fields(request, obj))
        if not self.can_write(request, MANAGEMENT_ROLES):
            fields.append("is_active")
        if obj and hasattr(obj, "vehicle"):
            fields.extend(("model_year", "depreciation_method", "useful_life_years", "section_179_amount"))
        return fields

    @transaction.atomic
    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        if request.method == "POST" and object_id:
            asset = self.get_object(request, object_id)
            if asset is not None:
                lock_equipment_business(asset.business)
        return super().changeform_view(request, object_id, form_url, extra_context)


    list_display = (
        "name",
        "manufacturer",
        "model",
        "serial_number",
        "faa_registration",
        "asset_type",
        "drone_model",
        "status_label",
        "purchase_date",
        "purchase_price",
        "depreciation_method",
        "business",
    )
    list_filter = ("asset_type", EquipmentStatusFilter, "depreciation_method")
    search_fields = ("name", "manufacturer", "model", "serial_number", "faa_registration")
    ordering = ("-purchase_date", "name")
