from datetime import date
from decimal import Decimal as D
from io import BytesIO
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from django.contrib.admin.models import LogEntry
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db.models.deletion import ProtectedError
from django.test import Client, TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone
from pypdf import PdfReader

from accounts.models import CompanyProfile
from core.models import Business, BusinessMembership
from documents.models import JobDocument
from invoices.models import Invoice, InvoiceItem, InvoicePayment
from invoices.services import mark_paid
from ledger.models import Category, Contact, Job, JobSpecialRequest, SubCategory, Transaction, VehicleTaxClassification
from ledger.vehicle_tax_choices import VehicleTaxAllocation, VehicleTaxClass
from operations.models import OpsPlan
from reports.job_financials import job_figures
from vehicles.models import Vehicle, VehicleMiles, VehicleYear


class JobFinancialFixture:
    @classmethod
    def setUpTestData(cls):
        cls.company = Business.objects.create(name="Fixture Studio")
        cls.other = Business.objects.create(name="Second Studio")
        cls.owner = get_user_model().objects.create_user("fixture-owner")
        cls.viewer = get_user_model().objects.create_user("fixture-viewer")
        for user, role in ((cls.owner, "owner"), (cls.viewer, "viewer")):
            BusinessMembership.objects.create(user=user, role=role, business=cls.company)
        CompanyProfile.objects.create(business=cls.company, company_name=cls.company.name)
        cls.customer = Contact.objects.create(business=cls.company, display_name="Client One", is_customer=True)
        cls.job = Job.objects.create(business=cls.company, client=cls.customer, label="Survey", job_year=2026)
        cls.second = Job.objects.create(business=cls.company, client=cls.customer, label="Mapping", job_year=2026)
        cls.foreign = Job.objects.create(business=cls.other, label="Private job")
        cls.car = Vehicle.objects.create(business=cls.company, label="Test vehicle")
        cls.sale = cls.category("Photo services", "income", "gross_receipts")
        cls.cost = cls.category("Lodging", "expense", "travel")

    @classmethod
    def category(cls, name, kind, line, rule="full"):
        c = Category.objects.create(business=cls.company, name=name, category_type=kind, schedule_c_line=line)
        return SubCategory.objects.create(business=cls.company, name=name, category=c, account_type=kind, deduction_rule=rule)

    def setUp(self):
        self.client.force_login(self.owner)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enable = override_settings(MEDIA_ROOT=tmp.name)
        self.enable.enable()
        self.addCleanup(self.enable.disable)

    def url(self, name, job=None, **query):
        return reverse(name, args=[(job or self.job).pk], query=query or None)

    def form_url(self, name):
        return reverse(name, query={"from_job": self.job.pk})

    def posting(self, sc, amount, **extra):
        values = dict(business=self.company, job=self.job, subcategory=sc, amount=D(amount),
                      date=date(2026, 6, 2), description=sc.name)
        return Transaction.objects.create(**{**values, **extra})

    def bill(self, value="100", status="sent"):
        inv = Invoice.objects.create(business=self.company, job=self.job, contact=self.customer,
                                     issue_date=date(2026, 6, 1), status=status)
        InvoiceItem.objects.create(business=self.company, invoice=inv, description="Shoot", qty=D(1),
                                   unit_price=D(value), subcategory=self.sale)
        return inv

    def miles(self, year=2026, start=0, end=10, **extra):
        return VehicleMiles.objects.create(business=self.company, date=date(year, 5, 1), job=self.job,
                                          vehicle=self.car, begin=D(start), end=D(end), **extra)

    def document(self):
        return JobDocument.objects.create(business=self.company, job=self.job, original_filename="survey.pdf",
                                          file=SimpleUploadedFile("survey.pdf", b"%PDF-1.7\nfixture"))

    def final(self, action, job=None):
        url = self.url("ledger:job_" + action, job)
        view = self.client.get(url, {"step": "confirm"})
        self.assertEqual(view.status_code, 200)
        return self.client.post(url, {"proof": view.context["proof"]})


