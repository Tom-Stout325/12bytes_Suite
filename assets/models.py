from __future__ import annotations

import os
import string
import uuid
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models, router, transaction
from django.utils import timezone
from django.utils.text import slugify

from core.models import BusinessOwnedModelMixin


def normalize_aircraft_model_name(value: str) -> str:
    """Normalize harmless aircraft-model formatting without fuzzy matching."""
    value = " ".join((value or "").strip().lower().split())
    if value.startswith("dji "):
        value = value[4:]
    return slugify(value)


def asset_receipt_upload_to(instance: "Asset", filename: str) -> str:
    """
    Upload path for asset receipts.

    Example:
      assets/<business_id>/<asset_uuid>/<filename>
    """
    base, ext = os.path.splitext(filename)
    ext = ext.lower()[:10]
    safe_name = f"{base[:80]}{ext}"
    return f"assets/{instance.business_id}/{instance.uid}/{safe_name}"


class AssetType(BusinessOwnedModelMixin):
    """Business-owned asset type list, such as Drone, Controller, Computer, etc."""

    name = models.CharField(max_length=80)
    slug = models.SlugField(max_length=100, blank=True)
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["sort_order", "name"]
        constraints = [
            models.UniqueConstraint(fields=["business", "slug"], name="uniq_asset_type_business_slug"),
        ]
        indexes = [
            models.Index(fields=["business", "is_active"], name="assets_asse_busines_fb2138_idx"),
        ]

    def __str__(self) -> str:
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            base = slugify(self.name) or "asset-type"
            slug = base
            i = 2
            qs = AssetType.objects.filter(business=self.business, slug=slug)
            if self.pk:
                qs = qs.exclude(pk=self.pk)
            while qs.exists():
                slug = f"{base}-{i}"
                i += 1
                qs = AssetType.objects.filter(business=self.business, slug=slug)
                if self.pk:
                    qs = qs.exclude(pk=self.pk)
            self.slug = slug
        return super().save(*args, **kwargs)


class AircraftModel(BusinessOwnedModelMixin):
    """A tenant-owned canonical aircraft model shared by physical equipment."""

    manufacturer = models.CharField(max_length=100, blank=True)
    name = models.CharField(max_length=150)
    normalized_name = models.SlugField(max_length=180, editable=False)
    dji_model_code = models.PositiveSmallIntegerField(null=True, blank=True)
    aliases = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["manufacturer", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["business", "normalized_name"],
                name="uniq_aircraft_model_business_name",
            ),
            models.UniqueConstraint(
                fields=["business", "dji_model_code"],
                condition=models.Q(dji_model_code__isnull=False),
                name="uniq_aircraft_model_business_dji_code",
            ),
        ]

    def __str__(self) -> str:
        return " ".join(part for part in (self.manufacturer, self.name) if part)

    def clean(self):
        super().clean()
        if not isinstance(self.aliases, list) or not all(isinstance(value, str) for value in self.aliases):
            raise ValidationError({"aliases": "Aliases must be a list of text values."})

    def save(self, *args, **kwargs):
        self.normalized_name = normalize_aircraft_model_name(self.name)
        return super().save(*args, **kwargs)


