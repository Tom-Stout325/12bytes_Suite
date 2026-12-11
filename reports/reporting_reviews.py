"""Authorized, versioned corrections to reporting interpretation."""
import hashlib
import json

from django import forms
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.formats import date_format
from django.utils.functional import cached_property
from django.views.generic import FormView

from assets.models import Asset
from assets.permissions import MANAGEMENT_ROLES, EquipmentWriteMixin
from core.templatetags.formatting import money
from ledger.equipment import lock_equipment_business
from ledger.models import BookPostingReview, Section179Review, Transaction, VehicleTaxClassification
from reports.capital_tax import section179_asset_details


class ReviewForm(forms.ModelForm):
    version = forms.CharField(widget=forms.HiddenInput)
    revision = forms.IntegerField(required=False, widget=forms.HiddenInput)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.visible_fields():
            widget = field.field.widget
            if isinstance(widget, forms.CheckboxInput):
                widget.attrs["class"] = "form-check-input"
            elif isinstance(widget, forms.Select):
                widget.attrs["class"] = "form-select"
            else:
                widget.attrs["class"] = "form-control"


class BookReviewForm(ReviewForm):
    class Meta:
        model = BookPostingReview
        fields = ("treatment", "reason")


class SupportingPostingField(forms.ModelChoiceField):
    def label_from_instance(self, posting):
        return f"{date_format(posting.date, 'M j, Y')} · {posting.description} · {posting.subcategory.name} · {money(posting.effective_amount)}"


class Section179ReviewForm(ReviewForm):
    posting = SupportingPostingField(
        queryset=Transaction.objects.none(),
        required=False,
        label="Supporting Ledger transaction (optional)",
        empty_label="No supporting Ledger transaction",
        help_text="Select an existing Section 179 posting for this equipment, if one exists. Leave blank when the claim is supported by tax records alone.",
    )
    confirmed = forms.BooleanField(
        label="I verified the actual placed-in-service date and allowable amount against supporting tax records.",
    )

    class Meta:
        model = Section179Review
        fields = ("allowable_amount", "posting", "evidence")
        labels = {"allowable_amount": "Verified allowable deduction"}
        widgets = {"evidence": forms.Textarea(attrs={"rows": 4})}
        help_texts = {
            "evidence": "Record the worksheet or other evidence supporting eligibility and the allowable amount.",
        }


class ReportingReviewView(LoginRequiredMixin, EquipmentWriteMixin, FormView):
    equipment_roles = MANAGEMENT_ROLES
    template_name = "reports/reporting_review_form.html"
    form_class = BookReviewForm
    capital = False

    def get_form_class(self):
        return Section179ReviewForm if self.capital else BookReviewForm

    def get_target(self, *, locked=False):
        if self.capital:
            queryset = Asset.objects.filter(business=self.request.business)
        else:
            queryset = Transaction.objects.filter(
                business=self.request.business, trans_type=Transaction.TransactionType.JOURNAL,
            )
        if locked:
            queryset = queryset.select_for_update()
        return get_object_or_404(queryset, pk=self.kwargs["pk"])

    def history(self):
        queryset = self.target.section_179_reviews if self.capital else self.target.book_reporting_reviews
        return queryset.filter(business=self.request.business).select_related("actor").order_by("-pk")

    def get(self, request, *args, **kwargs):
        self.target = self.get_target()
        return super().get(request, *args, **kwargs)

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        lock_equipment_business(request.business)
        try:
            posting_id = int(request.POST.get("posting") or 0)
        except (TypeError, ValueError):
            posting_id = 0
        if self.capital and posting_id:
            # Match the purchase locking order when there is a Ledger source.
            Transaction.objects.filter(
                business=request.business, asset_id=self.kwargs["pk"], pk=posting_id,
            ).select_for_update().first()
        self.target = self.get_target(locked=True)
        return super().post(request, *args, **kwargs)

    def get_initial(self):
        snapshot = Section179Review.context_for(self.target) if self.capital else VehicleTaxClassification.context_for(self.target)
        latest = self.history().first()
        return {
            "version": hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest(),
            "revision": latest.pk if latest else None,
        }

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        form.instance.business = self.request.business
        if self.capital:
            form.instance.asset = self.target
            ids = self.claim["supporting_posting_ids"] if self.claim else ()
            form.fields["posting"].queryset = Transaction.objects.filter(
                business=self.request.business, asset=self.target, pk__in=ids,
            ).select_related("subcategory").order_by("-date", "-pk")
        else:
            form.instance.posting = self.target
        return form

    @cached_property
    def claim(self):
        return section179_asset_details(business=self.request.business, asset=self.target)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(
            target=self.target, capital=self.capital, history=self.history()[:10], **kwargs,
        )
        if self.capital:
            date = self.target.placed_in_service_date or self.target.purchase_date
            origin_year = self.request.GET.get("year", "")
            year = int(origin_year) if origin_year.isascii() and origin_year.isdecimal() and len(origin_year) == 4 else date.year
            if self.request.GET.get("from") == "equipment":
                cancel_url = reverse("moneypro_equipment:asset_detail", args=[self.target.pk], query={
                    "tab": "depreciation", "year": year,
                })
            else:
                cancel_url = reverse("reports:tax_review", query={"year": year})
            context.update(section179_claim=self.claim, cancel_url=cancel_url)
        return context

    def form_valid(self, form):
        if any(form.cleaned_data[field] != form.initial[field] for field in ("version", "revision")):
            form.add_error(None, "The source record or decision changed. Reload before submitting.")
            return self.form_invalid(form)
        review = form.save(commit=False)
        review.actor = self.request.user
        try:
            review.save()
        except ValidationError as error:
            form.add_error(None, ValidationError(error.messages))
            return self.form_invalid(form)
        messages.success(self.request, "Reporting decision recorded. Check Tax Review for any conflicting evidence.")
        year = review.service_date.year if self.capital else self.target.date.year
        return redirect(reverse("reports:tax_review", query={"year": year}))