class JobFinancialTests(JobFinancialFixture, TestCase):
    def test_empty_dashboard_and_zero_income(self):
        response = self.client.get(self.url("ledger:job_detail"))
        self.assertContains(response, "No activity has been associated")
        f = response.context["figures"]
        self.assertEqual((f.invoiced, f.outstanding, f.expenses, f.profit, f.miles), (0, 0, 0, 0, 0))
        self.assertEqual(sum(f.counts.values()), 0)
        self.assertIsNone(f.margin)
        self.posting(self.cost, "50")
        self.assertEqual(job_figures(self.job).profit, -50)
        self.assertContains(self.client.get(self.url("reports:job_profitability")), "Unavailable · no income")

    def test_reference_example_and_classified_tax(self):
        self.posting(self.sale, "3700")
        self.assertEqual(job_figures(self.job).margin, 100)
        meals = self.category("Meals", "expense", "meals", "meals_50")
        other = self.category("Private portion", "expense", "other_expenses_part_v", "nondeductible")
        fuel = self.category("Rental fuel", "expense", "travel")
        for sc, value in ((fuel, "450"), (self.cost, "250"), (meals, "150"), (other, "75")):
            self.posting(sc, value)
        f = job_figures(self.job, with_tax=True)
        self.assertEqual((f.income, f.expenses, f.profit, f.margin), (3700, 925, 2775, 75))
        self.assertEqual((f.taxable, f.nonvehicle, f.nondeductible), (3700, 775, 150))
        self.assertIn(("Meals", D("150"), D("16.22")), f.breakdown)
        self.sale.tax_enabled = False
        self.sale.save()
        self.assertEqual(job_figures(self.job, with_tax=True).taxable, 0)

    def test_invoices_live_items_payments_and_number_fallback(self):
        paid = self.bill("100")
        receipt = self.posting(self.sale, "45", job=None, invoice_number=paid.invoice_number)
        paid.income_transaction = receipt
        paid.save()
        InvoicePayment.objects.create(business=self.company, invoice=paid, amount=D("20"))
        InvoicePayment.objects.create(business=self.company, invoice=paid, amount=D("25"))
        extra = self.bill("200")
        self.posting(self.sale, "125", job=None, invoice_number=extra.invoice_number)
        self.bill("7", "draft")
        self.bill("5", "void")
        self.bill("80")
        self.posting(self.sale, "10")
        self.posting(self.cost, "25")
        self.posting(self.cost, "5", is_refund=True)
        f = job_figures(self.job)
        self.assertEqual((f.invoiced, f.outstanding, f.income, f.expenses), (380, 210, 180, 20))
        self.assertEqual(f.counts, {"invoices": 5, "transactions": 3, "mileage": 0})
        self.assertEqual(len(f.recent), 5)
        self.assertEqual(f.recent, sorted(f.recent, reverse=True))
        self.posting(self.sale, "5", is_refund=True, invoice_number=paid.invoice_number)
        self.assertEqual(job_figures(self.job).income, 175)
        unnumbered = self.bill("15")
        Invoice.objects.filter(pk=unnumbered.pk).update(invoice_number="")
        InvoicePayment.objects.create(business=self.company, invoice=unnumbered, amount=D("4"))
        after = job_figures(self.job)
        self.assertEqual((after.income, after.outstanding), (179, 226))

    def test_transaction_job_form_create_and_reassign(self):
        url = self.form_url("ledger:transaction_create")
        form = self.client.get(url).context["form"]
        self.assertEqual((form.initial["job"], form.initial["contact"], form.initial["date"]),
                         (self.job.pk, self.customer.pk, timezone.localdate()))
        data = {"date": "2026-06-01", "amount": "25", "description": "Trip", "equipment_mode": "none"}
        for sc in (self.sale, self.cost):
            response = self.client.post(url, {**data, "subcategory": sc.pk})
            self.assertRedirects(response, self.url("ledger:job_detail"))
        entry = self.job.transactions.get(subcategory=self.cost)
        update = reverse("ledger:transaction_update", args=[entry.pk])
        self.assertRedirects(self.client.post(update, {**data, "subcategory": self.cost.pk, "job": self.second.pk,
                                                       "revision": entry.updated_at.isoformat()}),
                             reverse("ledger:transaction_list"))
        self.assertEqual(job_figures(self.job).expenses, 0)
        self.assertEqual(job_figures(self.second).expenses, 25)
        self.assertContains(self.client.post(url, {**data, "subcategory": self.cost.pk, "job": self.foreign.pk}),
                            "differs from the originating job")

    def test_invoice_job_form_numbering_client_and_reassignment(self):
        url = self.form_url("invoices:invoice_create")
        response = self.client.get(url)
        self.assertEqual(response.context["form"].initial["job"], self.job.pk)
        self.assertContains(response, self.url("ledger:job_detail"))
        data = {"issue_date": "2026-06-01", "contact": self.customer.pk, "items-TOTAL_FORMS": 0,
                "items-INITIAL_FORMS": 0, "items-MIN_NUM_FORMS": 0, "items-MAX_NUM_FORMS": 1000}
        for number in ("260001", "260002"):
            self.assertRedirects(self.client.post(url, {**data, "invoice_number": number}), self.url("ledger:job_detail"))
        self.assertEqual(self.job.invoices.count(), 2)
        self.assertEqual(self.job.transactions.count(), 0)
        inv = self.job.invoices.first()
        self.assertEqual(inv.bill_to_name, self.customer.display_name)
        update = reverse("invoices:invoice_update", args=[inv.pk])
        self.assertRedirects(self.client.post(update, {**data, "invoice_number": inv.invoice_number, "job": self.second.pk}),
                             reverse("invoices:invoice_detail", args=[inv.pk]))
        other_contact = Contact.objects.create(business=self.company, display_name="Wrong client", is_customer=True)
        self.assertContains(self.client.post(url, {**data, "contact": other_contact.pk}), "client assigned to this job")
        self.assertContains(self.client.post(url, {**data, "job": self.foreign.pk}), "differs from the originating job")

    def test_mileage_forms_views_and_filters(self):
        url = self.form_url("vehicles:vehicle_miles_add")
        self.assertEqual(self.client.get(url).context["form"].initial["job"], self.job.pk)
        data = {"date": "2025-06-01", "vehicle": self.car.pk, "mileage_type": "business", "begin": "100", "end": "125"}
        self.assertRedirects(self.client.post(url, data), self.url("ledger:job_detail"))
        trip = self.job.mileage_entries.get()
        self.miles(2026, 200, 220)
        for name, label in (("vehicles:vehicle_miles_list", "miles_entries"), ("invoices:invoice_list", "invoices"),
                            ("ledger:transaction_list", "transactions")):
            link = reverse(name, query={"job": self.job.pk})
            self.assertContains(self.client.get(self.url("ledger:job_detail")), link)
            response = self.client.get(link)
            self.assertTrue(all(r.job_id == self.job.pk for r in response.context[label]))
        self.assertEqual(job_figures(self.job).miles, 45)
        response = self.client.post(reverse("vehicles:vehicle_miles_edit", args=[trip.pk]), {**data, "job": self.second.pk})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(job_figures(self.job).miles, 20)
        self.assertContains(self.client.post(url, {**data, "job": self.foreign.pk}), "differs from the originating job")

    def test_mileage_election_rate_year_and_uncertainty(self):
        self.miles(2025)
        self.miles(2026, 10, 30)
        self.miles(2026, 30, 32, mileage_type="commuting")
        self.assertIsNone(job_figures(self.job, with_tax=True).mileage_deduction)
        for year, rate in ((2025, "0.67"), (2026, "0.70")):
            VehicleYear.objects.create(business=self.company, vehicle=self.car, year=year, odometer_start=100 * (year - 2025),
                                       odometer_end=100 * (year - 2024), standard_mileage_rate=D(rate), deduction_method="standard_mileage",
                                       deduction_method_confirmed=True)
        f = job_figures(self.job, with_tax=True)
        self.assertEqual((f.miles, f.mileage_deduction, f.profit), (30, D("20.70"), 0))
        VehicleYear.objects.filter(year=2026).update(deduction_method="actual_expenses")
        self.assertEqual(job_figures(self.job, with_tax=True).mileage_deduction, D("6.70"))
        VehicleYear.objects.filter(year=2025).update(standard_mileage_rate=None)
        self.assertIsNone(job_figures(self.job, with_tax=True).mileage_deduction)

    def test_vehicle_allowance_and_unknown_expense(self):
        self.miles(start=0, end=60)
        annual = VehicleYear.objects.create(business=self.company, vehicle=self.car, year=2026,
                                           odometer_start=0, odometer_end=100, standard_mileage_rate=D("0.70"),
                                           deduction_method="actual_expenses", deduction_method_confirmed=True)
        gas = self.category("Truck fuel", "expense", "car_truck")
        gas.requires_vehicle = True
        gas.save()
        tx = self.posting(gas, "100", vehicle=self.car)
        VehicleTaxClassification.objects.create(business=self.company, posting=tx, actor=self.owner, reason="Fixture",
                                                classification=VehicleTaxClass.OPERATING, allocation=VehicleTaxAllocation.ANNUAL)
        self.posting(self.category("Unclassified expense", "expense", ""), "25")
        actual = job_figures(self.job, with_tax=True)
        self.assertEqual((actual.profit, actual.vehicle, actual.mileage_deduction), (-125, 60, 0))
        self.assertTrue(any("no Schedule C" in item for item in actual.issues))
        annual.deduction_method = VehicleYear.DeductionMethod.STANDARD_MILEAGE
        annual.save()
        standard = job_figures(self.job, with_tax=True)
        self.assertEqual((standard.profit, standard.vehicle, standard.mileage_deduction), (-125, 0, 42))

    def test_empty_archive_and_restore_and_read_only_download(self):
        old_proof = self.client.get(self.url("ledger:job_delete"), {"step": "confirm"}).context["proof"]
        self.assertEqual(self.final("archive").status_code, 302)
        job = self.url("reports:job_archive_zip")
        archive = self.client.get(job)
        with ZipFile(BytesIO(b"".join(archive.streaming_content))) as content:
            self.assertEqual(set(content.namelist()), {"Job Summary.pdf", "Job Profitability Report.pdf"})
        self.assertEqual(self.final("restore").status_code, 302)
        self.assertContains(self.client.get(self.url("ledger:job_detail")), "Add Transaction")
        self.assertEqual(self.client.post(self.url("ledger:job_delete"), {"proof": old_proof}).status_code, 400)
        printed = self.client.get(self.url("reports:job_profitability", print="1"))
        self.assertContains(printed, "window.print()")
        self.assertNotContains(printed, "suiteMobileSidebar")

    def test_archive_filters_restore_and_invoice_payable(self):
        self.job.is_active = False
        self.job.save()
        self.posting(self.cost, "10")
        inv = self.bill()
        self.document()
        self.miles()
        self.assertEqual(self.final("archive").status_code, 302)
        self.job.refresh_from_db()
        self.assertEqual(self.job.archived_by, self.owner)
        self.assertFalse(self.job.is_active)
        self.assertContains(self.client.get(self.url("ledger:job_detail")), "This job is archived.")
        self.assertEqual(self.client.get(self.url("ledger:job_update")).status_code, 404)
        for form in ["ledger:transaction_create", "invoices:invoice_create", "vehicles:vehicle_miles_add"]:
            self.assertEqual(self.client.post(self.form_url(form), {}).status_code, 404)
        self.assertEqual(job_figures(self.job).profit, -10)
        self.assertNotIn(self.job, self.client.get(reverse("ledger:job_list")).context["jobs"])
        for scope in ("archived", "all"):
            self.assertEqual(list(self.client.get(reverse("ledger:job_list"), {"archive": scope, "active": "0",
                                       "client": self.customer.pk, "q": "Survey", "year": 2026}).context["jobs"]), [self.job])
        mark_paid(invoice=inv)
        self.assertEqual(job_figures(self.job).profit, 90)
        self.assertContains(self.client.get(self.url("ledger:job_delete")), "already archived")
        self.assertEqual(self.final("restore").status_code, 302)
        self.job.refresh_from_db()
        self.assertFalse(self.job.is_active)
        self.assertIsNone(self.job.archived_at)
        self.assertEqual(job_figures(self.job).profit, 90)
        self.assertEqual(LogEntry.objects.filter(user=self.owner).count(), 2)

    def test_protected_delete_checks_records_again(self):
        url = self.url("ledger:job_delete")
        self.assertContains(self.client.get(url), "There are no protected records")
        final = self.client.get(url, {"step": "confirm"})
        self.assertContains(final, "Confirm Job Deletion")
        self.posting(self.cost, "0")
        self.assertContains(self.client.post(url, {"proof": final.context["proof"]}), "Job Cannot Be Deleted", status_code=409)
        self.assertEqual(self.job.transactions.count(), 1)
        protected = self.client.get(url, {"step": "confirm"})
        self.assertContains(protected, "Confirm Job Archive")
        self.assertEqual(self.client.post(self.url("ledger:job_archive"), {"proof": protected.context["proof"]}).status_code, 302)
        self.job.refresh_from_db()
        self.assertIsNotNone(self.job.archived_at)

    def test_refunds_unclassified_receipts_and_non_cash_postings(self):
        invoice = self.bill("500")
        self.posting(self.sale, "300", invoice_number=invoice.invoice_number)
        InvoicePayment.objects.create(business=self.company, invoice=invoice, amount=D("100"))
        self.posting(self.sale, "25")
        self.posting(self.sale, "5", is_refund=True)
        transfer = self.posting(self.cost, "200")
        Transaction.objects.filter(pk=transfer.pk).update(trans_type="liability")
        f = job_figures(self.job, with_tax=True)
        self.assertEqual((f.income, f.expenses, f.taxable), (120, 0, 20))
        self.assertTrue(any("Taxability is unavailable" in issue for issue in f.issues))

    def test_empty_delete_only_removes_owned_planning(self):
        JobSpecialRequest.objects.create(business=self.company, job=self.job, request="Quiet setup")
        url = self.url("ledger:job_delete")
        self.assertEqual(self.client.post(url).status_code, 400)
        self.assertEqual(self.final("delete").status_code, 302)
        self.assertFalse(Job.objects.filter(pk=self.job.pk).exists())
        self.assertTrue(Job.objects.filter(pk=self.second.pk).exists())
        self.assertEqual(self.client.post(url).status_code, 404)

    def test_each_protected_relation_blocks_bulk_and_detail_delete(self):
        for label, factory in (("Invoices", lambda: self.bill("0", "draft")), ("Transactions", lambda: self.posting(self.cost, "0")),
                               ("Mileage records", self.miles), ("Documents", self.document),
                               ("Operations plans", lambda: OpsPlan.objects.create(business=self.company, job=self.job, plan_year=2026))):
            with self.subTest(label=label):
                record = factory()
                self.assertContains(self.client.get(self.url("ledger:job_delete")), label + ": 1")
                with self.assertRaises(ProtectedError):
                    Job.objects.filter(pk=self.job.pk).delete()
                record.delete()

    def test_roles_cross_business_and_csrf(self):
        for route in ("reports:job_profitability", "reports:job_profitability_pdf", "reports:job_archive_zip", "ledger:job_delete"):
            self.assertEqual(self.client.get(self.url(route, self.foreign)).status_code, 404)
            self.assertEqual(Client().get(self.url(route)).status_code, 302)
        for name in ("vehicles:vehicle_miles_add", "ledger:transaction_create", "invoices:invoice_create"):
            self.assertEqual(self.client.get(reverse(name), {"from_job": self.foreign.pk}).status_code, 404)
        enforced = Client(enforce_csrf_checks=True)
        enforced.force_login(self.owner)
        self.assertEqual(enforced.post(self.url("ledger:job_delete")).status_code, 403)
        self.client.force_login(self.viewer)
        for route in ("ledger:job_archive", "ledger:job_restore", "ledger:job_delete"):
            self.assertEqual(self.client.post(self.url(route)).status_code, 403)
        self.assertContains(self.client.get(self.url("reports:job_profitability")), "Job Profitability Report")

    def test_pdf_zip_content_and_missing_files(self):
        self.job.is_drone_job = True
        self.job.save()
        self.posting(self.sale, "3700")
        self.miles()
        inv = self.bill()
        updated = inv.updated_at
        JobSpecialRequest.objects.create(business=self.company, job=self.job, request="Quiet setup")
        docs = [self.document(), self.document()]
        JobDocument.objects.filter(pk__in=[d.pk for d in docs]).update(original_filename="../../survey.pdf")
        response = self.client.get(self.url("reports:job_archive_zip"))
        self.assertEqual(response.status_code, 200)
        with ZipFile(BytesIO(b"".join(response.streaming_content))) as archive:
            names = set(archive.namelist())
            self.assertEqual(len(names), 9)
            self.assertTrue({"Transactions/Transactions.csv", "Mileage/Mileage.csv", "Drone Operations.pdf",
                             "Special Requests.pdf", "Job Summary.pdf", "Job Profitability Report.pdf"} <= names)
            self.assertFalse(any(".." in n for n in names))
            for path in ("Documents/survey.pdf", "Documents/survey-2.pdf"):
                self.assertEqual(archive.read(path), b"%PDF-1.7\nfixture")
        inv.refresh_from_db()
        self.assertEqual(inv.updated_at, updated)
        pdf = self.client.get(self.url("reports:job_profitability_pdf"))
        content = "".join(p.extract_text() for p in PdfReader(BytesIO(pdf.content)).pages)
        self.assertIn("$3,700.00", content)
        self.assertIn("Tax summary", content)
        self.assertNotIn("Download PDF", content)
        self.assertContains(self.client.get(self.url("reports:job_profitability")), "$3,700.00")
        docs[0].file.storage.delete(docs[0].file.name)
        self.assertContains(self.client.get(self.url("reports:job_archive_zip")), "Could not retrieve document", status_code=409)


