from decimal import Decimal as D
from io import BytesIO
from types import SimpleNamespace
from zipfile import ZipFile

from django.core.exceptions import ValidationError
from django.db import transaction
from django.test import Client, TestCase
from django.urls import reverse
from pypdf import PdfReader

from invoices.forms import job_invoice_number
from invoices.models import Invoice
from ledger.models import Category, Job, SubCategory, VehicleTaxClassification
from ledger.test_job_financials import JobFinancialFixture
from reports.job_expenses import customized_amounts
from reports.job_financials import job_figures
from reports.models import JobExpensePresentation
from vehicles.models import Vehicle, VehicleMiles, VehicleYear


class JobRefinementTests(JobFinancialFixture, TestCase):
    def figures(self):
        return job_figures(self.job, with_tax=True)

    def annual(self, **kwargs):
        fields = dict(
            business=self.company,
            vehicle=self.car,
            year=2026,
            odometer_start=0,
            odometer_end=10000,
            standard_mileage_rate=D("0.70"),
            deduction_method_confirmed=True,
        )
        return VehicleYear.objects.create(**{**fields, **kwargs})

    def test_number_extraction_preserves_digits_and_rejects_ambiguous_values(self):
        for identifier, year, expected in (
            ("NHRA-260022", 2026, "260022"),
            ("NHRA-270001", 2027, "270001"),
            ("FOX-270005", 2027, "270005"),
            ("FOX-010001", 2001, "010001"),
            ("GENERAL-2026", 2026, ""),
            ("X-260022A", 2026, ""),
            ("X-260022", 2027, ""),
            ("X-0022", 2026, ""),
        ):
            with self.subTest(identifier=identifier):
                self.assertEqual(
                    job_invoice_number(SimpleNamespace(job_number=identifier, job_year=year)), expected
                )

    def test_number_collision_edit_multiple_and_independent_creation(self):
        Job.objects.filter(pk=self.job.pk).update(job_number="FOX-270005", job_year=2027)
        url = self.form_url("invoices:invoice_create")
        self.assertEqual(self.client.get(url).context["form"]["invoice_number"].value(), "270005")
        data = {
            "issue_date": "2027-02-01",
            "contact": self.customer.pk,
            "items-TOTAL_FORMS": 0,
            "items-INITIAL_FORMS": 0,
        }
        for number in ("270005", "270008"):
            self.assertRedirects(
                self.client.post(url, {**data, "invoice_number": number}), self.url("ledger:job_detail")
            )
        self.assertContains(self.client.post(url, {**data, "invoice_number": "270005"}), "already exists")
        self.assertEqual(self.job.invoices.count(), 2)
        Job.objects.filter(pk=self.job.pk).update(job_number="legacy")
        self.assertContains(self.client.get(url), "no standard YYNNNN")
        self.assertIn("invoice_number", self.client.post(url, data).context["form"].errors)
        self.assertEqual(self.client.post(reverse("invoices:invoice_create"), data).status_code, 302)
        self.assertTrue(Invoice.objects.filter(job=None, invoice_number="270009").exists())

    def test_mileage_choices_and_validation(self):
        url = self.form_url("vehicles:vehicle_miles_add")

        def field():
            return self.client.get(url).context["form"]["invoice"]

        self.assertFalse(field().field.queryset.exists())
        first = self.bill()
        second = self.bill()
        second.job = self.second
        second.save()
        self.assertEqual(str(field().value()), str(first.pk))
        data = {
            "date": "2026-04-01",
            "vehicle": self.car.pk,
            "mileage_type": "business",
            "begin": "10",
            "end": "12.5",
            "notes": "Gate 4",
        }
        invalid = self.client.post(url, {**data, "invoice": second.pk})
        self.assertContains(invalid, "Select an invoice assigned to this job")
        self.assertContains(invalid, "Gate 4")
        self.assertEqual(self.job.mileage_entries.count(), 0)
        f = self.client.post(url, {**data, "date": "", "end": "3"}).context["form"]
        self.assertEqual(set(f.errors), {"date", "end"})
        self.assertEqual(f["notes"].value(), "Gate 4")
        second.job = self.job
        second.save()
        self.assertIsNone(field().value())
        self.assertEqual(set(field().field.queryset), {first, second})
        for invoice in ("", first.pk):
            self.assertRedirects(
                self.client.post(url, {**data, "invoice": invoice}), self.url("ledger:job_detail")
            )
        self.assertEqual(self.figures().miles, 5)
        second.job = None
        second.save()
        regular = reverse("vehicles:vehicle_miles_add")
        self.assertContains(
            self.client.post(regular, {**data, "invoice": second.pk, "job": self.job.pk}), "does not belong"
        )
        second.job = self.second
        second.save()
        impostor = Vehicle.objects.create(business=self.other, label="Foreign")
        self.assertIn(
            "vehicle", self.client.post(url, {**data, "vehicle": impostor.pk}).context["form"].errors
        )

    def test_retrying_same_job_mileage_form_saves_once(self):
        url = self.form_url("vehicles:vehicle_miles_add")
        nonce = self.client.get(url).context["form"]["submission"].value()
        data = {
            "date": "2026-05-01",
            "vehicle": self.car.pk,
            "mileage_type": "business",
            "begin": 1,
            "end": 5,
            "submission": nonce,
        }
        for _ in range(2):
            self.assertRedirects(self.client.post(url, data), self.url("ledger:job_detail"))
        self.assertEqual(self.figures().miles, 4)
        self.assertEqual(self.job.mileage_entries.count(), 1)
        other = reverse("vehicles:vehicle_miles_add", query={"from_job": self.second.pk})
        self.assertContains(self.client.post(other, data), "Reopen the mileage form")
        self.assertFalse(self.second.mileage_entries.exists())

    def dallas(self):
        Job.objects.filter(pk=self.job.pk).update(job_number="NHRA-260022", label="Dallas")
        self.job.refresh_from_db()
        bill = self.bill("3700", "paid")
        self.posting(self.sale, "3700", invoice_number=bill.invoice_number)
        travel = self.category("Travel & Meals: Travel", "expense", "travel")
        fuel = SubCategory.objects.create(
            business=self.company,
            category=travel.category,
            name="Fuel",
            account_type="expense",
            requires_vehicle=True,
        )
        tx = self.posting(fuel, "584.26", vehicle=self.car)
        VehicleTaxClassification.objects.create(
            business=self.company,
            posting=tx,
            actor=self.owner,
            reason="Fixture",
            classification="operating",
            allocation="annual",
        )
        self.posting(travel, "97.89")
        self.posting(self.category("Travel & Meals: Meals", "expense", "meals", "meals_50"), "151.98")
        self.miles(end=D("2469.4"))
        return fuel

    def test_dallas_reference_across_elections_and_output_formats(self):
        fuel = self.dallas()
        actual = (D("3700"), 0, D("3700"), D("834.13"), D("2865.87"), D("77.46"), D("2469.4"))

        def check_cash(f):
            self.assertEqual(
                (f.invoiced, f.outstanding, f.income, f.expenses, f.profit, f.margin, f.miles), actual
            )

        f = self.figures()
        check_cash(f)
        self.assertEqual((f.taxable, f.nonvehicle, f.nondeductible), (3700, D("173.88"), D("75.99")))
        self.assertEqual([row[1] for row in f.breakdown], [D("682.15"), D("151.98")])
        self.assertFalse(f.expenses_complete)
        self.assertIsNone(f.total_deductions)
        self.assertIsNone(f.net_taxable)
        self.assertIsNone(f.taxable_margin)
        self.annual()
        f = self.figures()
        check_cash(f)
        self.assertEqual(
            (f.deductible, f.mileage_deduction, f.total_deductions, f.net_taxable, f.taxable_margin),
            (D("173.88"), D("1728.58"), D("1902.46"), D("1797.54"), D("48.58")),
        )
        self.client.post(self.url("reports:job_expense_customize"), {"subcategories": [fuel.pk]})
        html = self.client.get(self.url("reports:job_profitability"))
        paper = self.client.get(self.url("reports:job_profitability", print=1))
        for response in (html, paper):
            for value in (
                "Actual Profit Margin",
                "Taxable Income Margin",
                "2,469.4",
                "77.46%",
                "48.58%",
                "$2,865.87",
                "$1,797.54",
                "All Other Expenses",
                "Fuel",
                "Net Actual Income",
            ):
                self.assertContains(response, value)
            self.assertNotContains(response, ">Deductible Vehicle Expenses<")
        self.assertNotContains(paper, ">Customize<")
        pdf = self.client.get(self.url("reports:job_profitability_pdf")).content
        archive = self.client.get(self.url("reports:job_archive_zip"))
        with ZipFile(BytesIO(b"".join(archive.streaming_content))) as z:
            zipped = z.read("Job Profitability Report.pdf")
        for data in (pdf, zipped):
            content = " ".join(page.extract_text() for page in PdfReader(BytesIO(data)).pages)
            for value in ("2,469.4", "$2,865.87", "$1,797.54", "All Other Expenses", "48.58%"):
                self.assertIn(value, content)
            self.assertNotIn("Customize", content)

    def test_negative_zero_and_incomplete_margins(self):
        f = self.figures()
        self.assertIsNone(f.margin)
        self.assertIsNone(f.taxable_margin)
        self.posting(self.cost, "150")
        self.posting(self.sale, "100")
        f = self.figures()
        self.assertEqual((f.net_taxable, f.taxable_margin, f.margin), (-50, -50, -50))
        self.posting(self.category("Unknown", "expense", ""), "10")
        f = self.figures()
        self.assertIsNone(f.taxable_margin)
        self.assertEqual(f.margin, -60)
        self.assertIn("incomplete", self.client.get(self.url("reports:job_profitability")).content.decode())

    def test_customization_refunds_empty_reset_and_business_scope(self):
        self.posting(self.cost, "30")
        self.posting(self.cost, "5", is_refund=True)
        other = self.category("Misc", "expense", "travel")
        inactive = self.category("Inactive", "expense", "travel")
        self.posting(other, "10")
        url = self.url("reports:job_expense_customize")
        self.assertEqual(self.figures().breakdown[0][0], "Lodging")
        self.assertRedirects(
            self.client.post(url, {"subcategories": [self.cost.pk, inactive.pk]}),
            self.url("reports:job_profitability"),
        )
        self.assertEqual(
            self.figures().breakdown,
            [("Lodging", D(25), D("71.43")), ("All Other Expenses", D(10), D("28.57"))],
        )
        self.assertEqual(
            customized_amounts(self.company, [SimpleNamespace(subcategory_id=None, effective_amount=D(12))]),
            [("All Other Expenses", 12)],
        )
        self.posting(other, "8", job=self.second)
        self.assertEqual(job_figures(self.second, with_tax=True).breakdown, [("All Other Expenses", 8, 100)])
        self.cost.is_active = False
        self.cost.save()
        self.assertEqual(self.figures().breakdown, [("All Other Expenses", 35, 100)])
        inactive.delete()
        self.client.post(url, {})
        self.assertTrue(JobExpensePresentation.objects.filter(business=self.company).exists())
        self.assertEqual(self.figures().breakdown, [("All Other Expenses", 35, 100)])
        foreign_category = Category.objects.create(
            business=self.other, name="Foreign", category_type="expense"
        )
        foreign = SubCategory.objects.create(business=self.other, category=foreign_category, name="Private")
        self.assertContains(self.client.post(url, {"subcategories": [foreign.pk]}), "valid choice")
        pref = JobExpensePresentation.objects.get(business=self.company)
        with self.assertRaises(ValidationError), transaction.atomic():
            pref.subcategories.add(foreign)
        self.assertEqual(
            self.client.post(self.url("reports:job_expense_customize", self.foreign), {}).status_code, 404
        )
        self.client.post(url, {"action": "reset"})
        self.assertFalse(JobExpensePresentation.objects.exists())
        self.assertEqual(len(self.figures().breakdown), 2)
        self.client.force_login(self.viewer)
        self.assertEqual(self.client.post(url, {}).status_code, 403)
        self.assertNotContains(self.client.get(self.url("reports:job_profitability")), ">Customize<")

    def test_configuration_guidance_and_scoped_returns(self):
        self.miles()
        report = self.url("reports:job_profitability")
        add = reverse(
            "vehicles:vehicle_year_add",
            query={"report_job": self.job.pk, "vehicle": self.car.pk, "year": 2026},
        )
        self.assertContains(self.client.get(report), "Annual record required")
        self.assertContains(self.client.get(add), report)
        data = {
            "vehicle": self.car.pk,
            "year": 2026,
            "odometer_start": 0,
            "odometer_end": 1000,
            "deduction_method": "standard_mileage",
            "standard_mileage_rate": "",
        }
        self.assertRedirects(self.client.post(add, data), report)
        annual = VehicleYear.objects.get(business=self.company, vehicle=self.car)
        edit = reverse("vehicles:vehicle_year_edit", args=[annual.pk], query={"report_job": self.job.pk})
        for url in (report, reverse("vehicles:vehicle_list", query={"year": 2026})):
            self.assertContains(self.client.get(url), "Election not confirmed")
        data["deduction_method_confirmed"] = "on"
        self.assertRedirects(self.client.post(edit, data), report)
        self.assertContains(self.client.get(report), "Mileage rate missing")
        self.assertIsNone(self.figures().mileage_deduction)
        data["standard_mileage_rate"] = "0.70"
        self.assertRedirects(self.client.post(edit, data), report)
        self.assertEqual(self.figures().mileage_deduction, 7)
        bad = reverse("vehicles:vehicle_year_edit", args=[annual.pk], query={"report_job": self.foreign.pk})
        self.assertEqual(self.client.post(bad, data).status_code, 404)
        self.assertEqual(
            self.client.get(
                reverse(
                    "vehicles:vehicle_year_edit",
                    args=[annual.pk],
                    query={"report_job": "https://example.org/"},
                )
            ).status_code,
            404,
        )
        self.client.force_login(self.viewer)
        self.assertEqual(self.client.get(edit).status_code, 403)
        self.assertEqual(Client().get(edit).status_code, 302)

    def test_unselected_legacy_election_and_exported_warning(self):
        self.miles()
        annual = self.annual()
        VehicleYear.objects.filter(pk=annual.pk).update(deduction_method="", deduction_method_confirmed=False)
        self.assertIsNone(self.figures().mileage_deduction)
        self.assertContains(self.client.get(self.url("reports:job_profitability")), "Method not selected")
        report = self.client.get(self.url("reports:job_profitability_pdf"))
        content = " ".join(page.extract_text() for page in PdfReader(BytesIO(report.content)).pages)
        for text in ("Method not selected", str(annual.year), self.car.label):
            self.assertIn(text, content)
        self.assertNotIn("Edit Annual Tax Record", content)

    def test_separately_deductible_costs_under_standard_mileage(self):
        self.miles()
        self.annual()
        parking = self.category("Parking", "expense", "car_truck")
        parking.requires_vehicle = True
        parking.save()
        tx = self.posting(parking, "8", vehicle=self.car)
        VehicleTaxClassification.objects.create(
            business=self.company,
            posting=tx,
            actor=self.owner,
            reason="Fixture",
            classification="parking_tolls",
            allocation="direct",
        )
        f = self.figures()
        self.assertFalse(f.actual_method_applies)
        self.assertEqual((f.other_vehicle, f.deductible, f.total_deductions, f.profit), (8, 8, 15, -8))
        self.assertContains(
            self.client.get(self.url("reports:job_profitability")), "Other eligible vehicle-related costs"
        )

    def test_mixed_vehicle_methods_and_incomplete_actual_allocation(self):
        self.dallas()
        row = self.annual(deduction_method="actual_expenses", odometer_end=None, year=2026)
        VehicleYear.objects.filter(pk=row.pk).update(odometer_start=D("2469.4"))
        f = self.figures()
        self.assertTrue(f.actual_method_applies)
        self.assertIsNone(f.total_deductions)
        self.assertContains(self.client.get(self.url("reports:job_profitability")), "Allocation incomplete")
        VehicleYear.objects.filter(pk=row.pk).update(odometer_start=0, odometer_end=10000)
        second = Vehicle.objects.create(business=self.company, label="Second")
        self.annual(vehicle=second)
        VehicleMiles.objects.create(
            business=self.company, job=self.job, vehicle=second, date="2026-03-01", begin=0, end=10
        )
        f = self.figures()
        self.assertEqual((f.vehicle, f.mileage_deduction, f.total_deductions), (D("144.28"), 7, D("325.16")))
        self.assertContains(
            self.client.get(self.url("reports:job_profitability")), ">Deductible Vehicle Expenses<"
        )
