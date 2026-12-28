import hashlib
import json

from django import forms
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect
from django.views.generic import FormView

from assets.permissions import MANAGEMENT_ROLES, EquipmentWriteMixin
from ledger.equipment import lock_equipment_business
from ledger.job_navigation import job_parameter
from ledger.tax_locks import locked_posting_year
from ledger.models import SubCategory, Transaction, VehicleTaxClassification


class VehicleTaxDecisionForm(forms.ModelForm):
    revision = forms.IntegerField(widget=forms.HiddenInput(), required=False)
    posting_version = forms.CharField(widget=forms.HiddenInput(), required=False)

    class Meta:
        model = VehicleTaxClassification
        fields = ("classification", "allocation", "business_percent", "original_posting", "reason")

    def __init__(self, *args, business, target, **kwargs):
        super().__init__(*args, **kwargs)
        if isinstance(target, Transaction) and target.is_refund:
            originals = Transaction.objects.filter(business=business, is_refund=False, date__lte=target.date)
            if target.vehicle_id:
                originals = originals.filter(vehicle_id=target.vehicle_id)
            else:
                originals = originals.filter(subcategory_id=target.subcategory_id, vehicle__isnull=True)
            self.fields["original_posting"].queryset = originals
        else:
            self.fields.pop("original_posting")
        for field in self.visible_fields():
            field.field.widget.attrs["class"] = (
                "form-select" if isinstance(field.field.widget, forms.Select) else "form-control"
            )
        self.instance.business = business
        if isinstance(target, Transaction):
            self.instance.posting = target
            self.instance.posting_key = target.pk
        else:
            self.instance.subcategory = target


class VehicleTaxDecisionView(LoginRequiredMixin, EquipmentWriteMixin, FormView):
    equipment_roles = MANAGEMENT_ROLES
    template_name = "ledger/vehicle_tax_decision.html"
    form_class = VehicleTaxDecisionForm
    target_model = SubCategory

    def get_target(self, *, lock=False):
        queryset = self.target_model.objects.filter(business=self.request.business)
        if lock:
            queryset = queryset.select_for_update()
        return get_object_or_404(queryset, pk=self.kwargs["pk"])

    def history(self):
        field = "posting" if self.target_model is Transaction else "subcategory"
        return VehicleTaxClassification.objects.filter(
            business=self.request.business, **{field: self.target},
        ).select_related("actor").order_by("-created_at", "-pk")

    def get(self, request, *args, **kwargs):
        self.report_job = job_parameter(request, "report_job")
        self.target = self.get_target()
        return super().get(request, *args, **kwargs)

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        self.report_job = job_parameter(request, "report_job")
        lock_equipment_business(request.business)
        self.target = self.get_target(lock=True)
        return super().post(request, *args, **kwargs)

    def get_initial(self):
        initial = {}
        if isinstance(self.target, Transaction):
            snapshot = json.dumps(VehicleTaxClassification.context_for(self.target), sort_keys=True)
            initial["posting_version"] = hashlib.sha256(snapshot.encode()).hexdigest()
        latest = self.history().first()
        if latest:
            initial.update(
                revision=latest.pk, classification=latest.classification, allocation=latest.allocation, business_percent=latest.business_percent,
                original_posting=latest.original_posting_id,
            )
        return initial

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "business": self.request.business, "target": self.target}

    def get_context_data(self, **kwargs):
        return super().get_context_data(
            report_job=self.report_job, target=self.target, is_posting=self.target_model is Transaction, history=self.history()[:10], **kwargs,
        )

    def form_valid(self, form):
        if isinstance(self.target, Transaction) and locked_posting_year(self.request.business, self.target):
            form.add_error(None, "The vehicle tax year is locked.")
            return self.form_invalid(form)
        if isinstance(self.target, Transaction) and form.cleaned_data["posting_version"] != form.initial["posting_version"]:
            form.add_error(None, "The posting changed. Reload it before recording a tax decision.")
            return self.form_invalid(form)
        latest_id = self.history().values_list("pk", flat=True).first()
        if latest_id != form.cleaned_data["revision"]:
            form.add_error(None, "Another review was saved. Reload this page before recording a new decision.")
            return self.form_invalid(form)
        decision = form.save(commit=False)
        decision.actor = self.request.user
        decision.save()
        messages.success(self.request, "Vehicle tax classification recorded.")
        if self.report_job:
            return redirect("reports:job_profitability", pk=self.report_job.pk)
        if self.target_model is Transaction:
            return redirect("ledger:transaction_detail", pk=self.target.pk)
        return redirect("ledger:subcategory_update", pk=self.target.pk)
