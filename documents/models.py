from __future__ import annotations

import os
import zipfile

from django.core.exceptions import ValidationError
from django.db import models, transaction as db_transaction
from django.utils.text import get_valid_filename

from core.models import BusinessOwnedModelMixin


JOB_DOCUMENT_MAX_BYTES = 25 * 1024 * 1024
JOB_DOCUMENT_ALLOWED_EXTENSIONS = {
    ".pdf", ".png", ".jpg", ".jpeg", ".webp", ".gif",
    ".txt", ".csv", ".doc", ".docx", ".xls", ".xlsx",
}


def validate_job_document_file(value):
    if not value:
        return

    filename = os.path.basename(value.name or "")
    extension = os.path.splitext(filename)[1].lower()
    if extension not in JOB_DOCUMENT_ALLOWED_EXTENSIONS:
        raise ValidationError("This file type is not allowed for job documents.")
    if value.size > JOB_DOCUMENT_MAX_BYTES:
        raise ValidationError("Job documents must be 25 MB or smaller.")

    try:
        header = value.read(16)
        value.seek(0)
    except (AttributeError, OSError):
        raise ValidationError("The uploaded file could not be inspected safely.")

    signatures = {
        ".pdf": header.startswith(b"%PDF"),
        ".png": header.startswith(b"\x89PNG\r\n\x1a\n"),
        ".jpg": header.startswith(b"\xff\xd8\xff"),
        ".jpeg": header.startswith(b"\xff\xd8\xff"),
        ".webp": header.startswith(b"RIFF") and header[8:12] == b"WEBP",
        ".gif": header.startswith((b"GIF87a", b"GIF89a")),
        ".doc": header.startswith(b"\xd0\xcf\x11\xe0"),
        ".xls": header.startswith(b"\xd0\xcf\x11\xe0"),
        ".docx": header.startswith(b"PK\x03\x04"),
        ".xlsx": header.startswith(b"PK\x03\x04"),
    }
    if extension in signatures and not signatures[extension]:
        raise ValidationError("The uploaded file does not match its file extension.")

    if extension in {".docx", ".xlsx"}:
        try:
            value.seek(0)
            with zipfile.ZipFile(value) as archive:
                if any(name.lower().endswith("vbaproject.bin") for name in archive.namelist()):
                    raise ValidationError("Macro-enabled Office documents are not allowed.")
        except (zipfile.BadZipFile, OSError):
            raise ValidationError("The uploaded Office document is not a valid file.")
        finally:
            value.seek(0)

    if extension in {".txt", ".csv"}:
        value.seek(0)
        sample = value.read(4096)
        value.seek(0)
        if b"\x00" in sample:
            raise ValidationError("Binary content is not allowed for text documents.")


