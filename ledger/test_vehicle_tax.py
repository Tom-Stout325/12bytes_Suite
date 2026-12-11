from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from io import StringIO
from threading import Barrier
from unittest import skipUnless

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import IntegrityError, close_old_connections, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import Client, TestCase, TransactionTestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.models import CompanyProfile
from assets.financials import with_equipment_finances
from assets.models import Asset, AssetType
from core.models import Business, BusinessMembership
from ledger.models import Category, RecurringExpense, SubCategory, Transaction, VehicleTaxClassification
from ledger.vehicle_tax_choices import VehicleTaxAllocation as A, VehicleTaxClass as C
from reports.profit_loss import build_profit_loss_single
from reports.schedule_c import build_schedule_c_lines
from reports.tax_packet import TaxPacketOptions, build_tax_packet_context
from vehicles.models import Vehicle, VehicleLoan, VehicleMiles, VehicleYear
from vehicles.tax_calculation import calculate_vehicle_tax

YEAR = 2025
DAY = date(YEAR, 6, 1)


class VehicleTaxTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.business = Business.objects.create(name="Tax review")
        cls.foreign = Business.objects.create(name="Foreign")
        cls.user = get_user_model().objects.create_user("tax-reviewer")
        cls.membership = BusinessMembership.objects.create(
            business=cls.business, user=cls.user, role=BusinessMembership.Role.OWNER,
        )
        CompanyProfile.objects.create(business=cls.business, company_name="Tax review")
        cls.asset_type = AssetType.objects.create(business=cls.business, name="Equipment")
        cls.category = Category.objects.create(
            business=cls.business, name="Vehicle", category_type="expense", schedule_c_line="car_truck",
        )
        cls.expenses = SubCategory.objects.create(
            business=cls.business, category=cls.category, name="Operating", requires_vehicle=True,
        )
        cls.office = SubCategory.objects.create(
            business=cls.business, category=cls.category, name="Office", schedule_c_line="office",
        )

    def setUp(self):
        self.client.force_login(self.user)

    def fleet(self, label="Truck", *, method="actual_expenses", miles=75, rate="0.70", confirmed=True,
              year=YEAR, end=100, asset=None, interest=None):
        vehicle = Vehicle.objects.create(business=self.business, label=label, asset=asset)
        VehicleYear.objects.create(
            business=self.business, vehicle=vehicle, year=year, odometer_start=0, odometer_end=end,
            standard_mileage_rate=Decimal(rate) if rate is not None else None, annual_interest_paid=interest,
            deduction_method=method, deduction_method_confirmed=confirmed,
        )
        if miles:
            VehicleMiles.objects.create(
                business=self.business, vehicle=vehicle, date=date(year, 5, 1), begin=0, end=miles,
            )
        return vehicle

    def post(self, amount, *, vehicle=None, asset=None, day=DAY, subcategory=None, **fields):
        return Transaction.objects.create(
            business=self.business, amount=amount, description="Posting", date=day,
            subcategory=subcategory or self.expenses, vehicle=vehicle, asset=asset, **fields,
        )

    def review(self, posting, classification=C.OPERATING, allocation=A.ANNUAL, **kwargs):
        return VehicleTaxClassification.objects.create(
            business=self.business, posting=posting, actor=self.user, reason="Reviewed receipt",
            classification=classification, allocation=allocation, **kwargs,
        )

    def result(self, vehicle, year=YEAR):
        return calculate_vehicle_tax(business=self.business, year=year, vehicle_id=vehicle.pk)[0]

    def asset(self, name="Camper"):
        return Asset.objects.create(
            business=self.business, asset_type=self.asset_type, name=name, purchase_date=DAY, purchase_price=8000,
        )

    def test_financial_acceptance_cases(self):
        for label, methods, book, schedule, profit in (
            ("A", ("standard_mileage",), 68000, 34000, 66000),
            ("B", ("actual_expenses",), 68000, 29000, 71000),
            ("C", ("standard_mileage", "actual_expenses"), 56000, 43000, 57000),
            ("D", ("actual_expenses",), 68000, 29000, 71000),
        ):
            with self.subTest(case=label), transaction.atomic():
                sales = SubCategory.objects.create(
                    business=self.business, name="Sales", account_type="income",
                    category=Category.objects.create(business=self.business, name="Sales", category_type="income"),
                )
                self.post(100000, subcategory=sales)
                self.post(20000, subcategory=self.office)
                asset = self.asset() if label == "D" else None
                for index, method in enumerate(methods):
                    vehicle = self.fleet(
                        str(index), method=method, miles=20000 if method == "standard_mileage" else 75,
                        end=25000 if method == "standard_mileage" else 100, asset=asset,
                    )
                    tx = self.post(12000, vehicle=vehicle, asset=asset, **(
                        {"asset_transaction_purpose": "operating_expense"} if asset else {}
                    ))
                    self.review(tx)
                before = list(Transaction.objects.values().order_by("pk"))
                existing_schedule = build_schedule_c_lines(business=self.business, year=YEAR)[1]
                pl = build_profit_loss_single(business=self.business, year=YEAR)
                results = calculate_vehicle_tax(business=self.business, year=YEAR)
                self.assertTrue(all(not result.review for result in results))
                self.assertEqual(pl.net_profit, book)
                self.assertEqual(sum(r.allowable_expenses for r in results) + 20000, schedule)
                self.assertEqual(pl.net_profit + sum(r.book_to_tax_adjustment for r in results), profit)
                self.assertEqual(before, list(Transaction.objects.values().order_by("pk")))
                self.assertEqual(existing_schedule, schedule)
                self.assertEqual(existing_schedule, build_schedule_c_lines(business=self.business, year=YEAR)[1])
                packet = build_tax_packet_context(None, business=self.business, year=YEAR, options=TaxPacketOptions())
                self.assertEqual(packet["estimated_taxable_business_income"], profit)
                self.assertEqual(packet["schedule_total"], schedule)
                if asset:
                    value = with_equipment_finances(Asset.objects.filter(pk=asset.pk), business=self.business, year=YEAR).get()
                    self.assertEqual(value.ownership_cost, 20000)
                    self.assertEqual(sum(len(result.postings) for result in results), 1)
                transaction.set_rollback(True)

    def test_allocation_exclusions_separate_expenses_and_interest(self):
        vehicle = self.fleet(interest=Decimal("100"))
        for amount, classification, allocation in (
            (100, C.OPERATING, A.ANNUAL), (100, C.OPERATING, A.ALLOCATED),
            (50, C.PARKING_TOLLS, A.DIRECT), (90, C.OPERATING, A.PERSONAL),
            (100, C.INTEREST, A.ANNUAL), (40, C.PROPERTY_TAX, A.ANNUAL),
            (40, C.LEASE, A.ANNUAL), (500, C.PERSONAL, A.DIRECT),
        ):
            self.review(self.post(amount, vehicle=vehicle), classification, allocation)
        for name, account, classification in (("Principal", "liability", C.PRINCIPAL), ("Acquisition", "asset", C.ACQUISITION)):
            subcategory = SubCategory.objects.create(
                business=self.business, category=self.category, name=name, account_type=account, requires_vehicle=True,
            )
            self.review(self.post(900, vehicle=vehicle, subcategory=subcategory), classification)
        result = self.result(vehicle)
        self.assertFalse(result.review)
        self.assertEqual(result.eligible_actual_expenses, 205)
        self.assertEqual(result.parking_and_tolls, 50)
        self.assertEqual(result.property_tax, 30)
        self.assertEqual(result.eligible_interest, 75)
        self.assertEqual(result.interest_source, "ledger_reconciled")
        self.assertEqual(result.allowable_expenses, 360)

    def test_smr_separate_items_and_unverified_loan_schedule(self):
        vehicle = self.fleet(method="standard_mileage")
        self.review(self.post(450, vehicle=vehicle), C.LEASE)
        self.review(self.post(10, vehicle=vehicle), C.PARKING_TOLLS, A.DIRECT)
        loan = VehicleLoan.objects.create(
            business=self.business, vehicle=vehicle, purchase_date=DAY,
            original_loan_amount=1000, annual_interest_rate=10, number_of_payments=4,
        )
        loan.regenerate_schedule()
        result = self.result(vehicle)
        self.assertEqual(result.smr_covered_expenses, 450)
        self.assertEqual(result.mileage_deduction, Decimal("52.50"))
        self.assertEqual(result.eligible_interest, 0)
        self.assertIn("scheduled_interest_unverified", [item.code for item in result.review])
        self.review(self.post(20, vehicle=vehicle), C.INTEREST, A.ANNUAL)
        self.assertEqual(self.result(vehicle).eligible_interest, 15)

    def test_missing_and_confirmed_zero_mileage_rate_and_election(self):
        for label, options, code, expected in (
            ("zero use", {"miles": 0}, None, 0),
            ("unknown use", {"miles": 0, "end": None}, "unresolved_business_allocation", None),
            ("unconfirmed", {"confirmed": False}, "unconfirmed_election", None),
            ("missing rate", {"method": "standard_mileage", "rate": None}, "missing_mileage_rate", 0),
        ):
            with self.subTest(label=label):
                v = self.fleet(label, **options)
                self.review(self.post(100, vehicle=v))
                result = self.result(v)
                self.assertEqual(result.postings[0].allowable_amount, expected)
                self.assertIn(code, [item.code for item in result.review] or [None])
        legacy = Vehicle.objects.create(business=self.business, label="No annual record")
        self.review(self.post(100, vehicle=legacy))
        self.assertIn("missing_vehicle_year", [i.code for i in self.result(legacy).review])

    def test_refunds_reimbursement_and_incompatible_depreciation(self):
        v = self.fleet(method="standard_mileage")
        original = self.post(10, vehicle=v)
        self.review(original)
        self.review(self.post(25, vehicle=v, is_refund=True), original_posting=original)
        self.review(self.post(5, vehicle=v), C.REIMBURSEMENT)
        older = self.post(10, vehicle=v, day=date(2024, 12, 31))
        self.review(self.post(10, vehicle=v, is_refund=True), original_posting=older)
        self.review(self.post(30, vehicle=v), C.BONUS)
        result = self.result(v)
        self.assertEqual(result.smr_covered_expenses, -15)
        self.assertEqual(result.recorded_expenses, 10)
        self.assertEqual({item.code for item in result.review}, {
            "cross_year_refund", "unresolved_reimbursement", "incompatible_smr_depreciation",
        })

    def test_attribution_rental_and_independent_equipment(self):
        linked = self.asset("Vehicle asset")
        v = self.fleet(asset=linked)
        other = self.fleet("Other")
        foreign = Vehicle.objects.create(business=self.foreign, label="Foreign")
        for name in ("Camper fuel", "Generator repairs"):
            self.post(300, asset=self.asset(name), subcategory=self.office, asset_transaction_purpose="maintenance")
        self.post(25, asset=linked, vehicle=other, asset_transaction_purpose="repair")
        self.post(20, asset=linked, subcategory=self.office, asset_transaction_purpose="repair")
        ambiguous = self.post(10, subcategory=self.office)
        self.review(ambiguous)
        rogue = self.post(10, vehicle=v)
        Transaction.objects.filter(pk=rogue.pk).update(vehicle=foreign)
        rental = SubCategory.objects.create(
            business=self.business, category=self.category, name="Rental", requires_transport=True,
        )
        self.review(self.post(60, subcategory=rental, transport_type="rental_car"), C.OPERATING, A.DIRECT)
        with CaptureQueriesContext(connection) as queries:
            results = calculate_vehicle_tax(business=self.business, year=YEAR)
        self.assertLessEqual(len(queries), 7)
        self.assertEqual(sum(len(row.postings) for row in results), 5)
        self.assertEqual({i.code for row in results for i in row.review}, {
            "conflicting_vehicle_asset", "asset_only_vehicle", "missing_vehicle", "inconsistent_business",
        })
        self.assertEqual(next(row for row in results if row.attribution == "rental").allowable_expenses, 60)
        self.assertFalse(calculate_vehicle_tax(business=self.foreign, year=YEAR))

    def test_defaults_are_prospective_and_review_is_versioned(self):
        v = self.fleet()
        earlier = self.post(40, vehicle=v)
        for classification in (C.OPERATING, C.PERSONAL):
            VehicleTaxClassification.objects.create(
                business=self.business, subcategory=self.expenses, classification=classification,
                allocation=A.ANNUAL, reason="Policy", actor=self.user, effective_from=DAY,
            )
            if classification == C.OPERATING:
                after_first = self.post(100, vehicle=v)
        after_second = self.post(200, vehicle=v)
        self.review(after_first, C.OPERATING, A.ALLOCATED)
        self.review(after_first, C.PARKING_TOLLS, A.DIRECT)
        summary = {row.posting_id: row for row in self.result(v).postings}
        self.assertIsNone(summary[earlier.pk].allowable_amount)
        self.assertEqual(summary[after_first.pk].classification, C.PARKING_TOLLS)
        self.assertEqual(summary[after_second.pk].allowable_amount, 0)
        self.assertEqual(after_first.vehicle_tax_decisions.count(), 2)
        Transaction.objects.filter(pk=after_first.pk).update(amount=101)
        self.assertIn("stale_posting_review", [i.code for i in self.result(v).review])

    def test_recurring_posting_uses_its_own_annual_election(self):
        v = self.fleet(method="standard_mileage")
        VehicleYear.objects.create(
            business=self.business, vehicle=v, year=2026, odometer_start=100, odometer_end=200,
            deduction_method="actual_expenses", deduction_method_confirmed=True,
        )
        recurring = RecurringExpense.objects.create(
            business=self.business, vehicle=v, subcategory=self.expenses, amount=100,
            name="Maintenance", description="Maintenance", next_run_date=date(2025, 12, 1),
        )
        for year, month in ((2025, 12), (2026, 1)):
            created, posting, _ = recurring.process(as_of=date(year, month, 1))
            self.assertTrue(created)
            self.review(posting, C.OPERATING, A.ALLOCATED)
        self.assertEqual(self.result(v).smr_covered_expenses, 100)
        self.assertEqual(self.result(v, 2026).eligible_actual_expenses, 100)

    def test_permissions_advances_and_nonblocking_entry(self):
        v = self.fleet()
        tx_url = reverse("ledger:transaction_create")
        option_url = reverse("ledger:subcategory_vehicle_tax", args=[self.expenses.pk])
        tax_data = {"classification": C.OPERATING, "allocation": A.ANNUAL, "reason": "Receipts"}
        owner_response = self.client.post(option_url, tax_data)
        self.assertEqual(owner_response.status_code, 302, getattr(owner_response, "context", None))
        self.assertContains(self.client.post(option_url, tax_data), "Another review was saved.")
        self.membership.role = BusinessMembership.Role.MEMBER
        self.membership.save()
        self.assertEqual(self.client.post(option_url, tax_data).status_code, 403)
        form = self.client.get(tx_url).context["form"]
        self.assertNotIn("deduction_method", form.fields)
        self.assertEqual(self.client.post(tx_url, {
            "date": DAY.isoformat(), "amount": "100.00", "description": "Unresolved entry",
            "subcategory": self.expenses.pk, "vehicle": v.pk, "equipment_mode": "none",
        }).status_code, 302)
        posting = Transaction.objects.get(description="Unresolved entry")
        self.assertIsNone(self.result(v).postings[0].allowable_amount)
        self.assertEqual(self.client.post(reverse("ledger:transaction_vehicle_tax", args=[posting.pk]), tax_data).status_code, 403)
        self.membership.role = BusinessMembership.Role.ADMIN
        self.membership.save()
        posting_url = reverse("ledger:transaction_vehicle_tax", args=[posting.pk])
        version = self.client.get(posting_url).context["form"]["posting_version"].value()
        Transaction.objects.filter(pk=posting.pk).update(amount=101)
        self.assertContains(self.client.post(posting_url, {**tax_data, "posting_version": version}), "The posting changed.")
        Transaction.objects.filter(pk=posting.pk).update(amount=100)
        response = self.client.post(posting_url, {**tax_data, "posting_version": version})
        self.assertEqual(response.status_code, 302, getattr(response, "context", None))
        self.assertEqual(self.result(v).allowable_expenses, 75)
        self.membership.role = BusinessMembership.Role.VIEWER
        self.membership.save()
        self.assertEqual(self.client.post(tx_url, {}).status_code, 403)
        self.assertEqual(self.client.post(option_url, tax_data).status_code, 403)

    def test_annual_confirmation_requires_owner_or_admin(self):
        v = self.fleet(confirmed=False)
        annual = v.years.get()
        url = reverse("vehicles:vehicle_year_edit", args=[annual.pk])
        payload = {
            "vehicle": v.pk, "year": YEAR, "odometer_start": "0", "odometer_end": "100",
            "deduction_method": "actual_expenses", "deduction_method_confirmed": "on",
        }
        self.assertContains(self.client.get(url), "Confirm this tax-year election")
        self.membership.role = BusinessMembership.Role.MEMBER
        self.membership.save()
        self.assertEqual(self.client.post(url, payload).status_code, 302)
        annual.refresh_from_db()
        self.assertFalse(annual.deduction_method_confirmed)
        self.membership.role = BusinessMembership.Role.ADMIN
        self.membership.save()
        self.assertEqual(self.client.post(url, payload).status_code, 302)
        annual.refresh_from_db()
        self.assertTrue(annual.deduction_method_confirmed)

    def test_conflicting_interest_counts_neither_source(self):
        v = self.fleet(interest=Decimal("80"))
        tx = self.post(100, vehicle=v)
        self.review(tx, C.INTEREST, A.ANNUAL)
        result = self.result(v)
        self.assertEqual(result.eligible_interest, 0)
        self.assertIsNone(result.postings[0].allowable_amount)
        self.assertIn("interest_sources_conflict", [item.code for item in result.review])
        self.assertEqual(result.unresolved_amount, 100)

    def test_review_command_is_read_only_and_business_scoped(self):
        self.post(100, vehicle=self.fleet())
        output = StringIO()
        call_command("review_vehicle_tax", business_id=self.business.pk, year=YEAR, stdout=output)
        self.assertIn("unclassified_vehicle_expense", output.getvalue())
        self.assertFalse(VehicleTaxClassification.objects.exists())
        output = StringIO()
        call_command("review_vehicle_tax", business_id=self.foreign.pk, year=YEAR, stdout=output)
        self.assertIn("Unresolved items: 0", output.getvalue())
        with transaction.atomic(), self.assertRaises(IntegrityError):
            VehicleTaxClassification.objects.bulk_create([
                VehicleTaxClassification(business=self.business, classification=C.OPERATING, reason="No target"),
            ])


