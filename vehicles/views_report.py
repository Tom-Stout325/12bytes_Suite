
from __future__ import annotations

from datetime import date

from django.contrib.auth.mixins import LoginRequiredMixin
from django.views.generic import TemplateView

from vehicles.models import Vehicle
from vehicles.queries import get_yearly_mileage_summaries


class YearlyMileageReportView(LoginRequiredMixin, TemplateView):
    template_name = "vehicles/yearly_mileage_report.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        today = date.today()
        try:
            year = int(self.request.GET.get("year") or today.year)
        except ValueError:
            year = today.year

        vehicles = Vehicle.objects.filter(business=self.request.business).order_by("sort_order", "label")
        by_vehicle = get_yearly_mileage_summaries(business=self.request.business, year=year)
        summaries = [by_vehicle[vehicle.id] for vehicle in vehicles if vehicle.id in by_vehicle]
        missing_setup = [vehicle for vehicle in vehicles if vehicle.id not in by_vehicle]

        ctx.update({
            "year": year,
            "year_options": list(range(2023, today.year + 1)),
            "vehicles": vehicles,
            "summaries": summaries,
            "missing_setup": missing_setup,
        })
        return ctx
