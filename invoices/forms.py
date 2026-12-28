from __future__ import annotations

import re

from django import forms
from crispy_forms.helper import FormHelper
from crispy_forms.layout import Layout, Div, Field

from ledger.models import Job, Contact, SubCategory, Team
from .models import Invoice, InvoiceItem, validate_manual_invoice_number
from .services import get_next_invoice_number_preview


def job_invoice_number(job):
    match = re.fullmatch(r"(?:[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*-)?([0-9]{6})", job.job_number)
    if match and match[1][:2] == f"{job.job_year % 100:02d}":
        return match[1]
    return ""


class InvoiceForm(forms.ModelForm):
    class Meta:
        model = Invoice
        fields = [
            "invoice_number",
            "issue_date",
            "due_date",
            "contact",
            "job",
            "team",
            "location",
            "paid_date",
            "status",
            "memo",
          
        ]

        widgets = {
            "issue_date": forms.DateInput(attrs={"type": "date", "class": "form-control"}),
            "due_date": forms.DateInput(attrs={"type": "date", "class": "form-control"}),
            "paid_date": forms.DateInput(attrs={"type": "date", "class": "form-control"}),
            "memo": forms.Textarea(attrs={"rows": 3}),
       
        }

    def __init__(self, *args, business, origin=None, **kwargs):
        self.business = business
        super().__init__(*args, **kwargs)

        self.fields["contact"].queryset = Contact.objects.filter(business=business, is_customer=True).order_by("display_name")
        self.fields["job"].queryset = Job.objects.filter(business=business).order_by("-job_year", "job_number", "label")
        self.fields["team"].queryset = Team.objects.filter(business=business, is_active=True).order_by("sort_order", "name")
        self.fields["status"].disabled = True
        self.fields["paid_date"].disabled = True  # controlled by Mark Paid

        number = self.fields["invoice_number"]
        number.required = origin is not None
        if origin:
            proposed = job_invoice_number(origin)
            self.initial["invoice_number"] = proposed
            number.help_text = (
                "From the job number. For another invoice, enter a different unused six-digit number."
                if proposed else "This job has no standard YYNNNN number. Enter an unused six-digit invoice number."
            )
        else:
            number.widget.attrs["placeholder"] = get_next_invoice_number_preview(
                business=business, issue_date=self.initial.get("issue_date") or self.instance.issue_date,
            )
            number.help_text = "Leave blank to auto-assign the next number, or enter an unused number."

        self.helper = FormHelper()
        self.helper.form_tag = False
        self.helper.layout = Layout(
            Div(
                Div(Field("invoice_number"), css_class="col-12 col-md-4"),
                Div(Field("issue_date"), css_class="col-6 col-md-4"),
                Div(Field("due_date"), css_class="col-6 col-md-4"),
                css_class="row g-2",
            ),
            Div(
                Div(Field("contact"), css_class="col-12 col-md-6"),
                Div(Field("job"), css_class="col-12 col-md-6"),
                css_class="row g-2",
            ),
            Div(
                Div(Field("team"), css_class="col-12 col-md-4"),
                Div(Field("location"), css_class="col-12 col-md-4"),
                Div(Field("status"), css_class="col-6 col-md-2"),
                Div(Field("paid_date"), css_class="col-6 col-md-2"),
                css_class="row g-2",
            ),
            Field("memo"),
   
        )

    def clean(self):
        data = super().clean()
        job, contact = data.get("job"), data.get("contact")
        if job and job.client_id and contact and job.client_id != contact.pk:
            self.add_error("contact", "Select the client assigned to this job.")
        if self.instance.pk and job and job.pk != self.instance.job_id:
            trips = self.instance.mileage_entries.filter(business=self.business, job__isnull=False)
            if trips.exclude(job_id=job.pk).exists():
                self.add_error("job", "Review the linked mileage before changing the invoice job.")
        number = data.get("invoice_number")
        if number and data.get("issue_date"):
            try:
                validate_manual_invoice_number(business=self.business, issue_date=data["issue_date"],
                                               invoice_number=number, exclude_pk=self.instance.pk)
            except forms.ValidationError as exc:
                self.add_error("invoice_number", exc)
        return data


class InvoiceItemForm(forms.ModelForm):
    class Meta:
        model = InvoiceItem
        fields = ["description", "subcategory", "qty", "unit_price", "sort_order"]

    def __init__(self, *args, business, **kwargs):
        self.business = business
        super().__init__(*args, **kwargs)

        self.fields["subcategory"].queryset = SubCategory.objects.filter(business=business).order_by("name")

        # Bootstrap-friendly widgets
        for name, field in self.fields.items():
            if isinstance(field.widget, forms.TextInput):
                field.widget.attrs.setdefault("class", "form-control")
            elif isinstance(field.widget, forms.NumberInput):
                field.widget.attrs.setdefault("class", "form-control")
            elif isinstance(field.widget, forms.Select):
                field.widget.attrs.setdefault("class", "form-select")