class VehicleTaxMigrationTests(TransactionTestCase):
    def test_legacy_election_is_unconfirmed_and_postings_are_preserved(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        previous = [("ledger", "0009_equipment_purchase_submission"), ("vehicles", "0006_equipment_identification")]
        executor.migrate(previous)
        old = executor.loader.project_state(previous).apps
        business = old.get_model("core", "Business").objects.create(name="Legacy tax")
        vehicle = old.get_model("vehicles", "Vehicle").objects.create(business=business, label="Legacy car")
        annual = old.get_model("vehicles", "VehicleYear").objects.create(
            business=business, vehicle=vehicle, year=YEAR, odometer_start=0, deduction_method="actual_expenses",
        )
        MigrationExecutor(connection).migrate(latest)
        result = VehicleYear.objects.get(pk=annual.pk)
        self.assertEqual(result.deduction_method, "actual_expenses")
        self.assertFalse(result.deduction_method_confirmed)
        self.assertFalse(VehicleTaxClassification.objects.exists())


@skipUnless(connection.vendor == "postgresql", "Requires PostgreSQL row locking")
class VehicleTaxConcurrencyTests(TransactionTestCase):
    def test_concurrent_default_updates_preserve_single_review_revision(self):
        business = Business.objects.create(name="Tax concurrency")
        user = get_user_model().objects.create_user("concurrent-reviewer")
        BusinessMembership.objects.create(business=business, user=user, role=BusinessMembership.Role.OWNER)
        CompanyProfile.objects.create(business=business, company_name=business.name)
        category = Category.objects.create(business=business, name="Vehicle", category_type="expense")
        subcategory = SubCategory.objects.create(business=business, category=category, name="Operating")
        url = reverse("ledger:subcategory_vehicle_tax", args=[subcategory.pk])
        clients = [Client(), Client()]
        for client in clients:
            client.force_login(user)
        ready = Barrier(2)

        def submit(client, classification):
            close_old_connections()
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET lock_timeout = '5s'")
                ready.wait(timeout=5)
                return client.post(url, {
                    "classification": classification, "allocation": A.ANNUAL, "reason": "Concurrent review",
                }).status_code
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(submit, clients[0], C.OPERATING)
            second = pool.submit(submit, clients[1], C.LEASE)
            self.assertCountEqual([first.result(timeout=15), second.result(timeout=15)], [302, 200])
        self.assertEqual(VehicleTaxClassification.objects.filter(subcategory=subcategory).count(), 1)
