from __future__ import annotations

from django import forms

from assets.models import Asset, AssetType


class AssetTypeForm(forms.ModelForm):
    class Meta:
        model = AssetType
        fields = ["name", "is_active", "sort_order"]
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g., Camera, Travel Trailer"}),
            "is_active": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "sort_order": forms.NumberInput(attrs={"class": "form-control", "min": "0"}),
        }


class AssetForm(forms.ModelForm):
    class Meta:
        model = Asset
        fields = [
            "name",
            "asset_type",
            "manufacturer",
            "model",
            "serial_number",
            "faa_registration",
            "is_active",
            "is_flightplan_equipment",
            "purchase_date",
            "placed_in_service_date",
            "purchase_price",
            "useful_life_years",
            "depreciation_method",
            "section_179_amount",
            "receipt",
            "disposed_date",
            "disposal_price",
            "notes",
        ]
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g., DJI Air 3S"}),
            "asset_type": forms.Select(attrs={"class": "form-select"}),
            "manufacturer": forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g., DJI"}),
            "model": forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g., Mavic 4 Pro"}),
            "serial_number": forms.TextInput(attrs={"class": "form-control"}),
            "faa_registration": forms.TextInput(attrs={"class": "form-control"}),
            "is_active": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "is_flightplan_equipment": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "purchase_date": forms.DateInput(attrs={"class": "form-control", "type": "date"}),
            "placed_in_service_date": forms.DateInput(attrs={"class": "form-control", "type": "date"}),
            "purchase_price": forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
            "useful_life_years": forms.NumberInput(attrs={"class": "form-control", "min": "1"}),
            "depreciation_method": forms.Select(attrs={"class": "form-select"}),
            "section_179_amount": forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
            # Hidden input – the template provides a drag/drop UI that triggers this field.
            "receipt": forms.ClearableFileInput(attrs={"class": "d-none", "accept": "image/*,application/pdf"}),
            "disposed_date": forms.DateInput(attrs={"class": "form-control", "type": "date"}),
            "disposal_price": forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
            "notes": forms.Textarea(attrs={"class": "form-control", "rows": 4, "placeholder": "Optional notes..."}),
        }

    def __init__(self, *args, **kwargs):
        business = kwargs.pop("business", None)
        general_equipment = kwargs.pop("general_equipment", False)
        super().__init__(*args, **kwargs)

        if general_equipment:
            for field in ("name", "manufacturer", "model"):
                if field in self.fields:
                    self.fields[field].widget.attrs.pop("placeholder", None)

        if business is not None:
            self.instance.business = business
            type_qs = AssetType.objects.filter(business=business, is_active=True).order_by("sort_order", "name")
            if self.instance and self.instance.pk and self.instance.asset_type_id:
                type_qs = AssetType.objects.filter(business=business).filter(
                    pk__in=list(type_qs.values_list("pk", flat=True)) + [self.instance.asset_type_id]
                ).order_by("sort_order", "name")
            self.fields["asset_type"].queryset = type_qs
        else:
            self.fields["asset_type"].queryset = AssetType.objects.none()

        for field in ("placed_in_service_date", "section_179_amount", "receipt", "disposed_date", "disposal_price", "notes"):
            if field in self.fields:
                self.fields[field].required = False


class PurchaseEquipmentForm(AssetForm):
    class Meta(AssetForm.Meta):
        fields = ["name", "asset_type", "manufacturer", "model", "serial_number", "is_flightplan_equipment"]


class AcquisitionSearchForm(forms.Form):
    start = forms.DateField(label="From date", required=False, widget=forms.DateInput(attrs={"type": "date"}))
    end = forms.DateField(label="Through date", required=False, widget=forms.DateInput(attrs={"type": "date"}))
    query = forms.CharField(label="Description or vendor", max_length=255, required=False)
    amount = forms.DecimalField(required=False, min_value=0, max_digits=12, decimal_places=2)

    def __init__(self, *args, business, **kwargs):
        from ledger.models import Category, SubCategory

        super().__init__(*args, **kwargs)
        self.fields["category"] = forms.ModelChoiceField(
            queryset=Category.objects.filter(business=business), required=False,
        )
        self.fields["subcategory"] = forms.ModelChoiceField(
            queryset=SubCategory.objects.filter(business=business), required=False,
        )
        for field in self.fields.values():
            field.widget.attrs["class"] = "form-select" if isinstance(field.widget, forms.Select) else "form-control"

    def clean(self):
        cleaned = super().clean()
        start, end = cleaned.get("start"), cleaned.get("end")
        if start and end and start > end:
            self.add_error("end", "Choose an end date on or after the start date.")
        return cleaned

    def filter_purchases(self, queryset):
        from django.db.models import Q

        for field, lookup in (
            ("start", "date__gte"), ("end", "date__lte"), ("amount", "amount"),
            ("category", "category"), ("subcategory", "subcategory"),
        ):
            if self.cleaned_data.get(field) is not None:
                queryset = queryset.filter(**{lookup: self.cleaned_data[field]})
        if query := self.cleaned_data.get("query"):
            queryset = queryset.filter(Q(description__icontains=query) | Q(contact__display_name__icontains=query))
        return queryset
