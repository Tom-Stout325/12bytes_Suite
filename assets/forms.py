from __future__ import annotations

from django import forms

from assets.models import Asset, AssetType


class FlightPlanSelectionForm(forms.Form):
    equipment = forms.ModelMultipleChoiceField(queryset=Asset.objects.none())

    def __init__(self, *args, candidates, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["equipment"].queryset = candidates


class AssetTypeForm(forms.ModelForm):
    class Meta:
        model = AssetType
        fields = ["name", "is_active", "sort_order"]
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g., Camera, Travel Trailer"}),
            "is_active": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "sort_order": forms.NumberInput(attrs={"class": "form-control", "min": "0"}),
        }


class EquipmentStatusForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.disposed_date:
            self.initial["is_active"] = False
            self.instance.is_active = False

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("disposed_date") and "is_active" in cleaned:
            cleaned["is_active"] = False
        return cleaned


class AssetForm(EquipmentStatusForm):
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


class EquipmentAssetForm(AssetForm):
    vin = forms.CharField(label="VIN", required=False, max_length=100)
    registration_number = forms.CharField(label="Road registration number", required=False, max_length=40)
    registration_jurisdiction = forms.CharField(required=False, max_length=100)

    road_fields = ("vin", "registration_number", "registration_jurisdiction")
    ownership_fields = (
        "legal_ownership_type", "business_use_percentage", "acquisition_condition",
        "purchase_contact", "seller_name", "warranty_expiration",
    )

    class Meta(AssetForm.Meta):
        fields = [*AssetForm.Meta.fields, "model_year", "legal_ownership_type", "business_use_percentage",
                  "acquisition_condition", "purchase_contact", "seller_name", "warranty_expiration"]
        widgets = {
            **AssetForm.Meta.widgets,
            "warranty_expiration": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
        }

    def __init__(self, *args, **kwargs):
        from ledger.models import Contact

        can_manage = kwargs.pop("can_manage", True)
        super().__init__(*args, **kwargs)
        if not can_manage:
            self.fields.pop("is_active")
        business = self.instance.business if self.instance.business_id else None
        self.fields["purchase_contact"].queryset = Contact.objects.filter(business=business).order_by("display_name", "pk")
        self.vehicle = getattr(self.instance, "vehicle", None) if self.instance.pk else None
        if self.vehicle and self.vehicle.business_id != self.instance.business_id:
            self.vehicle = None
        self.road = getattr(self.instance, "road_details", None) if self.instance.pk else None
        if self.road and self.road.business_id != self.instance.business_id:
            self.road = None
        for name in self.road_fields:
            if self.road:
                self.initial[name] = getattr(self.road, name)
        if self.vehicle:
            for name in ("model_year", "registration_number", "depreciation_method", "useful_life_years", "section_179_amount"):
                self.fields.pop(name)
        for name in ("model_year", *self.ownership_fields, *self.road_fields):
            if field := self.fields.get(name):
                field.widget.attrs["class"] = "form-select" if isinstance(field.widget, forms.Select) else "form-control"

    def clean_vin(self):
        from assets.models import normalize_road_identifier, vin_matches_suffix

        vin = normalize_road_identifier(self.cleaned_data["vin"])
        if self.vehicle and not vin_matches_suffix(vin, self.vehicle.vin_last6):
            raise forms.ValidationError("The VIN must match the suffix recorded in Vehicles.")
        return vin

    def identification_fields(self):
        return [self[name] for name in ("name", "asset_type", "manufacturer", "model", "model_year",
                                        "serial_number", "faa_registration") if name in self.fields]

    def acquisition_fields(self):
        return [self[name] for name in ("purchase_date", "purchase_price", "placed_in_service_date",
                                        *self.ownership_fields)]

    def road_detail_fields(self):
        return [self[name] for name in self.road_fields if name in self.fields]

    def show_road_details(self):
        return self.road or self.vehicle or any(
            field.value() or field.errors for field in self.road_detail_fields()
        )

    def save(self, commit=True):
        from assets.models import AssetRoadDetails

        asset = super().save(commit=commit)
        if commit:
            values = {name: self.cleaned_data[name] for name in self.road_fields if name in self.cleaned_data}
            if self.road or any(values.values()):
                road = self.road or AssetRoadDetails(asset=asset, business=asset.business)
                for name, value in values.items():
                    setattr(road, name, value)
                road.save()
        return asset


class VehicleEquipmentLinkForm(forms.Form):
    asset = forms.ModelChoiceField(
        label="Existing equipment", queryset=Asset.objects.none(),
        widget=forms.Select(attrs={"class": "form-select"}),
    )

    def __init__(self, *args, business, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["asset"].queryset = Asset.objects.filter(
            business=business, vehicle__isnull=True,
        ).order_by("name", "pk")


class VehicleEquipmentRegisterForm(AssetForm):
    class Meta(AssetForm.Meta):
        fields = ["asset_type", "purchase_date", "purchase_price"]


class VehicleEquipmentUnlinkForm(forms.Form):
    asset_id = forms.IntegerField(widget=forms.HiddenInput)
    confirm = forms.BooleanField(label="Unlink this vehicle and equipment record")
