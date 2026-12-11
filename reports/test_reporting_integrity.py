from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from io import BytesIO
from threading import Barrier
from unittest import skipUnless

from django.contrib.auth import get_user_model
from django.db import close_old_connections, connection
from django.db.migrations.executor import MigrationExecutor
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse
from pypdf import PdfReader

from accounts.models import CompanyProfile
from assets.models import Asset, AssetType
from core.models import Business, BusinessMembership
from dashboard.views import _dashboard_payload
from ledger.models import BookPostingReview, Category, Section179Review, SubCategory, Transaction
from reports.profit_loss import build_profit_loss_single, build_profit_loss_yoy
from reports.schedule_c import build_schedule_c_report
from reports.tax_comparison import compare_vehicle_tax_reports
from reports.tax_packet import TaxPacketOptions, build_tax_packet_context
from vehicles.models import Vehicle, VehicleYear

YEAR = 2025


class ReportingIntegrityTests(TestCase):
    def setUp(self):
        self.business = Business.objects.create(name="Reporting business")
        self.other = Business.objects.create(name="Other business")
        self.user = get_user_model().objects.create_user("reporting-owner")
        self.membership = BusinessMembership.objects.create(
            user=self.user, business=self.business, role=BusinessMembership.Role.OWNER,
        )
        CompanyProfile.objects.create(business=self.business, company_name="Reporting business")
        self.client.force_login(self.user)
        self.kind = AssetType.objects.create(business=self.business, name="Equipment")

    def asset(self, *, service=date(YEAR, 5, 1), purchase=date(YEAR, 1, 1), amount=120, name="Independent generator"):
        return Asset.objects.create(
            business=self.business, asset_type=self.kind, name=name,
            purchase_date=purchase, placed_in_service_date=service, purchase_price=900, section_179_amount=amount,
        )

    def sub(self, name, posting_type, *, line="", category_type="expense"):
        category = Category.objects.create(
            business=self.business, name=name, category_type=category_type, schedule_c_line=line,
        )
        return SubCategory.objects.create(
            business=self.business, category=category, name=name, account_type=posting_type,
        )

    def post(self, subcategory, amount, *, asset=None, refund=False):
        return Transaction.objects.create(
            business=self.business, date=date(YEAR, 6, 1), description=subcategory.name,
            subcategory=subcategory, amount=amount, asset=asset, is_refund=refund,
            asset_transaction_purpose="unclassified" if asset else "",
        )

    def book_review(self, posting, treatment):
        return BookPostingReview.objects.create(
            business=self.business, posting=posting, treatment=treatment, actor=self.user, reason="Verified accounting entry",
        )

    def capital_review(self, asset, *, posting=None, amount=120):
        return Section179Review.objects.create(
            business=self.business, actor=self.user, asset=asset, evidence="Reviewer-verified tax worksheet",
            posting=posting, allowable_amount=amount,
        )

    def packet(self, year=YEAR):
        return build_tax_packet_context(None, business=self.business, year=year, options=TaxPacketOptions())

    def test_posting_types_reviewed_journals_and_signed_reversals(self):
        sales = self.sub("Sales", "income", category_type="income", line="gross_receipts")
        returns = self.sub("Return corrections", "income", category_type="income", line="returns_allowances")
        self.post(sales, 1000)
        self.post(sales, 20, refund=True)
        self.post(returns, 40)
        correction = self.post(returns, 10)
        Transaction.objects.filter(pk=correction.pk).update(is_refund=False)  # Imported reversal fixture.
        operating = self.sub("Supplies", "expense", line="supplies")
        self.post(operating, 100)
        self.post(operating, 15, refund=True)
        self.post(self.sub("Interest", "expense", line="interest_other"), 10)
        self.post(self.sub("Purchase", "asset"), 800)
        self.post(self.sub("Loan proceeds", "liability", category_type="income"), 300)
        self.post(self.sub("Loan principal", "liability"), 50)
        for name in ("Transfer", "Contribution", "Distribution"):
            posting = self.post(self.sub(name, "journal", category_type="income"), 200)
            self.book_review(posting, BookPostingReview.Treatment.BALANCE_SHEET)
        credit = self.post(self.sub("Revenue adjustment", "journal"), 20)
        self.book_review(credit, BookPostingReview.Treatment.INCOME)
        debit = self.post(self.sub("Expense adjustment", "journal"), 5)
        self.book_review(debit, BookPostingReview.Treatment.EXPENSE)
        depreciation = self.sub("Book depreciation", "journal", line="depreciation")
        for amount, refund in ((50, False), (10, True)):
            posting = self.post(depreciation, amount, refund=refund)
            self.book_review(posting, BookPostingReview.Treatment.DEPRECIATION)
        ambiguous = self.post(self.sub("Ambiguous journal", "journal"), 25)
        self.post(self.sub("Mismatched posting", "income"), 60)
        before = list(Transaction.objects.values().order_by("pk"))
        pl = build_profit_loss_single(business=self.business, year=YEAR)
        self.assertEqual((pl.net_sales, pl.total_expenses, pl.net_profit, pl.review_count), (970, 140, 830, 2))
        yoy = build_profit_loss_yoy(business=self.business, ending_year=YEAR)
        self.assertEqual(yoy.net_profit.totals[YEAR], 830)
        self.assertEqual(yoy.review_by_year[YEAR], 2)
        dashboard = _dashboard_payload(business=self.business, start_date=date(YEAR, 1, 1), end_date=date(YEAR, 12, 31))
        self.assertEqual(dashboard["net_total"], 830)
        packet = self.packet()
        self.assertEqual(packet["estimated_taxable_business_income"], 855)
        self.assertEqual(sum(list(dict(packet["reconciliation"]).values())[2:-1]), 855)
        self.assertTrue(packet["provisional"])
        self.assertContains(self.client.get(reverse("reports:tax_review"), {"year": YEAR, "reason": "ambiguous_book_journal"}),
                            reverse("reports:book_posting_review", args=[ambiguous.pk]))
        self.assertEqual(before, list(Transaction.objects.values().order_by("pk")))
        comparison = compare_vehicle_tax_reports(business=self.business, year=YEAR)
        self.assertEqual(comparison["corrected_book"]["profit"], 830)
        self.assertNotEqual(comparison["previous_book"]["profit"], 830)
        self.assertTrue(any(row["trans_type"] == "asset" for row in comparison["excluded_book_posting_types"]))

    def test_claim_source_is_counted_once_and_ordinary_book_depreciation_is_separate(self):
        asset = self.asset()
        sales = self.sub("Sales", "income", category_type="income", line="gross_receipts")
        self.post(sales, 1000)
        evidence = self.post(self.sub("Election expense", "expense", line="depreciation"), 120, asset=asset)
        ordinary = self.post(self.sub("Book depreciation", "journal", line="depreciation"), 160, asset=asset)
        self.book_review(ordinary, BookPostingReview.Treatment.DEPRECIATION)
        self.capital_review(asset, posting=evidence)
        schedule = build_schedule_c_report(business=self.business, year=YEAR)
        packet = self.packet()
        self.assertEqual(schedule.total, 120)
        self.assertEqual(packet["schedule_total"], 120)
        self.assertEqual(packet["estimated_taxable_business_income"], 880)
        self.assertEqual(packet["pl"].net_profit, 720)
        self.assertEqual(sum(list(dict(packet["reconciliation"]).values())[2:-1]), 880)
        self.assertEqual(schedule.capital.rows[0]["source_posting_id"], evidence.pk)
        self.assertTrue(packet["provisional"])
        for view, amount in (("profit_loss", "$720.00"), ("profit_loss_yoy", "$720.00"),
                             ("schedule_c", "$120.00"), ("tax_packet", "$880.00")):
            with self.subTest(view=view):
                html = self.client.get(reverse(f"reports:{view}"), {"year": YEAR})
                self.assertContains(html, amount)
                pdf = self.client.get(reverse(f"reports:{view}_pdf_preview"), {"year": YEAR})
                self.assertEqual(pdf.status_code, 200)
                text = "\n".join(page.extract_text() for page in PdfReader(BytesIO(pdf.content)).pages)
                self.assertIn(amount, text)

    def test_year_assignment_missing_dates_and_unsupported_claims(self):
        cross = self.asset(purchase=date(YEAR - 1, 12, 1), name="Placed in service following year")
        self.capital_review(cross)
        self.asset(service=None, name="Unknown service date")
        self.asset(name="No evidence")
        self.assertFalse(self.packet(YEAR - 1)["section_179"]["rows"])
        report = build_schedule_c_report(business=self.business, year=YEAR)
        self.assertEqual(report.total, 120)
        self.assertEqual({item.code for item in report.capital.review}, {
            "section179_service_date_missing", "section179_eligibility_unverified",
        })
        undated = next(row for row in report.capital.rows if row["issue"] == "section179_service_date_missing")
        self.assertIsNone(undated["placed_in_service_date"])
        previous = compare_vehicle_tax_reports(business=self.business, year=YEAR - 1)
        self.assertEqual(previous["section179"]["previous_recorded"], 120)
        self.assertFalse(previous["section179"]["assignments"])

    def test_conflicting_amount_multiple_sources_and_vehicle_smr(self):
        asset = self.asset()
        line = self.sub("Ledger capital evidence", "journal", line="depreciation")
        source = self.post(line, 100, asset=asset)
        self.book_review(source, BookPostingReview.Treatment.SECTION_179)
        self.capital_review(asset, posting=source)
        report = build_schedule_c_report(business=self.business, year=YEAR)
        self.assertEqual(report.total, 0)
        self.assertIn("section179_amount_conflict", [item.code for item in report.capital.review])
        duplicate = self.post(line, 120, asset=asset)
        report = build_schedule_c_report(business=self.business, year=YEAR)
        self.assertIn("section179_multiple_sources", [item.code for item in report.capital.review])
        self.book_review(duplicate, BookPostingReview.Treatment.BALANCE_SHEET)
        vehicle = Vehicle.objects.create(business=self.business, label="Legacy truck")
        Vehicle.objects.filter(pk=vehicle.pk).update(asset=asset)  # Historical association exists before current safeguards.
        annual = VehicleYear.objects.create(
            business=self.business, vehicle=vehicle, year=YEAR, odometer_start=0, odometer_end=100,
            deduction_method=VehicleYear.DeductionMethod.STANDARD_MILEAGE,
            deduction_method_confirmed=False, standard_mileage_rate=Decimal("0.70"),
        )
        self.assertIn("section179_vehicle_election_missing", [item.code for item in build_schedule_c_report(
            business=self.business, year=YEAR,
        ).capital.review])
        annual.deduction_method_confirmed = True
        annual.save()
        report = build_schedule_c_report(business=self.business, year=YEAR)
        self.assertIn("section179_smr_incompatible", [item.code for item in report.capital.review])
        self.assertEqual(report.total, 0)

    def test_explicit_ledger_section179_in_different_year_blocks_claim(self):
        asset = self.asset(service=date(YEAR + 1, 1, 1))
        source = self.post(self.sub("Capital evidence posted early", "journal", line="depreciation"), 120, asset=asset)
        self.book_review(source, BookPostingReview.Treatment.SECTION_179)
        self.capital_review(asset)
        year = build_schedule_c_report(business=self.business, year=YEAR + 1)
        self.assertEqual(year.total, 0)
        self.assertIn("section179_cross_year_source", [item.code for item in year.capital.review])
        self.assertEqual(build_schedule_c_report(business=self.business, year=YEAR).total, 0)

    def test_role_tenant_and_form_review(self):
        asset = self.asset()
        url = reverse("reports:section179_review", args=[asset.pk])
        form = self.client.get(url).context["form"]
        data = {"version": form["version"].value(), "allowable_amount": "120",
                "evidence": "Reviewed worksheet", "confirmed": "on"}
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertEqual(Section179Review.objects.get().actor, self.user)
        self.assertContains(self.client.post(url, data), "decision changed")
        self.assertEqual(self.packet()["section_179"]["allowed"], 120)
        self.assertFalse(self.packet()["provisional"])
        self.membership.role = BusinessMembership.Role.VIEWER
        self.membership.save()
        self.assertEqual(self.client.post(url, data).status_code, 403)
        self.assertContains(self.client.get(reverse("reports:tax_review"), {"year": YEAR}), "Tax Review")
        self.membership.role = BusinessMembership.Role.ADMIN
        self.membership.save()
        foreign_kind = AssetType.objects.create(business=self.other, name="Private equipment")
        foreign_asset = Asset.objects.create(
            business=self.other, asset_type=foreign_kind, purchase_date=date(YEAR, 1, 1), name="Foreign camera",
        )
        self.assertEqual(self.client.get(reverse("reports:section179_review", args=[foreign_asset.pk])).status_code, 404)

    def test_section179_form_only_lists_eligible_sources_with_descriptive_labels(self):
        asset = self.asset()
        repair = self.post(self.sub("Equipment repair", "expense", line="repairs"), 75, asset=asset)
        heading = self.sub("Depreciation category", "expense", line="depreciation")
        evidence = self.post(heading, 120, asset=asset)
        Transaction.objects.filter(pk=evidence.pk).update(description="Supported Section 179 source")
        refunded = self.post(heading, 20, asset=asset, refund=True)
        journal = self.post(self.sub("Journal", "journal"), 80, asset=asset)
        self.book_review(journal, BookPostingReview.Treatment.SECTION_179)
        ordinary_depreciation = self.post(self.sub("Book depreciation", "journal", line="depreciation"), 40, asset=asset)
        self.book_review(ordinary_depreciation, BookPostingReview.Treatment.DEPRECIATION)
        url = reverse("reports:section179_review", args=[asset.pk])
        response = self.client.get(url, {"from": "equipment", "year": YEAR})
        form = response.context["form"]
        self.assertEqual(set(form.fields["posting"].queryset.values_list("pk", flat=True)), {evidence.pk, journal.pk})
        self.assertContains(response, "Jun 1, 2025 · Supported Section 179 source · Depreciation category · $120.00")
        self.assertContains(response, "Supporting Ledger transaction (optional)")
        self.assertContains(response, "No supporting Ledger transaction")
        self.assertNotContains(response, "Transaction object")
        self.assertNotContains(response, "Equipment repair")
        self.assertContains(response, "Recorded acquisition cost")
        self.assertContains(response, "$900.00")
        self.assertContains(response, "Recorded placed-in-service date")
        self.assertContains(response, "Pending review")
        self.assertContains(response, 'href="/moneypro/equipment/{}/?tab=depreciation&amp;year=2025"'.format(asset.pk))
        self.assertContains(response, 'for="id_confirmed"')
        self.assertContains(response, 'type="checkbox" name="confirmed" class="form-check-input"')
        self.assertContains(response, '<textarea name="evidence"')
        data = {"version": form["version"].value(), "allowable_amount": "120",
                "evidence": "Verified worksheet", "confirmed": "on"}
        foreign_category = Category.objects.create(business=self.other, name="Foreign capital", category_type="expense")
        foreign_subcategory = SubCategory.objects.create(
            business=self.other, name="Foreign capital", category=foreign_category, schedule_c_line="depreciation",
        )
        foreign = Transaction.objects.create(
            business=self.other, subcategory=foreign_subcategory, description="Foreign evidence",
            amount=120, date=date(YEAR, 6, 1),
        )
        for posting in (repair, refunded, ordinary_depreciation, foreign):
            with self.subTest(posting=posting.pk):
                rejected = self.client.post(url, {**data, "posting": posting.pk})
                self.assertIn("posting", rejected.context["form"].errors)
        self.assertFalse(Section179Review.objects.exists())

    def test_section179_selected_source_is_counted_once_and_stale_after_edit(self):
        asset = self.asset()
        source = self.post(self.sub("Election", "expense", line="depreciation"), 120, asset=asset)
        url = reverse("reports:section179_review", args=[asset.pk])
        form = self.client.get(url, {"from": "tax-review", "year": YEAR}).context["form"]
        self.assertEqual(self.client.post(url, {
            "version": form["version"].value(), "allowable_amount": "120", "posting": source.pk,
            "evidence": "Verified worksheet", "confirmed": "on",
        }).status_code, 302)
        self.assertEqual(Transaction.objects.count(), 1)
        self.assertEqual(self.packet()["schedule_total"], 120)
        equipment_url = reverse("moneypro_equipment:asset_detail", args=[asset.pk])
        equipment = self.client.get(equipment_url, {"tab": "depreciation"})
        self.assertContains(equipment, "Recorded Section 179 claim")
        self.assertContains(equipment, "Verified allowable deduction")
        self.assertEqual(equipment.context["section179_claim"]["allowable_amount"], 120)
        Transaction.objects.filter(pk=source.pk).update(amount=115)
        self.assertEqual(self.packet()["schedule_total"], 0)
        equipment = self.client.get(equipment_url, {"tab": "depreciation"})
        self.assertContains(equipment, "Stale · Source details changed")
        self.assertIsNone(equipment.context["section179_claim"]["allowable_amount"])

    def test_section179_standalone_zero_is_disallowed_not_pending(self):
        asset = self.asset()
        url = reverse("reports:section179_review", args=[asset.pk])
        response = self.client.get(url, {"from": "tax-review", "year": YEAR, "next": "https://example.invalid"})
        self.assertContains(response, 'href="/reports/tax-review/?year=2025"')
        self.assertNotContains(response, "https://example.invalid")
        form = response.context["form"]
        response = self.client.post(url, {
            "version": form["version"].value(), "allowable_amount": "0",
            "evidence": "Documented disallowance", "confirmed": "on",
        })
        self.assertEqual(response.status_code, 302)
        review = Section179Review.objects.get()
        self.assertIsNone(review.posting_id)
        self.assertEqual(review.allowable_amount, 0)
        self.assertFalse(self.packet()["provisional"])
        page = self.client.get(reverse("moneypro_equipment:asset_detail", args=[asset.pk]), {"tab": "depreciation"})
        self.assertContains(page, "Disallowed")
        self.assertContains(page, "$0.00")

    def test_tax_packet_section_179_summary_separates_claimed_and_verified_totals(self):
        verified = self.asset(amount=120, name="Verified generator")
        self.asset(amount=80, name="Pending generator")
        self.capital_review(verified, amount=75)

        response = self.client.get(reverse("reports:tax_packet"), {"year": YEAR})

        self.assertEqual(response.context["section_179"]["total_section_179"], 200)
        self.assertEqual(response.context["section_179"]["total_allowable"], 75)
        self.assertContains(response, "Recorded Section 179 claims")
        self.assertContains(response, "Verified allowable deductions")
        self.assertContains(response, "$200.00")
        self.assertContains(response, "$75.00")


