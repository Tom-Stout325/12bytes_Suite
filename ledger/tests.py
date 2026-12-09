from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase
from django.urls import reverse

from accounts.models import CompanyProfile
from assets.models import Asset, AssetType
from core.models import Business, BusinessMembership
from ledger.equipment import AssetTransactionPurpose as Purpose
from ledger.models import Category, Job, RecurringExpense, SubCategory, Transaction


class JobOrderingTests(TestCase):
    def setUp(self):
        self.business = Business.objects.create(name="Jobs Business")
        self.user = get_user_model().objects.create_user("jobs-owner", password="test-password")
        BusinessMembership.objects.create(
            business=self.business,
            user=self.user,
            role=BusinessMembership.Role.OWNER,
        )
        CompanyProfile.objects.create(
            business=self.business,
            created_by=self.user,
            company_name="Jobs Business",
        )
        self.client.force_login(self.user)

    def create_job(self, *, seq, year=2026, active=True, label=None, prefix="CLIENT"):
        job = Job.objects.create(
            business=self.business,
            label=label or f"Job {seq}",
            job_year=year,
            is_active=active,
        )
        Job.objects.filter(pk=job.pk).update(
            job_seq=seq,
            job_number=f"{prefix}-{str(year)[-2:]}{seq:04d}" if seq else f"GENERAL-{year}",
        )
        job.refresh_from_db()
        return job

    def response_job_numbers(self, response):
        return [job.job_number for job in response.context["jobs"]]

    def test_list_orders_by_status_year_and_descending_sequence(self):
        seq_16 = self.create_job(seq=16, prefix="ZZZ")
        seq_18 = self.create_job(seq=18, prefix="AAA")
        seq_17 = self.create_job(seq=17, prefix="MMM")
        general = self.create_job(seq=0, label="General")
        older = self.create_job(seq=99, year=2025)
        inactive = self.create_job(seq=100, active=False)

        response = self.client.get(reverse("ledger:job_list"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            list(response.context["jobs"]),
            [seq_18, seq_17, seq_16, general, older, inactive],
        )

    def test_search_and_filters_preserve_newest_first_ordering(self):
        seq_16 = self.create_job(seq=16, label="Survey", prefix="ZZZ")
        seq_18 = self.create_job(seq=18, label="Survey", prefix="AAA")
        seq_17 = self.create_job(seq=17, label="Survey", prefix="MMM")
        Job.objects.filter(pk__in=[seq_16.pk, seq_17.pk, seq_18.pk]).update(
            job_type=Job.JobType.MAPPING
        )
        self.create_job(seq=19, label="Photography")

        response = self.client.get(
            reverse("ledger:job_list"),
            {"q": "Survey", "job_type": Job.JobType.MAPPING, "active": "1"},
        )

        self.assertEqual(
            self.response_job_numbers(response),
            [seq_18.job_number, seq_17.job_number, seq_16.job_number],
        )

    def test_pagination_preserves_newest_first_ordering(self):
        for seq in range(1, 28):
            self.create_job(seq=seq)

        first_page = self.client.get(reverse("ledger:job_list"))
        second_page = self.client.get(reverse("ledger:job_list"), {"page": 2})

        self.assertEqual(self.response_job_numbers(first_page)[0], "CLIENT-260027")
        self.assertEqual(self.response_job_numbers(first_page)[-1], "CLIENT-260003")
        self.assertEqual(
            self.response_job_numbers(second_page),
            ["CLIENT-260002", "CLIENT-260001"],
        )

    def test_csv_export_uses_newest_first_ordering(self):
        self.create_job(seq=16, prefix="ZZZ")
        self.create_job(seq=18, prefix="AAA")
        self.create_job(seq=17, prefix="MMM")

        response = self.client.get(reverse("exports:jobs_csv"))
        rows = response.content.decode("utf-8").splitlines()

        self.assertEqual(response.status_code, 200)
        self.assertIn("AAA-260018", rows[1])
        self.assertIn("MMM-260017", rows[2])
        self.assertIn("ZZZ-260016", rows[3])


class TransactionAssetCreationTests(TestCase):
    def setUp(self):
        self.business = Business.objects.create(name="Ledger Business")
        self.other_business = Business.objects.create(name="Other Ledger Business")
        self.user = get_user_model().objects.create_user("ledger-owner", password="test-password")
        BusinessMembership.objects.create(business=self.business, user=self.user, role=BusinessMembership.Role.OWNER)
        CompanyProfile.objects.create(business=self.business, created_by=self.user, company_name="Ledger Business")
        self.category = Category.objects.create(
            business=self.business, name="Equipment", category_type=Category.CategoryType.EXPENSE
        )
        self.equipment = SubCategory.objects.create(
            business=self.business, category=self.category, name="Equipment purchases",
            account_type=SubCategory.AccountType.EXPENSE, is_capitalizable=True,
        )
        self.office = SubCategory.objects.create(
            business=self.business, category=self.category, name="Office supplies",
            account_type=SubCategory.AccountType.EXPENSE,
        )
        self.asset_type = AssetType.objects.create(business=self.business, name="Equipment", slug="equipment")
        self.other_asset_type = AssetType.objects.create(
            business=self.other_business, name="Equipment", slug="equipment"
        )
        self.client.force_login(self.user)

    def transaction_data(self, subcategory=None, **overrides):
        data = {
            "date": "2026-08-27", "amount": "49.95",
            "subcategory": (subcategory or self.equipment).pk,
            "description": "Propeller adapters", "transport_type": "", "notes": "",
        }
        data.update(overrides)
        return data

    def test_equipment_expense_does_not_create_asset_without_opt_in(self):
        response = self.client.post(reverse("ledger:transaction_create"), self.transaction_data())
        self.assertRedirects(response, reverse("ledger:transaction_list"))
        ledger_transaction = Transaction.objects.get()
        self.assertEqual(ledger_transaction.trans_type, Transaction.TransactionType.EXPENSE)
        self.assertIsNone(ledger_transaction.asset_id)
        self.assertFalse(Asset.objects.exists())

    def test_explicit_fixed_asset_choice_creates_scoped_asset(self):
        response = self.client.post(
            reverse("ledger:transaction_create"),
            self.transaction_data(description="Camera drone", amount="1299.00",
                                  create_equipment_asset="on", equipment_asset_type=self.asset_type.pk),
        )
        self.assertRedirects(response, reverse("ledger:transaction_list"))
        ledger_transaction = Transaction.objects.select_related("asset").get()
        asset = ledger_transaction.asset
        self.assertEqual(asset.business, self.business)
        self.assertEqual(asset.asset_type, self.asset_type)
        self.assertFalse(asset.is_flightplan_equipment)
        self.assertEqual(ledger_transaction.asset_transaction_purpose, Purpose.ACQUISITION)
        self.assertEqual(asset.purchase_date, date(2026, 8, 27))
        self.assertEqual(asset.placed_in_service_date, date(2026, 8, 27))
        self.assertEqual(asset.purchase_price, Decimal("1299.00"))

    def test_normal_non_equipment_expense_does_not_create_asset(self):
        response = self.client.post(
            reverse("ledger:transaction_create"), self.transaction_data(self.office, description="Printer paper")
        )
        self.assertRedirects(response, reverse("ledger:transaction_list"))
        self.assertFalse(Asset.objects.exists())

    def test_editing_existing_transaction_does_not_duplicate_asset(self):
        self.client.post(
            reverse("ledger:transaction_create"),
            self.transaction_data(create_equipment_asset="on", equipment_asset_type=self.asset_type.pk),
        )
        ledger_transaction = Transaction.objects.get()
        response = self.client.post(
            reverse("ledger:transaction_update", args=[ledger_transaction.pk]),
            self.transaction_data(description="Updated equipment", asset=ledger_transaction.asset_id),
        )
        self.assertRedirects(response, reverse("ledger:transaction_list"))
        self.assertEqual(Asset.objects.count(), 1)
        ledger_transaction.refresh_from_db()
        self.assertEqual(ledger_transaction.asset_id, Asset.objects.get().pk)

    def test_other_business_asset_type_is_rejected(self):
        response = self.client.post(
            reverse("ledger:transaction_create"),
            self.transaction_data(create_equipment_asset="on", equipment_asset_type=self.other_asset_type.pk),
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Transaction.objects.exists())
        self.assertFalse(Asset.objects.exists())

    def test_asset_failure_rolls_back_transaction(self):
        with patch("ledger.services.Asset.full_clean", side_effect=ValidationError("bad asset")):
            with self.assertRaises(ValidationError):
                self.client.post(
                    reverse("ledger:transaction_create"),
                    self.transaction_data(create_equipment_asset="on", equipment_asset_type=self.asset_type.pk),
                )
        self.assertFalse(Transaction.objects.exists())
        self.assertFalse(Asset.objects.exists())

    def make_asset(self, *, active=True, foreign=False):
        return Asset.objects.create(
            business=self.other_business if foreign else self.business,
            asset_type=self.other_asset_type if foreign else self.asset_type,
            name="Existing equipment", purchase_date=date(2026, 1, 1), is_active=active,
        )

    def test_add_expense_preselects_active_equipment_and_links_original_transaction(self):
        asset = self.make_asset()
        url = reverse("ledger:transaction_create", query={"asset": asset.pk})
        detail = reverse("moneypro_equipment:asset_detail", args=[asset.pk])
        response = self.client.get(url)
        self.assertEqual(response.context["form"]["asset"].value(), asset.pk)
        self.assertContains(response, f'href="{detail}"')
        response = self.client.post(url, self.transaction_data(self.office, asset=asset.pk))
        self.assertRedirects(response, f"{detail}?year=2026")
        transaction = Transaction.objects.get(asset=asset)
        self.assertEqual(transaction.trans_type, Transaction.TransactionType.EXPENSE)
        self.assertEqual(Asset.objects.count(), 1)
        self.assertContains(self.client.get(reverse("ledger:transaction_detail", args=[transaction.pk])), f'href="{detail}"')

    def test_inactive_equipment_is_available_only_on_its_historical_transaction(self):
        asset = self.make_asset()
        self.client.post(reverse("ledger:transaction_create"), self.transaction_data(self.equipment, asset=asset.pk))
        transaction = Transaction.objects.get()
        asset.is_active = False
        asset.save()
        create_url = reverse("ledger:transaction_create")
        edit_url = reverse("ledger:transaction_update", args=[transaction.pk])
        self.assertNotIn(asset, self.client.get(create_url).context["form"].fields["asset"].queryset)
        self.assertEqual(self.client.get(f"{create_url}?asset={asset.pk}").status_code, 404)
        invalid = self.client.post(create_url, self.transaction_data(self.office, asset=asset.pk))
        self.assertIn("asset", invalid.context["form"].errors)
        existing = self.client.get(edit_url)
        self.assertEqual(existing.context["form"]["asset"].value(), asset.pk)
        self.assertContains(existing, "accordion-collapse collapse show")
        self.assertRedirects(
            self.client.post(edit_url, self.transaction_data(self.office, asset=asset.pk)),
            reverse("ledger:transaction_list"),
        )
        transaction.refresh_from_db()
        self.assertEqual(transaction.asset, asset)
        self.assertEqual(transaction.subcategory, self.office)

    def test_foreign_asset_is_rejected_by_preselection_form_and_model_saves(self):
        asset = self.make_asset(foreign=True)
        create_url = reverse("ledger:transaction_create")
        self.assertEqual(self.client.get(f"{create_url}?asset={asset.pk}").status_code, 404)
        response = self.client.post(create_url, self.transaction_data(self.office, asset=asset.pk))
        self.assertIn("asset", response.context["form"].errors)
        for model in (Transaction, RecurringExpense):
            with self.subTest(model=model):
                instance = model(business=self.business, asset=asset, subcategory=self.office, description="Example")
                if model is RecurringExpense:
                    instance.name = "Example"
                with self.assertRaises(ValidationError) as error:
                    instance.save()
                self.assertIn("asset", error.exception.message_dict)

    def test_existing_equipment_and_new_equipment_are_mutually_exclusive(self):
        asset = self.make_asset()
        response = self.client.post(reverse("ledger:transaction_create"), self.transaction_data(
            self.office, asset=asset.pk, create_equipment_asset="on", equipment_asset_type=self.asset_type.pk,
        ))
        self.assertIn("create_equipment_asset", response.context["form"].errors)
        self.assertFalse(Transaction.objects.exists())
        self.assertEqual(Asset.objects.count(), 1)

    def test_recurring_expense_links_equipment_and_posts_once(self):
        asset = self.make_asset()
        create_url = reverse("ledger:recurring_expense_create")
        data = {
            "name": "Storage", "asset": asset.pk, "subcategory": self.office.pk,
            "asset_transaction_purpose": Purpose.OPERATING_EXPENSE,
            "description": "Storage", "amount": "55.00", "frequency": "monthly",
            "day_of_month": 1, "next_run_date": "2026-01-01", "is_active": "on",
        }
        response = self.client.post(create_url, data)
        self.assertRedirects(response, reverse("ledger:recurring_expense_list"))
        expense = RecurringExpense.objects.get()
        self.assertEqual(expense.asset, asset)
        asset.is_active = False
        asset.save()
        edit_url = reverse("ledger:recurring_expense_update", args=[expense.pk])
        self.assertEqual(self.client.get(edit_url).context["form"]["asset"].value(), asset.pk)
        self.assertRedirects(self.client.post(edit_url, data), reverse("ledger:recurring_expense_list"))
        foreign = self.make_asset(foreign=True)
        invalid = self.client.post(edit_url, {**data, "asset": foreign.pk})
        self.assertIn("asset", invalid.context["form"].errors)
        process_url = reverse("ledger:process_recurring_expenses")
        for _ in range(2):
            self.client.post(process_url, {"process_year": 2026, "process_month": 1})
        posted = Transaction.objects.get()
        self.assertEqual(posted.asset, asset)
        self.assertEqual(posted.asset_transaction_purpose, Purpose.OPERATING_EXPENSE)
        self.client.post(edit_url, {**data, "asset_transaction_purpose": Purpose.MAINTENANCE})
        posted.refresh_from_db()
        self.assertEqual(posted.asset_transaction_purpose, Purpose.OPERATING_EXPENSE)

    def test_historical_purpose_classification_preservation_and_unlink(self):
        asset = self.make_asset()
        create = reverse("ledger:transaction_create")
        self.client.post(create, self.transaction_data(self.office, asset=asset.pk))
        entry = Transaction.objects.get()
        self.assertEqual(entry.asset_transaction_purpose, Purpose.UNCLASSIFIED)
        update = reverse("ledger:transaction_update", args=[entry.pk])
        self.assertContains(self.client.get(update), "Equipment transaction purpose")
        data = self.transaction_data(self.office, asset=asset.pk, asset_transaction_purpose=Purpose.REPAIR)
        self.assertRedirects(self.client.post(update, data), reverse("ledger:transaction_list"))
        entry.refresh_from_db()
        self.assertEqual(entry.asset_transaction_purpose, Purpose.REPAIR)
        self.assertContains(self.client.get(reverse("ledger:transaction_detail", args=[entry.pk])), "Repair")
        category = Category.objects.create(business=self.business, name="Maintenance costs", category_type="expense")
        changed = SubCategory.objects.create(business=self.business, category=category, name="Other costs")
        self.assertRedirects(self.client.post(update, {**data, "subcategory": changed.pk}), reverse("ledger:transaction_list"))
        entry.refresh_from_db()
        self.assertEqual(entry.category, category)
        self.assertEqual(entry.asset_transaction_purpose, Purpose.REPAIR)
        self.assertRedirects(self.client.post(update, {**data, "asset": ""}), reverse("ledger:transaction_list"))
        entry.refresh_from_db()
        self.assertIsNone(entry.asset_id)
        self.assertEqual(entry.asset_transaction_purpose, "")
        self.assertEqual(Transaction.objects.count(), 1)

    def test_incompatible_purpose_and_direction_combinations(self):
        asset = self.make_asset()
        income = Category.objects.create(business=self.business, name="Revenue", category_type="income")
        deposit = SubCategory.objects.create(business=self.business, category=income, name="Sale", account_type="income")
        transfer = SubCategory.objects.create(business=self.business, category=self.category, name="Transfer", account_type="journal")
        for association, purpose, posting in (
            (None, Purpose.REPAIR, self.office),
            (asset, "", self.office),
            (asset, "unknown", self.office),
            (asset, Purpose.REPAIR, deposit),
            (asset, Purpose.OPERATING_EXPENSE, transfer),
            (asset, Purpose.DISPOSAL, self.office),
        ):
            with self.subTest(purpose=purpose, posting=posting, asset=association):
                entry = Transaction(
                    business=self.business, asset=association, subcategory=posting,
                    description="Invalid", asset_transaction_purpose=purpose,
                )
                with self.assertRaises(ValidationError) as error:
                    entry.save()
                self.assertIn("asset_transaction_purpose", error.exception.message_dict)
        invalid_recurring = RecurringExpense(
            business=self.business, asset=asset, subcategory=self.office, name="Purchase",
            description="Purchase", asset_transaction_purpose=Purpose.ACQUISITION,
        )
        with self.assertRaises(ValidationError):
            invalid_recurring.save()

    def test_purpose_association_database_constraint(self):
        asset = self.make_asset()
        entry = Transaction.objects.create(
            business=self.business, asset=asset, subcategory=self.office,
            description="Repair", asset_transaction_purpose=Purpose.REPAIR,
        )
        with self.assertRaises(IntegrityError), transaction.atomic():
            Transaction.objects.filter(pk=entry.pk).update(asset=None)

    def test_purchase_creation_rejects_refund_and_income(self):
        income = Category.objects.create(business=self.business, name="Revenue", category_type="income")
        deposit = SubCategory.objects.create(business=self.business, category=income, name="Sale", account_type="income")
        for subcategory, refund in ((self.office, "on"), (deposit, "")):
            response = self.client.post(reverse("ledger:transaction_create"), self.transaction_data(
                subcategory, create_equipment_asset="on", equipment_asset_type=self.asset_type.pk, is_refund=refund,
            ))
            self.assertIn("create_equipment_asset", response.context["form"].errors)
        self.assertFalse(Asset.objects.exists())
        self.assertFalse(Transaction.objects.exists())


class EquipmentPurposeMigrationTests(TransactionTestCase):
    previous = ("ledger", "0006_alter_job_options")
    current = ("ledger", "0008_equipment_purpose_constraints")

    def test_backfill_retains_associations_without_inferring_purpose(self):
        self.addCleanup(lambda: MigrationExecutor(connection).migrate([self.current]))
        before = MigrationExecutor(connection).migrate([self.previous]).apps
        business = before.get_model("core", "Business").objects.create(name="Legacy Ledger", slug="legacy-ledger")
        asset_type = before.get_model("assets", "AssetType").objects.create(
            business=business, name="Equipment", slug="equipment",
        )
        asset = before.get_model("assets", "Asset").objects.create(
            business=business, asset_type=asset_type, name="Device", purchase_date=date(2026, 1, 1),
            purchase_price=Decimal("749"),
        )
        category = before.get_model("ledger", "Category").objects.create(
            business=business, name="Equipment", slug="equipment", category_type="expense",
        )
        subcategory = before.get_model("ledger", "SubCategory").objects.create(
            business=business, category=category, name="Repairs", slug="repairs",
        )
        record_data = {
            "business": business, "category": category, "subcategory": subcategory,
            "description": "Repair", "amount": Decimal("749"), "trans_type": "expense", "is_refund": True,
        }
        ids = {}
        for name in ("Transaction", "RecurringExpense"):
            model = before.get_model("ledger", name)
            extra = {"name": "Repair plan"} if name == "RecurringExpense" else {}
            linked = model.objects.create(asset=asset, **record_data, **extra)
            unlinked = model.objects.create(**record_data, **extra)
            ids[name] = linked.pk, unlinked.pk

        after = MigrationExecutor(connection).migrate([self.current]).apps
        for name, (linked_pk, unlinked_pk) in ids.items():
            model = after.get_model("ledger", name)
            linked = model.objects.get(pk=linked_pk)
            unlinked = model.objects.get(pk=unlinked_pk)
            self.assertEqual(linked.asset_id, asset.pk)
            self.assertEqual(linked.asset_transaction_purpose, "unclassified")
            self.assertEqual(linked.amount, Decimal("749"))
            self.assertEqual(linked.trans_type, "expense")
            self.assertTrue(linked.is_refund)
            self.assertIsNone(unlinked.asset_id)
            self.assertEqual(unlinked.asset_transaction_purpose, "")
