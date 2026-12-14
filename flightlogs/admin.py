from __future__ import annotations

from django.contrib import admin
from django.db.models import Q

from assets.models import Asset

from .models import FlightLog


@admin.register(FlightLog)
class FlightLogAdmin(admin.ModelAdmin):
    list_display = ("flight_date", "flight_title", "pilot_in_command", "drone_name", "takeoff_address", "air_time", "business")
    list_filter = ("business", "flight_date", "drone_name", "drone_type")
    search_fields = ("flight_title", "flight_description", "pilot_in_command", "license_number", "drone_name", "drone_type", "drone_serial", "drone_reg_number", "takeoff_address", "tags", "notes")
    ordering = ("-flight_date",)
    date_hierarchy = "flight_date"
    list_select_related = ("business",)

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        if request.user.is_superuser:
            return qs
        business = getattr(request, "business", None)
        if business is None:
            return qs.none()
        return qs.filter(business=business)

    def get_form(self, request, obj=None, **kwargs):
        form = super().get_form(request, obj, **kwargs)
        if "equipment" in form.base_fields:
            business = obj.business if obj else getattr(request, "business", None)
            eligible = Asset.ACTIVE & Q(is_flightplan_equipment=True)
            if obj and obj.equipment_id:
                eligible |= Q(pk=obj.equipment_id)
            form.base_fields["equipment"].queryset = Asset.objects.filter(eligible, business=business)
        return form

    def save_model(self, request, obj, form, change):
        if not change or not obj.business_id:
            obj.business = request.business
        super().save_model(request, obj, form, change)
