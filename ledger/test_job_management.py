import tempfile
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import CompanyProfile
from core.models import Business, BusinessMembership
from documents.models import JobDocument

from .models import Job, JobSpecialRequest


class JobManagementEnhancementTests(TestCase):
    def setUp(self):
        self.media_dir = tempfile.TemporaryDirectory()
        self.settings_override = override_settings(MEDIA_ROOT=self.media_dir.name)
        self.settings_override.enable()
        self.addCleanup(self.settings_override.disable)
        self.addCleanup(self.media_dir.cleanup)

        self.business = Business.objects.create(name="Job Planning Business")
        self.other_business = Business.objects.create(name="Other Job Business")
        self.user = get_user_model().objects.create_user("job-planning-owner", password="test-password")
        self.other_user = get_user_model().objects.create_user("other-job-owner", password="test-password")
        BusinessMembership.objects.create(
            business=self.business,
            user=self.user,
            role=BusinessMembership.Role.OWNER,
        )
        BusinessMembership.objects.create(
            business=self.other_business,
            user=self.other_user,
            role=BusinessMembership.Role.OWNER,
        )
        CompanyProfile.objects.create(
            business=self.business,
            created_by=self.user,
            company_name="Job Planning Business",
        )
        CompanyProfile.objects.create(
            business=self.other_business,
            created_by=self.other_user,
            company_name="Other Job Business",
        )
        self.contact = self._contact("Primary Customer", self.business)
        self.url = reverse("ledger:job_create")
        self.client.force_login(self.user)

    @staticmethod
    def _contact(name, business):
        from ledger.models import Contact

        return Contact.objects.create(business=business, display_name=name, is_customer=True)

    def job_data(self, *, special_total=1, special_initial=0, document_total=1, document_initial=0):
        data = {
            "label": "Survey Job",
            "client": self.contact.pk,
            "job_year": "2026",
            "job_type": Job.JobType.MAPPING,
            "city": "Indianapolis",
            "address": "1 Main Street",
            "notes": "Planning notes",
            "is_active": "on",
            "special_requests-TOTAL_FORMS": str(special_total),
            "special_requests-INITIAL_FORMS": str(special_initial),
            "special_requests-MIN_NUM_FORMS": "0",
            "special_requests-MAX_NUM_FORMS": "1000",
            "documents-TOTAL_FORMS": str(document_total),
            "documents-INITIAL_FORMS": str(document_initial),
            "documents-MIN_NUM_FORMS": "0",
            "documents-MAX_NUM_FORMS": "1000",
        }
        return data

    @staticmethod
    def pdf_file(name="plan.pdf", content=b"%PDF-1.7\njob plan"):
        return SimpleUploadedFile(name, content, content_type="application/pdf")

    def create_job(self, **kwargs):
        job = Job.objects.create(business=self.business, label=kwargs.pop("label", "Existing Job"), **kwargs)
        return job

    def test_general_job_defaults_to_non_drone_without_child_records(self):
        response = self.client.post(self.url, self.job_data())

        job = Job.objects.get()
        self.assertRedirects(response, reverse("ledger:job_detail", args=[job.pk]))
        self.assertFalse(job.is_drone_job)
        self.assertEqual(list(job.special_requests.all()), [])
        self.assertEqual(list(job.documents.all()), [])

    def test_create_drone_job_persists_planning_data_requests_and_documents(self):
        data = self.job_data(special_total=3, document_total=2)
        data.update(
            {
                "is_drone_job": "on",
                "airspace_classifications": ["A", "G", "G"],
                "airspace_authorization_required": "on",
                "airspace_authorization_applied_for": "on",
                "airspace_authorization_approved": "on",
                "operational_waiver_required": "on",
                "operational_waiver_applied_for": "on",
                "visual_observer_required": "on",
                "visual_observer_name": "Jordan Observer",
                "special_requests-0-request": "Use the north entrance.",
                "special_requests-1-request": "Call the client before arrival.",
                "special_requests-2-request": "",
                "documents-0-title": "Site plan",
                "documents-0-document_type": JobDocument.DocumentType.SITE_DIAGRAM,
                "documents-1-title": "",
                "documents-1-document_type": JobDocument.DocumentType.OTHER,
            }
        )
        response = self.client.post(self.url, {**data, "documents-0-file": self.pdf_file()})

        job = Job.objects.get()
        self.assertRedirects(response, reverse("ledger:job_detail", args=[job.pk]))
        self.assertTrue(job.is_drone_job)
        self.assertEqual(job.airspace_classifications, ["A", "G"])
        self.assertEqual(job.airspace_authorization_status, "Approved")
        self.assertEqual(job.operational_waiver_status, "Pending approval")
        self.assertEqual(job.visual_observer_name, "Jordan Observer")
        self.assertEqual(
            list(job.special_requests.values_list("request", flat=True)),
            ["Use the north entrance.", "Call the client before arrival."],
        )
        document = job.documents.get()
        self.assertEqual(document.title, "Site plan")
        self.assertEqual(document.document_type, JobDocument.DocumentType.SITE_DIAGRAM)
        self.assertEqual(document.original_filename, "plan.pdf")
        self.assertTrue(Path(document.file.path).exists())

    def test_invalid_airspace_and_authorization_states_are_rejected_server_side(self):
        data = self.job_data()
        data.update(
            {
                "is_drone_job": "on",
                "airspace_classifications": ["Z"],
                "airspace_authorization_required": "on",
                "airspace_authorization_approved": "on",
            }
        )

        response = self.client.post(self.url, data)

        self.assertEqual(response.status_code, 200)
        self.assertFalse(Job.objects.exists())
        self.assertContains(response, "Select a valid choice")

        data["airspace_classifications"] = ["A"]
        response = self.client.post(self.url, data)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Job.objects.exists())
        self.assertContains(response, "cannot be approved before it is applied for")

    def test_unchecking_drone_job_preserves_inactive_drone_information(self):
        job = self.create_job(
            is_drone_job=True,
            airspace_classifications=["B", "G"],
            airspace_authorization_required=True,
            airspace_authorization_applied_for=True,
            airspace_authorization_approved=False,
            operational_waiver_required=True,
            operational_waiver_applied_for=True,
            operational_waiver_approved=True,
            visual_observer_required=True,
            visual_observer_name="Saved Observer",
        )
        data = self.job_data(special_total=1, special_initial=0, document_total=1, document_initial=0)
        data.update(
            {
                "label": job.label,
                "is_drone_job": "",
                "airspace_classifications": ["B", "G", "G"],
                "airspace_authorization_required": "on",
                "airspace_authorization_applied_for": "on",
                "operational_waiver_required": "on",
                "operational_waiver_applied_for": "on",
                "operational_waiver_approved": "on",
                "visual_observer_required": "on",
                "visual_observer_name": "Saved Observer",
            }
        )

        response = self.client.post(reverse("ledger:job_update", args=[job.pk]), data)

        self.assertRedirects(response, reverse("ledger:job_detail", args=[job.pk]))
        job.refresh_from_db()
        self.assertFalse(job.is_drone_job)
        self.assertEqual(job.airspace_classifications, ["B", "G"])
        self.assertTrue(job.operational_waiver_approved)
        self.assertEqual(job.visual_observer_name, "Saved Observer")
        self.assertNotContains(self.client.get(reverse("ledger:job_detail", args=[job.pk])), "Drone Operations")

    def test_active_statuses_cannot_be_hidden_by_unchecking_required(self):
        job = self.create_job(
            is_drone_job=True,
            airspace_authorization_required=True,
            airspace_authorization_applied_for=True,
        )
        data = self.job_data()
        data.update(
            {
                "is_drone_job": "on",
                "airspace_authorization_applied_for": "on",
            }
        )

        response = self.client.post(reverse("ledger:job_update", args=[job.pk]), data)

        self.assertEqual(response.status_code, 200)
        job.refresh_from_db()
        self.assertTrue(job.airspace_authorization_required)
        self.assertTrue(job.airspace_authorization_applied_for)
        self.assertContains(response, "Uncheck the active airspace authorization statuses")

    def test_special_requests_can_be_updated_deleted_and_reordered(self):
        job = self.create_job()
        first = JobSpecialRequest.objects.create(business=self.business, job=job, request="First", sort_order=0)
        second = JobSpecialRequest.objects.create(business=self.business, job=job, request="Second", sort_order=1)
        data = self.job_data(special_total=3, special_initial=2)
        data.update(
            {
                "label": job.label,
                "special_requests-0-id": str(first.pk),
                "special_requests-0-request": "Updated first",
                "special_requests-1-id": str(second.pk),
                "special_requests-1-request": "Second removed",
                "special_requests-1-DELETE": "on",
                "special_requests-2-request": "Third request",
            }
        )

        response = self.client.post(reverse("ledger:job_update", args=[job.pk]), data)

        self.assertRedirects(response, reverse("ledger:job_detail", args=[job.pk]))
        self.assertEqual(
            list(JobSpecialRequest.objects.filter(job=job).values_list("request", flat=True)),
            ["Updated first", "Third request"],
        )

    def test_viewer_cannot_create_update_or_delete_jobs(self):
        viewer = get_user_model().objects.create_user("job-planning-viewer", password="test-password")
        BusinessMembership.objects.create(
            business=self.business,
            user=viewer,
            role=BusinessMembership.Role.VIEWER,
        )
        job = self.create_job()
        self.client.force_login(viewer)

        self.assertEqual(self.client.post(self.url, self.job_data()).status_code, 403)
        self.assertEqual(
            self.client.post(reverse("ledger:job_update", args=[job.pk]), self.job_data()).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(reverse("ledger:job_delete", args=[job.pk])).status_code,
            403,
        )

    def test_job_document_download_is_business_and_job_scoped(self):
        job = self.create_job()
        document = JobDocument.objects.create(business=self.business, job=job, file=self.pdf_file())

        response = self.client.get(
            reverse("documents:job_document_download", args=[job.pk, document.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment", response["Content-Disposition"])
        self.assertEqual(b"".join(response.streaming_content), b"%PDF-1.7\njob plan")

        other_job = self.create_job(label="Other Job")
        self.assertEqual(
            self.client.get(
                reverse("documents:job_document_download", args=[other_job.pk, document.pk])
            ).status_code,
            404,
        )

        self.client.force_login(self.other_user)
        self.assertEqual(
            self.client.get(
                reverse("documents:job_document_download", args=[job.pk, document.pk])
            ).status_code,
            404,
        )

    def test_job_document_can_be_removed_from_edit_form(self):
        job = self.create_job()
        document = JobDocument.objects.create(business=self.business, job=job, file=self.pdf_file())
        stored_path = Path(document.file.path)
        data = self.job_data(document_total=1, document_initial=1)
        data.update(
            {
                "label": job.label,
                "documents-0-id": str(document.pk),
                "documents-0-title": "",
                "documents-0-document_type": JobDocument.DocumentType.OTHER,
                "documents-0-DELETE": "on",
            }
        )

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(reverse("ledger:job_update", args=[job.pk]), data)

        self.assertRedirects(response, reverse("ledger:job_detail", args=[job.pk]))
        self.assertFalse(JobDocument.objects.filter(pk=document.pk).exists())
        self.assertFalse(stored_path.exists())

    def test_job_document_validation_rejects_unsafe_extension_and_signature_mismatch(self):
        job = self.create_job()

        with self.assertRaises(ValidationError):
            JobDocument.objects.create(
                business=self.business,
                job=job,
                file=SimpleUploadedFile("unsafe.exe", b"MZ executable"),
            )

        with self.assertRaises(ValidationError):
            JobDocument.objects.create(
                business=self.business,
                job=job,
                file=SimpleUploadedFile("not-a-pdf.pdf", b"plain text"),
            )

    def test_cross_business_child_associations_are_rejected(self):
        job = self.create_job()

        with self.assertRaises(ValidationError):
            JobSpecialRequest.objects.create(
                business=self.other_business,
                job=job,
                request="Cross business request",
            )

        with self.assertRaises(ValidationError):
            JobDocument.objects.create(
                business=self.other_business,
                job=job,
                file=self.pdf_file(),
            )
