"""Transportation integration regressions exercised through ledger, vehicle and report views."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from datetime import date
from decimal import Decimal as D
from io import BytesIO
from zipfile import ZipFile

from django.contrib.admin.models import LogEntry
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import close_old_connections, connection
from django.test import Client, TestCase, TransactionTestCase, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone
from pypdf import PdfReader

from ledger.models import Category, Job, SubCategory, Transaction, VehicleTaxClassification
from ledger.test_job_financials import JobFinancialFixture
from reports.job_financials import job_figures
from reports.schedule_c import build_schedule_c_report
from vehicles.mileage_rates import validate_periods
from vehicles.models import Vehicle, VehicleMiles, VehicleYear


class TransportationTests(JobFinancialFixture, TestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.fuel = cls.category("Travel: Gas", "expense", "travel")
        cls.fuel.requires_transport = cls.fuel.requires_vehicle = True
        cls.fuel.save()

    def annual(self, **changes):
        options = dict(
            business=self.company,
            vehicle=self.car,
            year=2026,
            odometer_start=0,
            odometer_end=1000,
            deduction_method_confirmed=True,
            standard_mileage_rate=D(".760"),
        )
        return VehicleYear.objects.create(**{**options, **changes})

    def fuel_post(self, amount="60.62", **changes):
        return self.posting(
            self.fuel, amount, **{"transport_type": "business_vehicle", "vehicle": self.car, **changes}
        )

    def review(self, tx, allocation="annual", classification="operating", **changes):
        return VehicleTaxClassification.objects.create(
            business=self.company,
            posting=tx,
            actor=self.owner,
            classification=classification,
            allocation=allocation,
            reason="Verified fixture evidence",
            **changes,
        )

    def figures(self):
        return job_figures(self.job, with_tax=True)

    def schedule(self):
        return build_schedule_c_report(business=self.company, year=2026).total

    def preview(self, rows, **changes):
        return self.client.post(
            reverse("ledger:transport_history"),
            {
                "selected": [r.pk for r in rows],
                "operation": "classify",
                "classification": "operating",
                "allocation": "annual",
                "reason": "Reconciled receipts",
                "step": "preview",
                **changes,
            },
        )

    def apply(self, response):
        return self.client.post(
            reverse("ledger:transport_history"), {"ticket": response.context["ticket"], "step": "apply"}
        )

    def test_martin_explicit_review_cash_tax_exports_and_archive(self):
        self.posting(self.sale, "3700")
        fuel = self.fuel_post(
            date=date(2026, 9, 18),
            description="Gass - Martin Michigan",
            invoice_number="260019",
            receipt=SimpleUploadedFile("fuel.txt", b"fixture"),
        )
        self.posting(self.cost, "55.10", description="Camper propane")
        self.annual()
        self.miles(end="537.7")
        f = self.figures()
        self.assertIsNone(f.total_deductions)
        self.assertEqual((f.unresolved_expenses, f.mileage_deduction), (D("60.62"), D("408.65")))
        url = self.url("reports:job_profitability")
        initial = self.client.get(url)
        for token in (
            "Gass - Martin Michigan",
            "September 18, 2026",
            "$60.62",
            "Travel: Gas",
            "Business vehicle",
            "Test vehicle",
            "Tax year 2026",
            "Review Tax Classification",
            "Review Subcategory",
        ):
            self.assertContains(initial, token)
        self.assertNotContains(initial, ">Edit Annual Tax Record<")
        paper = self.client.get(url, {"print": "1"})
        self.assertContains(paper, "Gass - Martin Michigan")
        self.assertNotContains(paper, ">Review Tax Classification<")
        link = f.posting_warnings[0]["url"]
        form = self.client.get(link).context["form"]
        self.assertRedirects(
            self.client.post(
                link,
                {
                    "posting_version": form.initial["posting_version"],
                    "classification": "operating",
                    "allocation": "annual",
                    "reason": "Verified original receipt",
                },
            ),
            url,
        )
        Job.objects.filter(pk=self.job.pk).update(archived_at=timezone.now())
        f = self.figures()
        self.assertEqual(
            (
                f.income,
                f.expenses,
                f.profit,
                f.margin,
                f.nonvehicle,
                f.deductible,
                f.covered_mileage,
                f.mileage_deduction,
                f.total_deductions,
                f.nondeductible,
                f.net_taxable,
                f.taxable_margin,
            ),
            tuple(
                map(
                    D,
                    (
                        "3700",
                        "115.72",
                        "3584.28",
                        "96.87",
                        "55.10",
                        "55.10",
                        "60.62",
                        "408.65",
                        "463.75",
                        "0",
                        "3236.25",
                        "87.47",
                    ),
                )
            ),
        )
        self.assertEqual(self.schedule(), f.total_deductions)
        self.assertFalse(f.posting_warnings or f.vehicle_warnings)
        self.assertEqual(fuel.vehicle_tax_decisions.get().actor, self.owner)
        page = self.client.get(url)
        self.assertContains(page, "Expenses Covered by Standard Mileage")
        self.assertNotContains(page, "Tax information incomplete.")
        pdf = self.client.get(self.url("reports:job_profitability_pdf")).content
        zip_response = self.client.get(self.url("reports:job_archive_zip"))
        with ZipFile(BytesIO(b"".join(zip_response.streaming_content))) as archive:
            archived = archive.read("Job Profitability Report.pdf")
        for document in (pdf, archived):
            words = " ".join(" ".join(p.extract_text() for p in PdfReader(BytesIO(document)).pages).split())
            for token in (
                "Expenses Covered by Standard Mileage",
                "$55.10",
                "$60.62",
                "$408.65",
                "$463.75",
                "$3,236.25",
                "87.47%",
                "96.87%",
            ):
                self.assertIn(token, words)

    def test_ordinary_and_reviewed_rental_mixed_and_partial_business(self):
        self.posting(self.sale, "3700")
        rental = self.fuel_post("400", transport_type="rental_car", vehicle=None)
        self.review(rental, "direct", "short_rental")
        gas = self.fuel_post("100", transport_type="rental_car", vehicle=None)
        self.posting(self.cost, "300")
        f = self.figures()
        self.assertEqual(
            (
                f.expenses,
                f.profit,
                f.margin,
                f.total_deductions,
                f.net_taxable,
                f.taxable_margin,
                f.mileage_deduction,
                f.posting_warnings,
            ),
            (800, 2900, D("78.38"), 800, 2900, D("78.38"), 0, []),
        )
        self.assertEqual(self.schedule(), 800)
        self.annual()
        self.miles(end=100)
        self.review(self.fuel_post("50"))
        f = self.figures()
        self.assertEqual(
            (f.expenses, f.covered_mileage, f.nonvehicle, f.mileage_deduction, f.total_deductions),
            (850, 50, 800, 76, 876),
        )
        self.assertEqual(self.schedule(), 876)
        self.review(gas, "percent", business_percent=D("37.50"))
        f = self.figures()
        self.assertEqual(
            (f.expenses, f.nondeductible, f.nonvehicle, f.total_deductions),
            (850, D("62.50"), D("737.50"), D("813.50")),
        )
        self.assertEqual(self.schedule(), f.total_deductions)

    def test_actual_allocation_signed_refunds_and_book_flags(self):
        annual = self.annual()
        self.miles(end=400)
        orig = self.fuel_post("100")
        self.review(orig)
        refund = self.fuel_post("25", is_refund=True)
        self.review(refund, original_posting=orig)
        self.assertEqual((self.figures().covered_mileage, self.figures().nondeductible), (75, 0))
        annual.deduction_method = "actual_expenses"
        annual.save()
        f = self.figures()
        self.assertEqual(
            (f.expenses, f.covered_mileage, f.vehicle, f.nondeductible, f.mileage_deduction, f.total_deductions),
            (75, 0, 30, 45, 0, 30),
        )
        self.fuel.book_enabled = False
        self.fuel.save()
        self.assertEqual((self.figures().expenses, self.figures().vehicle), (0, 30))
        self.fuel.tax_enabled = False
        self.fuel.save()
        self.assertEqual(self.figures().total_deductions, 0)

    def test_specific_transport_and_allocation_corrections(self):
        annual = self.annual(deduction_method="actual_expenses")
        tx = self.fuel_post(transport_type="personal_vehicle", vehicle=None)
        f = self.figures()
        self.assertIn("Personal vehicle deduction method", f.posting_warnings[0]["heading"])
        self.assertEqual(f.posting_warnings[0]["action"], "Edit Transaction")
        for transport, heading in (("business_vehicle", "Missing Vehicle"), ("", "Transportation type missing")):
            Transaction.objects.filter(pk=tx.pk).update(transport_type=transport)
            self.assertIn(heading, self.figures().posting_warnings[0]["heading"])
        Transaction.objects.filter(pk=tx.pk).update(transport_type="business_vehicle", vehicle=self.car)
        tx.refresh_from_db()
        self.review(tx, "")
        self.assertEqual(self.figures().posting_warnings[0]["action"], "Review Expense Allocation")
        annual.deduction_method_confirmed = False
        annual.save()
        self.assertContains(self.client.get(self.url("reports:job_profitability")), "Edit Annual Tax Record")

    def test_bulk_preview_audit_replay_stale_period_and_confirmed_exclusions(self):
        a = self.annual()
        self.miles()
        one, two, confirmed = [self.fuel_post("30") for _ in range(3)]
        self.review(confirmed)
        preview = self.preview([one, two, confirmed])
        self.assertEqual(preview.context["eligible"], 2)
        self.assertEqual(preview.context["selected_total"], 90)
        self.assertEqual(VehicleTaxClassification.objects.count(), 1)
        self.assertContains(preview, "Covered by standard mileage")
        Transaction.objects.filter(pk=two.pk).update(description="Changed while preview open")
        self.assertEqual(self.apply(preview).status_code, 409)
        self.assertFalse(one.vehicle_tax_decisions.exists())
        preview = self.preview([one, two, confirmed])
        a.is_locked = True
        a.save()
        self.assertEqual(self.apply(preview).status_code, 409)
        self.assertEqual(self.preview([one, two]).context["eligible"], 0)
        a.is_locked = False
        a.save()
        preview = self.preview([one, two, confirmed])
        self.assertEqual(self.apply(preview).status_code, 302)
        self.assertEqual(self.apply(preview).status_code, 409)
        self.assertEqual(VehicleTaxClassification.objects.count(), 3)
        self.assertEqual(
            LogEntry.objects.filter(user=self.owner, change_message__contains="Reconciled receipts").count(), 2
        )

    def test_assignment_filters_permissions_receipt_and_rental_exclusion(self):
        personal = self.fuel_post(
            "12",
            vehicle=None,
            transport_type="personal_vehicle",
            receipt=SimpleUploadedFile("saved.txt", b"x"),
            invoice_number="005",
        )
        rental = self.fuel_post("99", vehicle=None, transport_type="rental_car")
        old = (
            personal.effective_amount,
            personal.date,
            personal.receipt.name,
            personal.job_id,
            personal.invoice_number,
        )
        history = reverse("ledger:transport_history")
        response = self.client.get(
            history, {"transport": "personal_vehicle", "job": self.job.pk, "subcategory": self.fuel.pk}
        )
        self.assertEqual([r["tx"].pk for r in response.context["page"]], [personal.pk])
        options = dict(operation="assign", vehicle=self.car.pk)
        p = self.preview([personal, rental], **options)
        self.assertEqual((p.context["eligible"], p.context["eligible_total"]), (1, 12))
        personal.refresh_from_db()
        self.assertIsNone(personal.vehicle_id)
        self.assertEqual(self.apply(p).status_code, 302)
        personal.refresh_from_db()
        rental.refresh_from_db()
        self.assertEqual(
            old,
            (
                personal.effective_amount,
                personal.date,
                personal.receipt.name,
                personal.job_id,
                personal.invoice_number,
            ),
        )
        self.assertEqual(
            (personal.vehicle_id, personal.transport_type, rental.vehicle_id),
            (self.car.pk, "business_vehicle", None),
        )
        self.assertFalse(personal.vehicle_tax_decisions.exists())
        self.assertContains(
            self.preview(
                [rental],
                operation="assign",
                vehicle=Vehicle.objects.create(business=self.other, label="Foreign").pk,
            ),
            "Select a valid choice",
        )
        category = Category.objects.create(business=self.other, category_type="expense", name="Foreign travel")
        sub = SubCategory.objects.create(
            business=self.other,
            category=category,
            name="Foreign rental",
            account_type="expense",
            requires_transport=True,
        )
        foreign = Transaction.objects.create(
            business=self.other,
            amount=1,
            date=date(2026, 1, 1),
            description="Foreign",
            subcategory=sub,
            transport_type="rental_car",
        )
        self.assertEqual(self.preview([foreign]).status_code, 400)
        self.assertEqual(self.client.post(history, {"step": "apply", "ticket": "invalid"}).status_code, 400)
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.owner)
        self.assertEqual(csrf.post(history, {}).status_code, 403)
        self.client.force_login(self.viewer)
        self.assertEqual(self.client.get(history).status_code, 403)
        self.assertEqual(self.apply(p).status_code, 403)

    def test_receipt_new_keep_replace_clear_and_default(self):
        self.fuel.requires_receipt = True
        self.fuel.save()
        default = reverse("vehicles:default_travel_vehicle")
        self.assertEqual(self.client.post(default, {"vehicle": self.car.pk}).status_code, 302)
        create = reverse("ledger:transaction_create")
        self.assertEqual(str(self.client.get(create).context["form"].default_travel_vehicle), str(self.car.pk))
        data = dict(
            subcategory=self.fuel.pk,
            date="2026-06-01",
            amount="22",
            description="Receipt",
            equipment_mode="none",
            vehicle=self.car.pk,
            transport_type="business_vehicle",
        )
        self.assertIn("receipt", self.client.post(create, data).context["form"].errors)
        self.assertEqual(
            self.client.post(create, {**data, "receipt": SimpleUploadedFile("first.pdf", b"a")}).status_code, 302
        )
        tx = Transaction.objects.get(description="Receipt")
        edit = reverse("ledger:transaction_update", args=[tx.pk])
        form = self.client.get(edit)
        self.assertContains(form, 'data-existing-receipt="yes"')
        self.assertIsNone(form.context["form"].default_travel_vehicle)

        def save(**changes):
            tx.refresh_from_db()
            return self.client.post(edit, {**data, "revision": tx.updated_at.isoformat(), **changes})

        self.assertEqual(save().status_code, 302)
        self.assertIn("receipt", save(**{"receipt-clear": "on"}).context["form"].errors)
        self.assertEqual(save(receipt=SimpleUploadedFile("second.pdf", b"b")).status_code, 302)
        tx.refresh_from_db()
        self.assertTrue(tx.receipt.name.endswith("second.pdf"))
        self.car.is_active = False
        self.car.save()
        self.assertIsNone(self.client.get(create).context["form"].default_travel_vehicle)

    def test_rate_schedule_boundaries_gap_multiple_vehicle_years_and_invoice(self):
        dates = [("2026-01-01", "2026-06-30", "0.60"), ("2026-07-01", "2026-12-31", "0.80")]
        periods = [dict(start=start, end=end, rate=rate) for start, end, rate in dates]
        annual = self.annual(mileage_rate_periods=periods)
        invoice = self.bill()
        for day, begin, end in [(date(2026, 6, 30), 0, 100), (date(2026, 7, 1), 100, 150)]:
            VehicleMiles.objects.create(
                business=self.company,
                vehicle=self.car,
                job=self.job,
                invoice=invoice,
                date=day,
                begin=begin,
                end=end,
            )
        self.assertEqual(
            (self.figures().mileage_deduction, self.schedule(), annual.standard_mileage_deduction), (100, 100, 100)
        )
        invoice_url = reverse("invoices:invoice_detail", args=[invoice.pk])
        self.assertEqual(self.client.get(invoice_url).context["mileage_deduction_total"], 100)
        with self.assertRaises(ValidationError):
            validate_periods([periods[0], {**periods[1], "start": "2026-06-30"}], 2026)
        with self.assertRaises(ValidationError):
            validate_periods(periods, 2027)
        other = Vehicle.objects.create(business=self.company, label="Second vehicle")
        self.annual(vehicle=other, year=2027, standard_mileage_rate=D(".50"))
        VehicleMiles.objects.create(
            business=self.company, vehicle=other, job=self.job, date=date(2027, 2, 1), begin=0, end=20
        )
        self.assertEqual(self.figures().mileage_deduction, 110)
        annual.mileage_rate_periods = periods[:1]
        annual.save()
        self.assertIsNone(self.figures().mileage_deduction)
        self.assertIsNone(self.client.get(invoice_url).context["mileage_deduction_total"])
        self.assertContains(self.client.get(self.url("reports:job_profitability")), "2026-07-01")
        self.assertIsNone(annual.standard_mileage_deduction)
        annual.deduction_method_confirmed = False
        annual.save()
        self.assertIsNone(self.figures().total_deductions)

    def test_percentage_covered_portion_and_signed_reversal(self):
        self.annual()
        self.miles(end=100)
        original = self.fuel_post("100")
        self.review(original, "percent", business_percent=D("60"))
        refund = self.fuel_post("20", is_refund=True)
        self.review(refund, "percent", business_percent=D("60"), original_posting=original)
        f = self.figures()
        self.assertEqual((f.expenses, f.covered_mileage, f.nondeductible, f.total_deductions), (80, 48, 32, 76))
        self.review(refund, "percent", business_percent=D("80"), original_posting=original)
        self.assertIsNone(self.figures().total_deductions)

    def test_rate_configuration_lock_stale_and_audit(self):
        a = self.annual()
        url = reverse("vehicles:mileage_rates", args=[a.pk], query={"report_job": self.job.pk})
        ver = self.client.get(url).context["version"]
        data = {
            "version": ver,
            "reason": "Checked local fixture schedule",
            "rates-TOTAL_FORMS": "1",
            "rates-INITIAL_FORMS": "0",
            "rates-0-start": "2026-01-01",
            "rates-0-end": "2026-06-30",
            "rates-0-rate": "0.700",
        }
        self.assertRedirects(self.client.post(url, data), self.url("reports:job_profitability"))
        self.assertContains(self.client.post(url, data), "record changed")
        self.assertTrue(
            LogEntry.objects.filter(user=self.owner, change_message__contains="previous_rates").exists()
        )
        a.refresh_from_db()
        a.is_locked = True
        a.save()
        self.assertContains(
            self.client.post(url, {**data, "version": self.client.get(url).context["version"]}), "year is locked"
        )
        self.client.force_login(self.viewer)
        self.assertEqual(self.client.get(url).status_code, 403)


@skipUnlessDBFeature("has_select_for_update")
class ConcurrentTransportReviewTests(JobFinancialFixture, TransactionTestCase):
    def setUp(self):
        self.setUpTestData()
        super().setUp()

    def test_concurrent_confirmation_applies_one_decision(self):
        sub = self.category("Rental fuel", "expense", "travel")
        sub.requires_transport = True
        sub.save()
        tx = self.posting(sub, "100", transport_type="rental_car")
        url = reverse("ledger:transport_history")
        preview = self.client.post(
            url,
            {
                "selected": [tx.pk],
                "operation": "classify",
                "classification": "operating",
                "allocation": "direct",
                "reason": "Verified rental receipt",
            },
        )
        ticket = preview.context["ticket"]
        sessions = [Client(), Client()]
        for session in sessions:
            session.force_login(self.owner)
        ready = Barrier(2)

        def confirm(session):
            close_old_connections()
            try:
                ready.wait(timeout=8)
                return session.post(url, {"step": "apply", "ticket": ticket}).status_code
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(confirm, sessions))
        self.assertCountEqual(responses, [302, 409])
        self.assertEqual(tx.vehicle_tax_decisions.count(), 1)
        self.assertEqual(
            LogEntry.objects.filter(user=self.owner, change_message__contains="Verified rental receipt").count(), 1
        )
