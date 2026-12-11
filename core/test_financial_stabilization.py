"""Disposable migration, backup reconstruction, and phase 6.1 audit regressions."""
import json
from datetime import date, datetime
from decimal import Decimal
from io import BytesIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.db.models.deletion import ProtectedError
from django.test import TestCase, TransactionTestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from accounts.models import CompanyProfile
from assets.models import Asset, AssetRoadDetails, AssetType
from core.models import Business, BusinessMembership
from ledger.models import BookPostingReview, Category, Section179Review, SubCategory, Transaction, VehicleTaxClassification
from reports import vehicle_tax_review
from vehicles.models import Vehicle, VehicleYear
from vehicles.queries import get_yearly_mileage_summaries
from vehicles.tax_calculation import calculate_vehicle_tax

DAY = date(2025, 6, 1)


class PrePhase61UpgradeTests(TransactionTestCase):
    def test_entire_chain_preserves_financial_and_flight_history(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        baseline = [(app, revision) for app, revision in latest if app not in {"assets", "vehicles", "ledger"}]
        baseline += [
            ("assets", "0008_asset_flightplan_visibility"), ("ledger", "0009_equipment_purchase_submission"),
            ("vehicles", "0005_rename_vehicles_ve_busines_loanpd_idx_vehicles_ve_busines_ad11d0_idx"),
        ]
        executor.migrate(baseline)
        old = executor.loader.project_state(baseline).apps
        business = old.get_model("core", "Business").objects.create(name="Legacy audit fixture")
        user = old.get_model("auth", "User").objects.create(username="legacy-audit-owner")
        member = old.get_model("core", "BusinessMembership").objects.create(business=business, user=user, role="owner")
        kind = old.get_model("assets", "AssetType").objects.create(business=business, name="Drone")
        asset = old.get_model("assets", "Asset").objects.create(
            business=business, asset_type=kind, name="Legacy aircraft", purchase_date=DAY,
            purchase_price=Decimal("8000.00"), serial_number="LEGACY-61F", is_flightplan_equipment=True,
        )
        vehicle = old.get_model("vehicles", "Vehicle").objects.create(business=business, label="Legacy truck")
        annual = old.get_model("vehicles", "VehicleYear").objects.create(
            business=business, vehicle=vehicle, year=2025, odometer_start=100, odometer_end=300,
            deduction_method="actual_expenses", standard_mileage_rate=Decimal("0.725"),
        )
        flight = old.get_model("flightlogs", "FlightLog").objects.create(
            business=business, equipment=asset, flight_date=DAY, drone_serial="LEGACY-61F",
        )
        category = old.get_model("ledger", "Category").objects.create(business=business, name="Repairs", category_type="expense")
        subcategory = old.get_model("ledger", "SubCategory").objects.create(
            business=business, category=category, name="Repairs", account_type="expense",
        )
        values = {
            "business": business, "asset": asset, "vehicle": vehicle, "category": category,
            "subcategory": subcategory, "trans_type": "expense", "asset_transaction_purpose": "repair",
            "amount": Decimal("2099.00"), "description": "Historical repair",
        }
        entry = old.get_model("ledger", "Transaction").objects.create(date=DAY, **values)
        recurring = old.get_model("ledger", "RecurringExpense").objects.create(name="Service", next_run_date=DAY, **values)
        MigrationExecutor(connection).migrate(latest)
        from flightlogs.models import FlightLog
        from ledger.models import RecurringExpense

        self.assertEqual(BusinessMembership.objects.values_list("business_id", "user_id", "role").get(pk=member.pk),
                         (business.pk, user.pk, "owner"))
        self.assertEqual(Asset.objects.values_list("uid", "purchase_price", "is_flightplan_equipment").get(pk=asset.pk),
                         (asset.uid, Decimal("8000.00"), True))
        self.assertIsNone(Vehicle.objects.get(pk=vehicle.pk).asset_id)
        self.assertEqual(FlightLog.objects.values_list("equipment_id", "flight_date").get(pk=flight.pk), (asset.pk, DAY))
        self.assertEqual(VehicleYear.objects.values_list(
            "deduction_method", "deduction_method_confirmed", "standard_mileage_rate",
        ).get(pk=annual.pk), ("actual_expenses", False, Decimal("0.725")))
        self.assertEqual(Transaction.objects.values_list("asset_id", "vehicle_id", "amount", "date").get(pk=entry.pk),
                         (asset.pk, vehicle.pk, Decimal("2099.00"), DAY))
        self.assertEqual(RecurringExpense.objects.values_list(
            "asset_id", "vehicle_id", "amount", "next_run_date",
        ).get(pk=recurring.pk), (asset.pk, vehicle.pk, Decimal("2099.00"), DAY))
        self.assertFalse(VehicleTaxClassification.objects.exists())
        self.assertFalse(BookPostingReview.objects.exists())
        self.assertFalse(Section179Review.objects.exists())


class StabilizationTests(TestCase):
    def setUp(self):
        self.business = Business.objects.create(name="Audit")
        self.foreign = Business.objects.create(name="Foreign audit")
        self.user = get_user_model().objects.create_user("audit-owner")
        self.membership = BusinessMembership.objects.create(business=self.business, user=self.user, role="owner")
        CompanyProfile.objects.create(business=self.business, company_name="Audit")
        self.client.force_login(self.user)
        self.kind = AssetType.objects.create(business=self.business, name="Vehicle")
        self.asset = Asset.objects.create(
            business=self.business, asset_type=self.kind, name="Truck equipment", purchase_date=DAY, purchase_price=1000,
        )
        self.vehicle = Vehicle.objects.create(business=self.business, asset=self.asset, label="Truck")
        self.category = Category.objects.create(business=self.business, name="Expenses", category_type="expense")
        self.subcategory = SubCategory.objects.create(
            business=self.business, category=self.category, name="Expenses", account_type="expense", requires_vehicle=True,
        )

    def annual(self, vehicle):
        return VehicleYear.objects.create(
            business=self.business, vehicle=vehicle, year=2025, deduction_method_confirmed=True,
            standard_mileage_rate=Decimal("0.725"), odometer_start=0, odometer_end=100,
        )

    def posting(self, *, vehicle=None, asset=None, subcategory=None):
        return Transaction.objects.create(
            business=self.business, subcategory=subcategory or self.subcategory, amount=10, description="Audit expense",
            date=DAY, vehicle=vehicle, asset=asset, asset_transaction_purpose="unclassified" if asset else "",
        )

    def test_reviews_use_one_calculation_and_preserve_conflicting_vehicle_filter(self):
        other = Vehicle.objects.create(business=self.business, label="Other truck")
        posting = self.posting(vehicle=other, asset=self.asset)
        with patch.object(vehicle_tax_review, "build_schedule_c_report", wraps=vehicle_tax_review.build_schedule_c_report) as report:
            response = self.client.get(reverse("reports:tax_review"), {"year": 2025, "vehicle": self.vehicle.pk})
        self.assertEqual(report.call_count, 1)
        self.assertContains(response, "Vehicle and Asset associations conflict")
        self.assertContains(response, reverse("ledger:transaction_detail", args=[posting.pk]))

    def test_fleet_queries_stay_bounded_and_recorded_negative_is_not_dropped(self):
        self.annual(self.vehicle)
        for number in range(7):
            vehicle = Vehicle.objects.create(business=self.business, label=f"Truck {number}")
            self.annual(vehicle)
        posting = self.posting(vehicle=self.vehicle)
        Transaction.objects.filter(pk=posting.pk).update(is_refund=True)
        with CaptureQueriesContext(connection) as queries:
            summaries = get_yearly_mileage_summaries(business=self.business, year=2025)
        self.assertLessEqual(len(queries), 10)
        self.assertEqual(len(summaries), 8)
        self.assertEqual(summaries[self.vehicle.pk].actual_expenses_total, Decimal("-10.00"))
        self.assertTrue(summaries[self.vehicle.pk].tax_provisional)

    def test_viewers_cannot_change_mileage_or_financial_category_through_direct_post(self):
        self.membership.role = "viewer"
        self.membership.save()
        for name, args in (
            ("vehicles:vehicle_add", []),
            ("vehicles:vehicle_archive", [self.vehicle.pk]),
            ("vehicles:vehicle_miles_add", []),
            ("vehicles:vehicle_miles_quick_add", []),
            ("ledger:subcategory_update", [self.subcategory.pk]),
        ):
            self.assertEqual(self.client.post(reverse(name, args=args)).status_code, 403, name)
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
        self.user.user_permissions.add(Permission.objects.get(codename="change_vehicle"))
        self.assertEqual(self.client.post(reverse("admin:vehicles_vehicle_change", args=[self.vehicle.pk])).status_code, 403)

    def test_routine_posting_inherits_prospective_default_and_confirmed_election(self):
        today = timezone.localdate()
        VehicleYear.objects.create(
            business=self.business, vehicle=self.vehicle, year=today.year, odometer_start=0, odometer_end=100,
            deduction_method="actual_expenses", deduction_method_confirmed=True,
        )
        VehicleTaxClassification.objects.create(
            business=self.business, subcategory=self.subcategory, actor=self.user, classification="operating",
            allocation="allocated", reason="Prospective routine expenses",
        )
        url = reverse("ledger:transaction_create")
        self.assertNotIn("deduction_method", self.client.get(url).context["form"].fields)
        response = self.client.post(url, {
            "equipment_mode": "none", "date": today.isoformat(), "amount": "11.00",
            "subcategory": self.subcategory.pk, "vehicle": self.vehicle.pk, "description": "Routine configured posting",
        })
        self.assertEqual(response.status_code, 302)
        report, = calculate_vehicle_tax(business=self.business, year=today.year)
        self.assertEqual(report.method, "actual_expenses")
        self.assertEqual(report.allowable_expenses, 11)
        self.assertEqual(report.postings[0].source, "subcategory")
        self.assertFalse(report.review)

    def test_workbook_reconstruction_preserves_review_precision_and_links(self):
        self.annual(self.vehicle)
        road = AssetRoadDetails.objects.create(business=self.business, asset=self.asset, vin="AUDIT-61F-VIN")
        posting = self.posting(vehicle=self.vehicle, asset=self.asset)
        decision = VehicleTaxClassification.objects.create(
            business=self.business, posting=posting, actor=self.user, classification="operating",
            allocation="allocated", reason="Reviewed receipt",
        )
        VehicleTaxClassification.objects.create(
            business=self.business, subcategory=self.subcategory, actor=self.user, classification="operating",
            allocation="annual", reason="Future default",
        )
        journal_sub = SubCategory.objects.create(
            business=self.business, category=self.category, name="Journal", account_type="journal",
        )
        journal = self.posting(asset=self.asset, subcategory=journal_sub)
        BookPostingReview.objects.create(
            business=self.business, posting=journal, actor=self.user, treatment="expense", reason="Verified journal",
        )
        independent = Asset.objects.create(
            business=self.business, asset_type=self.kind, name="Independent", purchase_date=DAY,
            placed_in_service_date=DAY, purchase_price=1000, section_179_amount=100,
        )
        capital = self.posting(asset=independent, subcategory=journal_sub)
        Section179Review.objects.create(
            business=self.business, asset=independent, actor=self.user, posting=capital,
            allowable_amount=10, evidence="Eligibility worksheet",
        )
        VehicleYear.objects.create(
            business=self.foreign, vehicle=Vehicle.objects.create(business=self.foreign, label="Private truck"),
            year=2025, odometer_start=0,
        )
        response = self.client.get(reverse("dashboard:business_backup_all_xlsx"))
        self.assertEqual(response.status_code, 200)
        workbook = load_workbook(BytesIO(response.content), read_only=True)

        def rows(sheet_name):
            values = iter(workbook[sheet_name].values)
            headers = next(values)
            return [dict(zip(headers, row, strict=True)) for row in values]

        self.assertEqual(rows("VehicleYear")[0]["standard_mileage_rate"], "0.725")
        self.assertEqual(len(rows("VehicleYear")), 1)
        self.assertEqual(rows("Vehicle")[0]["asset_id"], str(self.asset.pk))
        self.assertEqual(rows("AssetRoadDetails")[0]["vin"], road.vin)
        for route in ("exports:assets_csv", "exports:vehicles_csv"):
            self.assertNotContains(self.client.get(reverse(route)), road.vin)
        self.assertNotContains(self.client.get(reverse("exports:transactions_csv")), "deductible_amount")

        # Reconstruct the relevant records under a new disposable business using
        # explicit source ID mappings. The workbook does not include auth users.
        clone = Business.objects.create(name="Reconstruction")
        actor = get_user_model().objects.create_user("reconstructed-reviewer")
        BusinessMembership.objects.create(business=clone, user=actor, role="owner")
        actors = {str(self.user.pk): actor}
        asset_map = {
            row["id"]: Asset.objects.create(
                business=clone, asset_type=AssetType.objects.get_or_create(business=clone, name=self.kind.name)[0],
                name=row["name"], purchase_date=date.fromisoformat(row["purchase_date"]),
                purchase_price=Decimal(row["purchase_price"]),
                placed_in_service_date=date.fromisoformat(row["placed_in_service_date"]) if row["placed_in_service_date"] else None,
                section_179_amount=Decimal(row["section_179_amount"]) if row["section_179_amount"] else None,
            ) for row in rows("Asset")
        }
        for row in rows("AssetRoadDetails"):
            restored_road = AssetRoadDetails.objects.create(
                business=clone, asset=asset_map[row["asset_id"]], vin=row["vin"],
            )
            self.assertEqual(restored_road.vin, road.vin)
        vehicle_map = {
            row["id"]: Vehicle.objects.create(business=clone, asset=asset_map[row["asset_id"]], label=row["label"])
            for row in rows("Vehicle")
        }
        year = rows("VehicleYear")[0]
        VehicleYear.objects.create(
            business=clone, vehicle=vehicle_map[year["vehicle_id"]], year=int(year["year"]),
            odometer_start=Decimal(year["odometer_start"]), odometer_end=Decimal(year["odometer_end"]),
            standard_mileage_rate=Decimal(year["standard_mileage_rate"]), deduction_method=year["deduction_method"],
            deduction_method_confirmed=year["deduction_method_confirmed"] == "Yes",
        )
        cloned_category = Category.objects.create(business=clone, name="Expenses", category_type="expense")
        subs = {
            row["id"]: SubCategory.objects.create(
                business=clone, category=cloned_category, name=row["name"], account_type=row["account_type"],
                requires_vehicle=row["requires_vehicle"] == "Yes",
            ) for row in rows("SubCategory")
        }
        postings = {
            row["id"]: Transaction.objects.create(
                business=clone, subcategory=subs[row["subcategory_id"]], description=row["description"],
                date=date.fromisoformat(row["date"]), amount=Decimal(row["amount"]),
                vehicle=vehicle_map.get(row["vehicle_id"]), asset=asset_map.get(row["asset_id"]),
                asset_transaction_purpose=row["asset_transaction_purpose"],
            ) for row in rows("Transaction")
        }
        for row in rows("Transaction"):
            Transaction.objects.filter(pk=postings[row["id"]].pk).update(
                created_at=datetime.fromisoformat(row["created_at"]), updated_at=datetime.fromisoformat(row["updated_at"]),
            )
        for row in rows("VehicleTaxClassification"):
            restored = VehicleTaxClassification.objects.create(
                business=clone, actor=actors[row["actor_id"]], posting=postings.get(row["posting_id"]),
                subcategory=subs.get(row["subcategory_id"]), classification=row["classification"],
                allocation=row["allocation"], reason=row["reason"], effective_from=date.fromisoformat(row["effective_from"]),
            )
            if restored.posting_id:
                self.assertEqual(json.loads(row["posting_context"])["amount"], restored.posting_context["amount"])
                self.assertEqual(datetime.fromisoformat(row["created_at"]), decision.created_at)
            VehicleTaxClassification.objects.filter(pk=restored.pk).update(created_at=datetime.fromisoformat(row["created_at"]))
            self.assertEqual(restored.actor, actor)
        book_row = rows("BookPostingReview")[0]
        book = BookPostingReview.objects.create(
            business=clone, actor=actors[book_row["actor_id"]], posting=postings[book_row["posting_id"]],
            treatment=book_row["treatment"], reason=book_row["reason"],
        )
        claim_row = rows("Section179Review")[0]
        claim = Section179Review.objects.create(
            business=clone, actor=actors[claim_row["actor_id"]], posting=postings[claim_row["posting_id"]],
            asset=asset_map[claim_row["asset_id"]], allowable_amount=Decimal(claim_row["allowable_amount"]),
            evidence=claim_row["evidence"],
        )
        self.assertEqual(claim.actor_id, book.actor_id)
        self.assertEqual(claim.posting.asset_id, claim.asset_id)
        self.assertEqual(claim.service_date, DAY)
        with self.assertRaises(ProtectedError):
            claim.posting.delete()
        with self.assertRaises(ValidationError):
            BookPostingReview.objects.create(
                business=self.foreign, actor=actor, posting=book.posting, treatment="expense", reason="Cross tenant",
            )
        self.assertEqual(Transaction.objects.get(pk=posting.pk).amount, 10)