class DroneIncidentReport(BusinessOwnedModelMixin):
    report_date = models.DateField()
    reported_by = models.CharField(max_length=100)
    contact = models.CharField(max_length=100)
    role = models.CharField(max_length=100)

    event_date = models.DateField()
    event_time = models.TimeField()
    location = models.CharField(max_length=200)
    event_type = models.CharField(max_length=50)
    description = models.TextField()
    injuries = models.BooleanField(default=False)
    injury_details = models.TextField(blank=True)
    damage = models.BooleanField(default=False)
    damage_cost = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    damage_desc = models.TextField(blank=True)

    drone_model = models.CharField(max_length=100)
    registration = models.CharField(max_length=100)
    controller = models.CharField(max_length=100, blank=True)
    payload = models.CharField(max_length=100, blank=True)
    battery = models.CharField(max_length=50, blank=True)

    weather = models.CharField(max_length=100, blank=True)
    wind = models.CharField(max_length=50, blank=True)
    temperature = models.CharField(max_length=50, blank=True)
    lighting = models.CharField(max_length=100, blank=True)

    witnesses = models.BooleanField(default=False)
    witness_details = models.TextField(blank=True)

    emergency = models.BooleanField(default=False)
    agency_response = models.TextField(blank=True)
    scene_action = models.TextField(blank=True)
    faa_report = models.BooleanField(default=False)
    faa_ref = models.CharField(max_length=100, blank=True)

    cause = models.TextField(blank=True)
    notes = models.TextField(blank=True)
    signature = models.CharField(max_length=100)
    sign_date = models.DateField()

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "flightplan_droneincidentreport"
        ordering = ["-report_date", "-id"]
        indexes = [
            models.Index(fields=["business", "report_date"], name="flightplan__busines_9242cd_idx"),
            models.Index(fields=["business", "event_date"], name="flightplan__busines_1da949_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.report_date:%m/%d/%Y} - {self.reported_by}"

    def clean(self):
        super().clean()
        if self.injuries and not self.injury_details.strip():
            raise ValidationError({"injury_details": "Add injury details when injuries are selected."})
        if self.damage and not self.damage_desc.strip():
            raise ValidationError({"damage_desc": "Add damage details when damage is selected."})


class SOPDocument(BusinessOwnedModelMixin):
    title = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    file = models.FileField(upload_to="sop_docs/")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "flightplan_sopdocument"
        ordering = ["title"]
        indexes = [models.Index(fields=["business", "title"], name="flightplan__busines_71b715_idx")]

    def __str__(self) -> str:
        return self.title


class GeneralDocument(BusinessOwnedModelMixin):
    class Category(models.TextChoices):
        INSURANCE = "Insurance", "Insurance"
        FAA_AIRSPACE_WAIVERS = "FAA Airspace Waivers", "FAA Airspace Waivers"
        FAA_OPERATIONAL_WAIVERS = "FAA Operational Waivers", "FAA Operational Waivers"
        REGISTRATIONS = "Registrations", "Drone Registrations"
        EVENT = "event", "Event Instructions"
        POLICIES = "Policies", "Policies"
        COMPLIANCE = "Compliance", "Compliance"
        LEGAL = "Legal", "Legal"
        OTHER = "Other", "Other"

    title = models.CharField(max_length=255)
    category = models.CharField(max_length=50, choices=Category.choices, default=Category.OTHER)
    description = models.TextField(blank=True)
    file = models.FileField(upload_to="general_documents/")
    uploaded_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "flightplan_generaldocument"
        ordering = ["title"]
        indexes = [
            models.Index(fields=["business", "category"], name="flightplan__busines_038bb6_idx"),
            models.Index(fields=["business", "uploaded_at"], name="flightplan__busines_33f045_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.title} ({self.get_category_display()})"


class JobDocument(BusinessOwnedModelMixin):
    class DocumentType(models.TextChoices):
        WAIVER = "waiver", "Waiver"
        AIRSPACE_AUTHORIZATION = "airspace_authorization", "Airspace Authorization"
        FLIGHT_PLAN = "flight_plan", "Flight Plan"
        CONOPS = "conops", "CONOPS"
        SITE_DIAGRAM = "site_diagram", "Site Diagram"
        CLIENT_INSTRUCTIONS = "client_instructions", "Client Instructions"
        INSURANCE = "insurance", "Insurance"
        OTHER = "other", "Other"

    job = models.ForeignKey("ledger.Job", on_delete=models.PROTECT, related_name="documents")
    title = models.CharField(max_length=255, blank=True)
    original_filename = models.CharField(max_length=255, editable=False)
    document_type = models.CharField(max_length=30, choices=DocumentType.choices, default=DocumentType.OTHER)
    file = models.FileField(upload_to="job_documents/%Y/%m/", validators=[validate_job_document_file])
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["uploaded_at", "id"]
        indexes = [
            models.Index(fields=["business", "job", "uploaded_at"], name="job_doc_business_job_date"),
        ]

    def clean(self):
        super().clean()
        if self.job_id and self.business_id and self.job.business_id != self.business_id:
            raise ValidationError({"job": "Job document does not belong to this business."})

    def save(self, *args, **kwargs):
        if self.job_id and not self.business_id:
            self.business_id = self.job.business_id
        if self.file and not self.original_filename:
            self.original_filename = get_valid_filename(os.path.basename(self.file.name or "document"))[:255]
        self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        storage = self.file.storage if self.file else None
        name = self.file.name if self.file else ""
        result = super().delete(*args, **kwargs)

        if storage and name:
            def remove_unreferenced_file():
                if (
                    JobDocument.objects.filter(file=name).exists()
                    or GeneralDocument.objects.filter(file=name).exists()
                    or SOPDocument.objects.filter(file=name).exists()
                ):
                    return
                storage.delete(name)

            db_transaction.on_commit(remove_unreferenced_file)
        return result

    def __str__(self):
        return self.title or self.original_filename or f"Job document {self.pk}"
