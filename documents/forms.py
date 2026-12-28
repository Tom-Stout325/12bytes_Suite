from __future__ import annotations

from django import forms
from django.forms.models import BaseModelFormSet, modelformset_factory

from .models import DroneIncidentReport, GeneralDocument, JobDocument, SOPDocument


class DateInput(forms.DateInput):
    input_type = "date"


class DroneIncidentReportForm(forms.ModelForm):
    class Meta:
        model = DroneIncidentReport
        fields = [
            "report_date", "reported_by", "contact", "role",
            "event_date", "event_time", "location", "event_type", "description",
            "injuries", "injury_details", "damage", "damage_cost", "damage_desc",
            "drone_model", "registration", "controller", "payload", "battery",
            "weather", "wind", "temperature", "lighting",
            "witnesses", "witness_details",
            "emergency", "agency_response", "scene_action", "faa_report", "faa_ref",
            "cause", "notes", "signature", "sign_date",
        ]
        widgets = {
            "report_date": DateInput(attrs={"class": "form-control"}, format="%Y-%m-%d"),
            "event_date": DateInput(attrs={"class": "form-control"}, format="%Y-%m-%d"),
            "event_time": forms.TimeInput(attrs={"class": "form-control", "type": "time"}),
            "sign_date": DateInput(attrs={"class": "form-control"}, format="%Y-%m-%d"),
            "description": forms.Textarea(attrs={"class": "form-control", "rows": 4}),
            "injury_details": forms.Textarea(attrs={"class": "form-control", "rows": 3}),
            "damage_desc": forms.Textarea(attrs={"class": "form-control", "rows": 3}),
            "witness_details": forms.Textarea(attrs={"class": "form-control", "rows": 3}),
            "agency_response": forms.Textarea(attrs={"class": "form-control", "rows": 3}),
            "scene_action": forms.Textarea(attrs={"class": "form-control", "rows": 3}),
            "cause": forms.Textarea(attrs={"class": "form-control", "rows": 3}),
            "notes": forms.Textarea(attrs={"class": "form-control", "rows": 3}),
            "damage_cost": forms.NumberInput(attrs={"class": "form-control", "step": "0.01", "min": "0"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            if isinstance(field.widget, (forms.CheckboxInput,)):
                field.widget.attrs.setdefault("class", "form-check-input")
            else:
                existing = field.widget.attrs.get("class", "")
                if "form-control" not in existing and "form-select" not in existing:
                    field.widget.attrs["class"] = f"{existing} form-control".strip()

        optional_fields = [
            "injury_details", "damage_cost", "damage_desc", "controller", "payload", "battery",
            "weather", "wind", "temperature", "lighting", "witness_details", "agency_response",
            "scene_action", "faa_ref", "cause", "notes",
        ]
        for field_name in optional_fields:
            self.fields[field_name].required = False


class SOPDocumentForm(forms.ModelForm):
    class Meta:
        model = SOPDocument
        fields = ["title", "description", "file"]
        widgets = {
            "title": forms.TextInput(attrs={"class": "form-control"}),
            "description": forms.Textarea(attrs={"class": "form-control", "rows": 4}),
            "file": forms.ClearableFileInput(attrs={"class": "form-control"}),
        }


class GeneralDocumentForm(forms.ModelForm):
    class Meta:
        model = GeneralDocument
        fields = ["title", "category", "description", "file"]
        widgets = {
            "title": forms.TextInput(attrs={"class": "form-control"}),
            "category": forms.Select(attrs={"class": "form-select"}),
            "description": forms.Textarea(attrs={"class": "form-control", "rows": 4}),
            "file": forms.ClearableFileInput(attrs={"class": "form-control"}),
        }


class JobDocumentForm(forms.ModelForm):
    class Meta:
        model = JobDocument
        fields = ["title", "document_type", "file"]
        widgets = {
            "title": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "Optional document title"}
            ),
            "document_type": forms.Select(attrs={"class": "form-select"}),
            "file": forms.ClearableFileInput(
                attrs={
                    "class": "form-control",
                    "accept": ".pdf,.png,.jpg,.jpeg,.webp,.gif,.txt,.csv,.doc,.docx,.xls,.xlsx",
                }
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["title"].required = False
        self.fields["document_type"].required = False
        self.fields["file"].required = False
        if self.instance and self.instance.pk:
            self.fields["file"].disabled = True

    def clean(self):
        cleaned = super().clean()
        title = (cleaned.get("title") or "").strip()
        uploaded_file = cleaned.get("file")
        document_type = cleaned.get("document_type") or JobDocument.DocumentType.OTHER
        cleaned["document_type"] = document_type

        if not self.instance.pk and (title or uploaded_file) and not uploaded_file:
            self.add_error("file", "Select a file for this document.")
        return cleaned


class JobDocumentFormSet(BaseModelFormSet):
    def __init__(self, *args, job=None, business=None, **kwargs):
        self.job = job
        self.business = business
        self.saved_uploads = []
        super().__init__(*args, **kwargs)

    def save_new(self, form, commit=True):
        if not (form.cleaned_data.get("file") or (form.cleaned_data.get("title") or "").strip()):
            return None
        obj = form.save(commit=False)
        obj.job = self.job
        obj.business = self.business
        if commit:
            obj.save()
            if obj.file:
                self.saved_uploads.append((obj.file.storage, obj.file.name))
        return obj

    def save_existing(self, form, instance, commit=True):
        obj = form.save(commit=False)
        obj.job = self.job
        obj.business = self.business
        if commit:
            obj.save()
        return obj


JobDocumentFormSet = modelformset_factory(
    JobDocument,
    form=JobDocumentForm,
    formset=JobDocumentFormSet,
    extra=1,
    can_delete=True,
)