class Asset(BusinessOwnedModelMixin):
    class DepreciationMethod(models.TextChoices):
        MACRS_5 = "macrs_5", "MACRS 5-Year"
        MACRS_7 = "macrs_7", "MACRS 7-Year"
        STRAIGHT_LINE = "straight_line", "Straight Line"
        SECTION_179 = "section_179", "Section 179"

    class LegalOwnership(models.TextChoices):
        UNSPECIFIED = "", "Unspecified"
        BUSINESS = "business", "Business-owned"
        PERSONAL = "personal", "Personally owned"
        LEASED = "leased", "Leased"
        RENTED = "rented", "Rented"
        BORROWED = "borrowed", "Borrowed"
        OTHER = "other", "Other"

    class AcquisitionCondition(models.TextChoices):
        UNSPECIFIED = "", "Unspecified"
        NEW = "new", "New"
        USED = "used", "Used"
        REFURBISHED = "refurbished", "Refurbished"

    uid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)

    name = models.CharField(max_length=255)
    manufacturer = models.CharField(max_length=100, blank=True)
    model = models.CharField(max_length=150, blank=True)
    serial_number = models.CharField(max_length=100, blank=True)
    normalized_serial_number = models.CharField(max_length=200, blank=True, editable=False)
    faa_registration = models.CharField(
        "FAA Registration",
        max_length=100,
        blank=True,
        help_text="FAA aircraft registration number, if applicable.",
    )
    asset_type = models.ForeignKey(
        AssetType,
        on_delete=models.PROTECT,
        related_name="assets",
    )
    is_active = models.BooleanField(default=True)
    is_flightplan_equipment = models.BooleanField(
        default=False,
        help_text="Include this equipment in FlightPlan equipment management.",
    )
    aircraft_model = models.ForeignKey(
        AircraftModel,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="equipment",
    )
    drone_model = models.ForeignKey(
        "drones.DroneModel",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="equipment",
    )

    model_year = models.PositiveSmallIntegerField(
        null=True, blank=True, validators=[MinValueValidator(1), MaxValueValidator(9999)],
    )
    legal_ownership_type = models.CharField(max_length=12, choices=LegalOwnership.choices, blank=True, default="")
    business_use_percentage = models.DecimalField(
        max_digits=5, decimal_places=2, null=True, blank=True,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
        help_text="Informational only. This does not affect deductions or reports.",
    )
    acquisition_condition = models.CharField(max_length=12, choices=AcquisitionCondition.choices, blank=True, default="")
    purchase_contact = models.ForeignKey(
        "ledger.Contact", on_delete=models.PROTECT, related_name="equipment_purchases",
        null=True, blank=True, verbose_name="Seller contact",
    )
    seller_name = models.CharField("Other seller name", max_length=255, blank=True)
    warranty_expiration = models.DateField(null=True, blank=True)

    purchase_date = models.DateField()
    placed_in_service_date = models.DateField(blank=True, null=True)

    purchase_price = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))

    useful_life_years = models.PositiveSmallIntegerField(default=5)
    depreciation_method = models.CharField(
        max_length=50,
        choices=DepreciationMethod.choices,
        default=DepreciationMethod.MACRS_5,
        blank=True,
    )
    section_179_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="If using Section 179, enter the amount elected for immediate deduction.",
    )

    receipt = models.FileField(upload_to=asset_receipt_upload_to, blank=True, null=True)

    disposed_date = models.DateField(blank=True, null=True)
    disposal_price = models.DecimalField(max_digits=12, decimal_places=2, blank=True, null=True)

    notes = models.TextField(blank=True)

    created_at = models.DateTimeField(default=timezone.now, editable=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-purchase_date", "name"]
        indexes = [
            models.Index(fields=["business", "asset_type"], name="assets_asse_busines_624ed1_idx"),
            models.Index(fields=["business", "is_active"], name="assets_asse_busines_620d2e_idx"),
            models.Index(fields=["business", "purchase_date"], name="assets_asse_busines_067ce9_idx"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["business", "normalized_serial_number"],
                condition=~models.Q(normalized_serial_number=""),
                name="uniq_asset_business_normalized_serial",
            ),
            models.CheckConstraint(
                condition=models.Q(business_use_percentage__isnull=True)
                | models.Q(business_use_percentage__gte=0, business_use_percentage__lte=100),
                name="asset_business_use_percentage_range",
            ),
            models.CheckConstraint(
                condition=models.Q(model_year__isnull=True) | models.Q(model_year__range=(1, 9999)),
                name="asset_model_year_range",
            ),
            models.CheckConstraint(
                condition=models.Q(legal_ownership_type__in=["", "business", "personal", "leased", "rented", "borrowed", "other"]),
                name="asset_legal_ownership_choice",
            ),
            models.CheckConstraint(
                condition=models.Q(acquisition_condition__in=["", "new", "used", "refurbished"]),
                name="asset_acquisition_condition_choice",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.name}"

    ACTIVE = models.Q(is_active=True, disposed_date__isnull=True)
    INACTIVE = models.Q(is_active=False, disposed_date__isnull=True)
    DISPOSED = models.Q(disposed_date__isnull=False)

    @property
    def currently_active(self):
        return self.is_active and self.disposed_date is None

    @property
    def status_label(self):
        if self.disposed_date is not None:
            return "Disposed"
        return "Active" if self.is_active else "Inactive"

    @property
    def in_service(self) -> bool:
        return bool(self.placed_in_service_date)

    @property
    def basis(self) -> Decimal:
        return self.purchase_price or Decimal("0.00")

    def vehicle_is_linked(self):
        from vehicles.models import Vehicle

        return Vehicle.objects.filter(asset_id=self.pk).exists()

    def validate_purchase_contact(self):
        if self.purchase_contact_id and self.purchase_contact.business_id != self.business_id:
            raise ValidationError({"purchase_contact": "Select a seller contact for this business."})

    def clean(self):
        if self.disposed_date is not None:
            self.is_active = False
        self.validate_purchase_contact()
        self.serial_number = (self.serial_number or "").strip()
        self.normalized_serial_number = self.serial_number.casefold()
        self.faa_registration = (self.faa_registration or "").strip().upper()
        if self.asset_type_id and self.business_id and self.asset_type.business_id != self.business_id:
            raise ValidationError({"asset_type": "Select an asset type for this business."})
        if self.aircraft_model_id and self.business_id and self.aircraft_model.business_id != self.business_id:
            raise ValidationError({"aircraft_model": "Select an aircraft model for this business."})
        if self.business_id and self.normalized_serial_number:
            duplicate = Asset.objects.filter(
                business_id=self.business_id,
                normalized_serial_number=self.normalized_serial_number,
            )
            if self.pk:
                duplicate = duplicate.exclude(pk=self.pk)
            if duplicate.exists():
                raise ValidationError({"serial_number": "This serial number already exists for this business."})

    def save(self, *args, **kwargs):
        self.validate_purchase_contact()
        if self.pk and (self.depreciation_method == self.DepreciationMethod.SECTION_179 or self.section_179_amount):
            if self.vehicle_is_linked():
                raise ValidationError("Vehicle depreciation treatment is managed through Vehicles.")
        self.serial_number = (self.serial_number or "").strip()
        self.normalized_serial_number = self.serial_number.casefold()
        self.faa_registration = (self.faa_registration or "").strip().upper()
        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            update_fields = set(update_fields)
            if "serial_number" in update_fields:
                update_fields.add("normalized_serial_number")
            kwargs["update_fields"] = update_fields

        writes_disposal = update_fields is None or "disposed_date" in update_fields
        writes_active = update_fields is None or "is_active" in update_fields
        if writes_disposal and self.disposed_date is not None:
            self.is_active = False
            if update_fields is not None:
                update_fields.add("is_active")
        elif self.pk and (writes_disposal or (writes_active and self.is_active)):
            # A partial activation must respect the stored date. Clearing a legacy
            # disposal must never carry a stale True flag into active inventory.
            using = kwargs.get("using") or router.db_for_write(type(self), instance=self)
            with transaction.atomic(using=using):
                previous = Asset.objects.using(using).select_for_update().filter(
                    business_id=self.business_id, pk=self.pk,
                ).values("disposed_date", "is_active").first()
                if previous and previous["disposed_date"] is not None:
                    if not writes_disposal or not writes_active or previous["is_active"]:
                        self.is_active = False
                        if update_fields is not None:
                            update_fields.add("is_active")
                return super().save(*args, **kwargs)
        return super().save(*args, **kwargs)


ROAD_IDENTIFIER_CASE = str.maketrans(string.ascii_lowercase, string.ascii_uppercase)


def normalize_road_identifier(value):
    return (value or "").strip().translate(ROAD_IDENTIFIER_CASE)


def vin_matches_suffix(vin, suffix):
    vin = normalize_road_identifier(vin)
    suffix = normalize_road_identifier(suffix)
    return not (vin and suffix) or vin.endswith(suffix)


class AssetRoadDetails(BusinessOwnedModelMixin):
    asset = models.OneToOneField(Asset, on_delete=models.CASCADE, related_name="road_details")
    vin = models.CharField("VIN", max_length=100, blank=True)
    registration_number = models.CharField("Road registration number", max_length=40, blank=True)
    registration_jurisdiction = models.CharField(max_length=100, blank=True)

    def clean(self):
        if self.asset_id and self.asset.business_id != self.business_id:
            raise ValidationError("Select equipment for this business.")
        vehicle = getattr(self.asset, "vehicle", None) if self.asset_id else None
        if vehicle:
            if not vin_matches_suffix(self.vin, vehicle.vin_last6):
                raise ValidationError({"vin": "The VIN must match the suffix recorded in Vehicles."})
            if self.registration_number:
                raise ValidationError({"registration_number": "Edit the plate in Vehicles."})

    def save(self, *args, **kwargs):
        self.vin = normalize_road_identifier(self.vin)
        self.registration_number = normalize_road_identifier(self.registration_number)
        self.registration_jurisdiction = self.registration_jurisdiction.strip()
        self.full_clean()
        return super().save(*args, **kwargs)