class JobDeletionRaceTests(TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update")
    def test_committing_zero_value_invoice_while_delete_waits(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event

        from django.db import close_old_connections, connection, connections, transaction

        business = Business.objects.create(name="Lock fixture")
        user = get_user_model().objects.create_user("lock-owner")
        BusinessMembership.objects.create(user=user, business=business, role="owner")
        CompanyProfile.objects.create(business=business, company_name=business.name)
        customer = Contact.objects.create(business=business, display_name="Customer", is_customer=True)
        job = Job.objects.create(business=business, label="Concurrency")
        self.client.force_login(user)
        url = reverse("ledger:job_delete", args=[job.pk])
        proof = self.client.get(url, {"step": "confirm"}).context["proof"]
        started = Event()
        session = self.client.cookies.copy()

        def submit():
            close_old_connections()
            try:
                client = Client()
                client.cookies.update(session)

                def observe(execute, sql, params, many, context):
                    if "FOR UPDATE" in sql and "ledger_job" in sql:
                        started.set()
                    return execute(sql, params, many, context)

                with connection.execute_wrapper(observe):
                    return client.post(url, {"proof": proof}).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as workers:
            with transaction.atomic():
                Job.objects.select_for_update().get(pk=job.pk)
                Invoice.objects.create(business=business, contact=customer, job=job)
                pending = workers.submit(submit)
                self.assertTrue(started.wait(5))
            self.assertEqual(pending.result(timeout=10), 409)
        self.assertTrue(Job.objects.filter(pk=job.pk, archived_at__isnull=True).exists())
        self.assertEqual(job.invoices.count(), 1)
