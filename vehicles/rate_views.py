import json
from django import forms
from django.contrib import messages
from django.contrib.admin.models import CHANGE, LogEntry
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import ValidationError
from django.db import transaction
from django.forms import formset_factory
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from assets.permissions import MANAGEMENT_ROLES, require_equipment_role
from ledger.equipment import lock_equipment_business
from ledger.job_navigation import job_parameter
from vehicles.mileage_rates import validate_periods
from vehicles.models import VehicleYear


class RatePeriod(forms.Form):
    start = forms.DateField(widget=forms.DateInput(attrs={"type": "date", "class": "form-control"}))
    end = forms.DateField(widget=forms.DateInput(attrs={"type": "date", "class": "form-control"}))
    rate = forms.DecimalField(
        max_digits=6,
        decimal_places=3,
        min_value=0,
        widget=forms.NumberInput(attrs={"step": "0.001", "class": "form-control"}),
    )


RatePeriods = formset_factory(RatePeriod, extra=2, can_delete=True, max_num=366, validate_max=True)


@login_required
@require_http_methods(["GET", "POST"])
@transaction.atomic
def mileage_rates(request, pk):
    require_equipment_role(request, MANAGEMENT_ROLES)
    annuals = VehicleYear.objects.filter(business=request.business, vehicle__business=request.business)
    if request.method == "POST":
        lock_equipment_business(request.business)
        annuals = annuals.select_for_update()
    annual = get_object_or_404(annuals, pk=pk)
    job = job_parameter(request, "report_job")
    back = (
        reverse("reports:job_profitability", args=[job.pk])
        if job
        else reverse("vehicles:vehicle_year_edit", args=[pk])
    )
    formset = RatePeriods(
        request.POST if request.method == "POST" else None, initial=annual.mileage_rate_periods, prefix="rates"
    )
    state = [request.user.pk, request.business.pk, pk, annual.updated_at.isoformat()]
    errors = []
    reason = request.POST.get("reason", "").strip()
    if request.method == "POST":
        try:
            if signing.loads(request.POST.get("version", ""), salt="vehicles.rate-periods", max_age=3600) != state:
                raise signing.BadSignature
        except signing.BadSignature:
            errors.append("This record changed or the form expired. Reopen the annual rate schedule.")
        if annual.is_locked:
            errors.append("The vehicle tax year is locked.")
        if not reason or len(reason) > 300:
            errors.append("Enter a reason of 1 to 300 characters.")
        if formset.is_valid() and not errors:
            periods = sorted(
                [
                    {"start": f["start"].isoformat(), "end": f["end"].isoformat(), "rate": str(f["rate"])}
                    for f in formset.cleaned_data
                    if f and not f.get("DELETE") and f.get("start")
                ],
                key=lambda p: p["start"],
            )
            try:
                validate_periods(periods, annual.year)
            except ValidationError as exc:
                errors.extend(exc.messages)
            if not periods and annual.mileage_rate_periods and not request.POST.get("use_annual"):
                errors.append("Confirm use of the saved annual rate when clearing the last period.")
            if not errors:
                before = annual.mileage_rate_periods
                annual.mileage_rate_periods = periods
                annual.save(update_fields=["mileage_rate_periods", "updated_at"])
                LogEntry.objects.log_actions(
                    user_id=request.user.pk,
                    queryset=[annual],
                    action_flag=CHANGE,
                    change_message=json.dumps({"reason": reason, "previous_rates": before, "new_rates": periods}),
                )
                messages.success(request, "Mileage rate schedule saved.")
                return redirect(back)
    return render(
        request,
        "vehicles/mileage_rates.html",
        {
            "annual": annual,
            "formset": formset,
            "back": back,
            "errors": errors,
            "reason": reason,
            "version": signing.dumps(state, salt="vehicles.rate-periods"),
        },
    )