class ReportingReconciliationMigrationTests(TransactionTestCase):
    def test_additive_migration_preserves_legacy_postings(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        old_target = [("ledger", "0010_vehicle_tax_classification")]
        executor.migrate(old_target)
        old = executor.loader.project_state(old_target).apps
        business = old.get_model("core", "Business").objects.create(name="Legacy books")
        category = old.get_model("ledger", "Category").objects.create(business=business, name="Loan", category_type="expense")
        subcategory = old.get_model("ledger", "SubCategory").objects.create(
            business=business, category=category, name="Principal", account_type="liability",
        )
        posting = old.get_model("ledger", "Transaction").objects.create(
            business=business, category=category, subcategory=subcategory,
            trans_type="liability", description="Principal", date=date(YEAR, 1, 1), amount=90,
        )
        MigrationExecutor(connection).migrate(latest)
        restored = Transaction.objects.get(pk=posting.pk)
        self.assertEqual((restored.trans_type, restored.amount, restored.date), ("liability", 90, date(YEAR, 1, 1)))
        self.assertFalse(BookPostingReview.objects.exists())
        self.assertFalse(Section179Review.objects.exists())


@skipUnless(connection.vendor == "postgresql", "Requires PostgreSQL row locking")
class ReportingReviewConcurrencyTests(TransactionTestCase):
    def test_competing_journal_decisions_record_one_revision(self):
        business = Business.objects.create(name="Journal review concurrency")
        user = get_user_model().objects.create_user("journal-reviewer")
        BusinessMembership.objects.create(business=business, user=user, role=BusinessMembership.Role.OWNER)
        CompanyProfile.objects.create(business=business, company_name=business.name)
        category = Category.objects.create(business=business, category_type="expense", name="Adjustments")
        subcategory = SubCategory.objects.create(business=business, category=category, name="Journal", account_type="journal")
        posting = Transaction.objects.create(business=business, subcategory=subcategory, amount=90, description="Journal")
        url = reverse("reports:book_posting_review", args=[posting.pk])
        clients = [Client(), Client()]
        for client in clients:
            client.force_login(user)
        version = clients[0].get(url).context["form"]["version"].value()
        ready = Barrier(2)

        def submit(client, treatment):
            close_old_connections()
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET lock_timeout = '5s'")
                ready.wait(timeout=5)
                return client.post(url, {"version": version, "treatment": treatment, "reason": "Concurrent review"}).status_code
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(submit, clients[0], BookPostingReview.Treatment.EXPENSE)
            second = pool.submit(submit, clients[1], BookPostingReview.Treatment.BALANCE_SHEET)
            self.assertCountEqual([first.result(timeout=15), second.result(timeout=15)], [302, 200])
        self.assertEqual(BookPostingReview.objects.filter(posting=posting).count(), 1)
