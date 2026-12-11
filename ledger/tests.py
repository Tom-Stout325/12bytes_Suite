from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Barrier
from unittest import skipUnless
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import signing
from django.core.exceptions import ValidationError
from django.db import IntegrityError, close_old_connections, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse

from accounts.models import CompanyProfile
from assets.models import Asset, AssetType
from core.models import Business, BusinessMembership
from ledger.equipment import AssetTransactionPurpose as Purpose, lock_equipment_business
from ledger.services import save_transaction_with_optional_asset
from ledger.models import Category, EquipmentPurchaseSubmission, Job, RecurringExpense, SubCategory, Transaction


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
        data.setdefault("equipment_mode", "existing" if data.get("asset") else "none")
        return data

    def purchase_data(self, subcategory=None, **overrides):
        url = reverse("ledger:transaction_create")
        token = self.client.get(url).context["form"]["purchase_token"].value()
        data = self.transaction_data(
            subcategory, equipment_mode="new", purchase_token=token,
            **{"purchase-name": "Camera Drone", "purchase-asset_type": self.asset_type.pk},
        )
        data.update(overrides)
        return data

    def update_posting(self, posting, selected, **overrides):
        data = self.transaction_data(selected, revision=posting.updated_at.isoformat())
        data.update(overrides)
        return self.client.post(
            reverse("ledger:transaction_update", args=[posting.pk]), data,
        )

    def test_edit_subcategory_within_and_across_expense_categories(self):
        self.client.post(reverse("ledger:transaction_create"), self.transaction_data())
        posting = Transaction.objects.get()
        vehicle_category = Category.objects.create(
            business=self.business, name="Vehicle Expenses", category_type=Category.CategoryType.EXPENSE,
        )
        vehicle_expense = SubCategory.objects.create(
            business=self.business, category=vehicle_category, name="Vehicle: Gas", requires_transport=True,
        )
        for subcategory, fields in (
            (self.equipment, {}),
            (self.office, {}),
            (vehicle_expense, {"transport_type": "personal_vehicle", "is_refund": "on"}),
        ):
            with self.subTest(subcategory=subcategory):
                response = self.update_posting(posting, subcategory, **fields)
                self.assertRedirects(response, reverse("ledger:transaction_list"))
                posting.refresh_from_db()
                self.assertEqual(posting.subcategory, subcategory)
                self.assertEqual(posting.category, subcategory.category)
                self.assertEqual(posting.trans_type, Transaction.TransactionType.EXPENSE)
        self.assertTrue(posting.is_refund)
        self.assertEqual(posting.transport_type, "personal_vehicle")

    def test_subcategory_validation_leaves_existing_posting_unchanged(self):
        self.client.post(reverse("ledger:transaction_create"), self.transaction_data())
        posting = Transaction.objects.get()
        foreign_category = Category.objects.create(
            business=self.other_business, name="Private", category_type=Category.CategoryType.EXPENSE,
        )
        foreign = SubCategory.objects.create(business=self.other_business, category=foreign_category, name="Private")
        for value in ("invalid", foreign.pk):
            response = self.update_posting(posting, self.office, subcategory=value)
            self.assertEqual(response.status_code, 200)
            self.assertIn("subcategory", response.context["form"].errors)
        required = SubCategory.objects.create(
            business=self.business, category=self.category, name="Job expenses",
            requires_job=True, requires_invoice_number=True, requires_receipt=True,
        )
        for error_field in ("receipt", "job", "invoice_number"):
            response = self.update_posting(posting, required)
            self.assertEqual(response.status_code, 200)
            self.assertIn(error_field, response.context["form"].errors)
            setattr(required, f"requires_{error_field}", False)
            required.save()
        posting.refresh_from_db()
        self.assertEqual(posting.subcategory, self.equipment)

    def test_edit_rejects_changes_to_posting_type(self):
        self.client.post(reverse("ledger:transaction_create"), self.transaction_data())
        posting = Transaction.objects.get()
        # Transfers are represented by journal-only subcategories.
        for posting_type in (
            SubCategory.AccountType.INCOME, SubCategory.AccountType.JOURNAL,
            SubCategory.AccountType.ASSET, SubCategory.AccountType.LIABILITY,
        ):
            with self.subTest(posting_type=posting_type):
                subcategory = SubCategory.objects.create(
                    business=self.business, category=self.category, name=posting_type, account_type=posting_type,
                )
                response = self.update_posting(posting, subcategory)
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, "changes the posting type")
                posting.refresh_from_db()
                self.assertEqual(posting.trans_type, Transaction.TransactionType.EXPENSE)
                self.assertEqual(posting.subcategory, self.equipment)

    def test_excluded_model_validation_errors_are_displayed(self):
        self.client.post(reverse("ledger:transaction_create"), self.transaction_data())
        posting = Transaction.objects.get()
        for field, message in (
            ("category", "Category must match the selected subcategory."),
            ("trans_type", "Transaction type must match the selected subcategory."),
        ):
            with self.subTest(field=field), patch.object(Transaction, "clean", side_effect=ValidationError({field: message})):
                response = self.update_posting(posting, self.office)
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, message)
                self.assertIn(message, response.context["form"].non_field_errors())
        posting.refresh_from_db()
        self.assertEqual(posting.subcategory, self.equipment)

    def test_returns_and_allowances_uses_income_and_marks_refund(self):
        returns = SubCategory.objects.create(
            business=self.business, category=self.category, name="Returns",
            schedule_c_line=Category.ScheduleCLine.RETURNS_ALLOWANCES,
        )
        response = self.client.post(reverse("ledger:transaction_create"), self.transaction_data(returns))
        self.assertRedirects(response, reverse("ledger:transaction_list"))
        posting = Transaction.objects.get()
        self.assertEqual(posting.trans_type, Transaction.TransactionType.INCOME)
        self.assertTrue(posting.is_refund)

        response = self.client.post(reverse("ledger:recurring_expense_create"), {
            "name": "Recurring return", "subcategory": returns.pk, "description": "Return",
            "amount": "25.00", "frequency": "monthly", "day_of_month": 1,
            "next_run_date": "2026-01-01", "is_active": "on",
        })
        self.assertRedirects(response, reverse("ledger:recurring_expense_list"))
        recurring = RecurringExpense.objects.get()
        self.assertEqual(recurring.trans_type, Transaction.TransactionType.INCOME)
        self.assertTrue(recurring.is_refund)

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
            self.purchase_data(description="Camera drone", amount="1299.00", **{
                "purchase-manufacturer": "Example", "purchase-model": "Field camera", "purchase-serial_number": "EQ-001",
            }),
        )
        self.assertRedirects(response, reverse("ledger:transaction_list"))
        ledger_transaction = Transaction.objects.select_related("asset").get()
        asset = ledger_transaction.asset
        self.assertEqual(asset.business, self.business)
        self.assertEqual(asset.asset_type, self.asset_type)
        self.assertEqual((asset.manufacturer, asset.model, asset.serial_number), ("Example", "Field camera", "EQ-001"))
        self.assertFalse(asset.is_flightplan_equipment)
        self.assertEqual(ledger_transaction.asset_transaction_purpose, Purpose.ACQUISITION)
        self.assertEqual(asset.purchase_date, date(2026, 8, 27))
        self.assertIsNone(asset.placed_in_service_date)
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
            self.purchase_data(),
        )
        ledger_transaction = Transaction.objects.get()
        response = self.client.post(
            reverse("ledger:transaction_update", args=[ledger_transaction.pk]),
            self.transaction_data(description="Updated equipment", asset=ledger_transaction.asset_id,
                                  revision=ledger_transaction.updated_at.isoformat()),
        )
        self.assertRedirects(response, reverse("ledger:transaction_list"))
        self.assertEqual(Asset.objects.count(), 1)
        ledger_transaction.refresh_from_db()
        self.assertEqual(ledger_transaction.asset_id, Asset.objects.get().pk)

    def test_other_business_asset_type_is_rejected(self):
        response = self.client.post(
            reverse("ledger:transaction_create"),
            self.purchase_data(**{"purchase-asset_type": self.other_asset_type.pk}),
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Transaction.objects.exists())
        self.assertFalse(Asset.objects.exists())

    def test_asset_failure_rolls_back_transaction(self):
        data = self.purchase_data()
        with patch("ledger.services.Asset.save", side_effect=ValidationError("Unable to save equipment.")):
            response = self.client.post(reverse("ledger:transaction_create"), data)
        self.assertContains(response, "Unable to save equipment.")
        self.assertFalse(Transaction.objects.exists())
        self.assertFalse(Asset.objects.exists())

    def test_transaction_failure_rolls_back_new_equipment(self):
        data = self.purchase_data()
        with patch("ledger.models.Transaction.save", side_effect=ValidationError("Unable to save transaction.")):
            response = self.client.post(reverse("ledger:transaction_create"), data)
        self.assertContains(response, "Unable to save transaction.")
        self.assertFalse(Transaction.objects.exists())
        self.assertFalse(Asset.objects.exists())

    def test_asset_required_purchase_and_retry_with_serial(self):
        self.equipment.requires_asset = True
        self.equipment.save()
        data = self.purchase_data(**{"purchase-serial_number": "EQ-410"})
        url = reverse("ledger:transaction_create")
        self.assertRedirects(self.client.post(url, data), reverse("ledger:transaction_list"))
        entry = Transaction.objects.get()
        self.assertEqual(entry.asset_transaction_purpose, Purpose.ACQUISITION)
        self.assertRedirects(
            self.client.post(url, data), reverse("ledger:transaction_detail", args=[entry.pk]),
        )
        self.assertEqual(Transaction.objects.count(), 1)
        self.assertEqual(Asset.objects.count(), 1)

    def test_completed_purchase_survives_unlink_and_asset_and_transaction_deletion(self):
        create_url = reverse("ledger:transaction_create")
        data = self.purchase_data()
        self.assertRedirects(self.client.post(create_url, data), reverse("ledger:transaction_list"))
        entry = Transaction.objects.get()
        asset_id = entry.asset_id
        detail = reverse("ledger:transaction_detail", args=[entry.pk])
        self.assertEqual(EquipmentPurchaseSubmission.objects.get().transaction, entry)

        update = reverse("ledger:transaction_update", args=[entry.pk])
        self.assertRedirects(self.client.post(update, self.transaction_data(
            revision=entry.updated_at.isoformat(), equipment_mode="none",
        )), reverse("ledger:transaction_list"))
        self.assertRedirects(self.client.post(create_url, data), detail)
        self.assertEqual(Asset.objects.count(), 1)

        delete_asset = reverse("moneypro_equipment:asset_delete", args=[asset_id])
        self.assertRedirects(self.client.post(delete_asset), reverse("moneypro_equipment:asset_list"))
        replay = self.client.post(create_url, data, follow=True)
        self.assertRedirects(replay, detail)
        self.assertContains(replay, "It no longer has linked equipment.")
        self.assertFalse(Asset.objects.exists())
        self.assertEqual(Transaction.objects.count(), 1)

        delete_entry = reverse("ledger:transaction_delete", args=[entry.pk])
        self.assertRedirects(self.client.post(delete_entry), reverse("ledger:transaction_list"))
        replay = self.client.post(create_url, data, follow=True)
        self.assertRedirects(replay, reverse("ledger:transaction_list"))
        self.assertContains(replay, "Its original transaction is no longer available.")
        self.assertIsNone(EquipmentPurchaseSubmission.objects.get().transaction_id)
        self.assertFalse(Asset.objects.exists())
        self.assertFalse(Transaction.objects.exists())

    def test_legacy_purchase_token_cannot_be_replayed(self):
        data = self.purchase_data(purchase_token=signing.dumps(
            {"uid": "a75bc344-269e-4510-a463-09c54b204b38", "business": self.business.pk, "user": self.user.pk},
            salt="ledger.equipment-purchase",
        ))
        response = self.client.post(reverse("ledger:transaction_create"), data)
        self.assertContains(response, "This purchase form expired.")
        self.assertFalse(Transaction.objects.exists())
        self.assertFalse(Asset.objects.exists())

    def test_submission_marker_failure_rolls_back_purchase(self):
        data = self.purchase_data()
        with patch("ledger.services.EquipmentPurchaseSubmission.objects.create", side_effect=IntegrityError):
            response = self.client.post(reverse("ledger:transaction_create"), data)
        self.assertContains(response, "The purchase could not be saved.")
        self.assertFalse(Transaction.objects.exists())
        self.assertFalse(Asset.objects.exists())
        self.assertFalse(EquipmentPurchaseSubmission.objects.exists())

    def test_submission_uuid_remains_unique_after_transaction_deletion(self):
        self.client.post(reverse("ledger:transaction_create"), self.purchase_data())
        submission = EquipmentPurchaseSubmission.objects.get()
        submission.transaction.delete()
        with self.assertRaises(IntegrityError), transaction.atomic():
            EquipmentPurchaseSubmission.objects.create(id=submission.pk, business=self.business)

    def test_identical_separate_purchases_have_separate_tokens(self):
        url = reverse("ledger:transaction_create")
        for _ in range(2):
            self.assertRedirects(self.client.post(url, self.purchase_data()), reverse("ledger:transaction_list"))
        self.assertEqual(Transaction.objects.count(), 2)
        self.assertEqual(Asset.objects.count(), 2)

    def test_editing_acquisition_rejects_stale_post_and_preserves_recorded_price(self):
        self.client.post(reverse("ledger:transaction_create"), self.purchase_data())
        entry = Transaction.objects.get()
        url = reverse("ledger:transaction_update", args=[entry.pk])
        data = self.transaction_data(
            self.office, asset=entry.asset_id, revision=entry.updated_at.isoformat(),
            asset_transaction_purpose=Purpose.ACQUISITION, amount="30", is_refund="on", date="2026-08-28",
        )
        self.assertRedirects(self.client.post(url, data), reverse("ledger:transaction_list"))
        stale = self.client.post(url, {**data, "amount": "35"})
        self.assertContains(stale, "changed while you were editing")
        entry.refresh_from_db()
        self.assertEqual((entry.amount, entry.effective_amount), (Decimal("30"), Decimal("-30")))
        self.assertEqual(entry.date, date(2026, 8, 28))
        self.assertEqual(entry.asset.purchase_price, Decimal("49.95"))
        self.assertEqual(entry.asset.purchase_date, date(2026, 8, 27))
        self.assertEqual(Asset.objects.count(), 1)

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
            self.client.post(edit_url, self.transaction_data(self.office, asset=asset.pk, revision=transaction.updated_at.isoformat())),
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
        response = self.client.post(reverse("ledger:transaction_create"), self.purchase_data(self.office, asset=asset.pk))
        self.assertIn("equipment_mode", response.context["form"].errors)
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
        data = self.transaction_data(self.office, asset=asset.pk, asset_transaction_purpose=Purpose.REPAIR,
                                     revision=entry.updated_at.isoformat())
        self.assertRedirects(self.client.post(update, data), reverse("ledger:transaction_list"))
        entry.refresh_from_db()
        self.assertEqual(entry.asset_transaction_purpose, Purpose.REPAIR)
        self.assertContains(self.client.get(reverse("ledger:transaction_detail", args=[entry.pk])), "Repair")
        category = Category.objects.create(business=self.business, name="Maintenance costs", category_type="expense")
        changed = SubCategory.objects.create(business=self.business, category=category, name="Other costs")
        self.assertRedirects(self.client.post(update, {**data, "subcategory": changed.pk, "revision": entry.updated_at.isoformat()}), reverse("ledger:transaction_list"))
        entry.refresh_from_db()
        self.assertEqual(entry.category, category)
        self.assertEqual(entry.asset_transaction_purpose, Purpose.REPAIR)
        self.assertRedirects(self.client.post(update, {**data, "asset": "", "equipment_mode": "none", "revision": entry.updated_at.isoformat()}), reverse("ledger:transaction_list"))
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
        journal = SubCategory.objects.create(
            business=self.business, category=self.category, name="Transfer", account_type="journal",
        )
        for subcategory, refund, amount in (
            (self.office, "on", "50"), (deposit, "", "50"), (journal, "", "50"), (self.office, "", "0"),
        ):
            response = self.client.post(reverse("ledger:transaction_create"), self.purchase_data(
                subcategory, is_refund=refund, amount=amount,
            ))
            self.assertIn("equipment_mode", response.context["form"].errors)
        self.assertFalse(Asset.objects.exists())
        self.assertFalse(Transaction.objects.exists())


class EquipmentPurposeMigrationTests(TransactionTestCase):
    previous = ("ledger", "0006_alter_job_options")
    current = ("ledger", "0009_equipment_purchase_submission")

    def test_backfill_retains_associations_without_inferring_purpose(self):
        latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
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
        self.assertFalse(after.get_model("ledger", "EquipmentPurchaseSubmission").objects.exists())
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


@skipUnless(connection.vendor == "postgresql", "Requires PostgreSQL row locking")
class PurchaseConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.business = Business.objects.create(name="Concurrent Purchases")
        user = get_user_model().objects.create_user("purchase-test")
        BusinessMembership.objects.create(business=self.business, user=user, role=BusinessMembership.Role.OWNER)
        CompanyProfile.objects.create(business=self.business, created_by=user, company_name="Concurrent Purchases")
        category = Category.objects.create(business=self.business, name="Equipment", category_type="expense")
        self.subcategory = SubCategory.objects.create(
            business=self.business, category=category, name="Purchases", account_type="asset",
        )
        self.asset_type = AssetType.objects.create(business=self.business, name="Camera")
        self.clients = [Client(), Client()]
        for client in self.clients:
            client.force_login(user)

    def asset(self, name):
        return Asset.objects.create(
            business=self.business, asset_type=self.asset_type, name=name, purchase_date=date(2026, 8, 27),
        )

    def posting(self):
        return Transaction.objects.create(
            business=self.business, subcategory=self.subcategory, description="Purchase", amount=Decimal("49.95"),
        )

    def link_request(self, entry, asset):
        return reverse("moneypro_equipment:link_purchase", args=[asset.pk]), {
            "purchase": entry.pk, "revision": entry.updated_at.isoformat(),
        }

    def edit_request(self, entry, asset, amount):
        return reverse("ledger:transaction_update", args=[entry.pk]), {
            "equipment_mode": "existing", "asset": asset.pk,
            "asset_transaction_purpose": Purpose.ACQUISITION, "revision": entry.updated_at.isoformat(),
            "date": "2026-08-27", "amount": amount, "subcategory": self.subcategory.pk, "description": "Purchase",
        }

    @staticmethod
    def post(client, path, payload):
        close_old_connections()
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET lock_timeout = '5s'")
            return client.post(path, payload).status_code
        finally:
            connection.close()

    def parallel_posts(self, *requests):
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = [
                executor.submit(self.post, client, path, payload)
                for client, (path, payload) in zip(self.clients, requests, strict=True)
            ]
            return [result.result(timeout=15) for result in results]

    def competing_writes(self, first, second):
        ready = Barrier(2)

        def lock_at_same_time(business):
            ready.wait(timeout=10)
            return lock_equipment_business(business)

        with (
            patch("assets.views.lock_equipment_business", side_effect=lock_at_same_time),
            patch("ledger.views.lock_equipment_business", side_effect=lock_at_same_time),
        ):
            return self.parallel_posts(first, second)

    def test_concurrent_purchase_retry(self):
        self.subcategory.requires_asset = True
        self.subcategory.save()
        url = reverse("ledger:transaction_create")
        token = self.clients[0].get(url).context["form"]["purchase_token"].value()
        data = {
            "date": "2026-08-27", "amount": "49.95", "subcategory": self.subcategory.pk,
            "description": "Camera purchase", "equipment_mode": "new", "purchase_token": token,
            "purchase-name": "Camera", "purchase-asset_type": self.asset_type.pk,
            "purchase-serial_number": "SERIAL-5",
        }
        ready = Barrier(2)

        def save_at_same_time(**kwargs):
            ready.wait(timeout=10)
            return save_transaction_with_optional_asset(**kwargs)

        with patch("ledger.views.save_transaction_with_optional_asset", side_effect=save_at_same_time):
            self.assertEqual(self.parallel_posts((url, data), (url, data)), [302, 302])
        self.assertEqual(Asset.objects.count(), 1)
        self.assertEqual(Transaction.objects.count(), 1)
        purchase = Transaction.objects.get()
        self.assertEqual(purchase.asset_transaction_purpose, Purpose.ACQUISITION)
        self.assertEqual(EquipmentPurchaseSubmission.objects.get().transaction, purchase)

    def test_concurrent_acquisition_edits_reject_one_stale_revision(self):
        purchase = self.posting()
        asset = self.asset("Camera")
        asset.purchase_price = Decimal("49.95")
        asset.save()
        purchase.asset = asset
        purchase.asset_transaction_purpose = Purpose.ACQUISITION
        purchase.save()
        results = self.competing_writes(
            self.edit_request(purchase, asset, "40"), self.edit_request(purchase, asset, "60"),
        )
        self.assertCountEqual(results, [200, 302])
        purchase.refresh_from_db()
        asset.refresh_from_db()
        self.assertEqual(purchase.amount, Decimal("40" if results[0] == 302 else "60"))
        self.assertEqual(asset.purchase_price, Decimal("49.95"))
        self.assertEqual(purchase.asset_id, asset.pk)

    def test_historical_link_versus_transaction_edit(self):
        purchase = self.posting()
        link_asset = self.asset("Link candidate")
        edit_asset = self.asset("Edit candidate")
        results = self.competing_writes(
            self.link_request(purchase, link_asset), self.edit_request(purchase, edit_asset, "60"),
        )
        self.assertIn(results, ([302, 200], [404, 302]))
        purchase.refresh_from_db()
        self.assertEqual(Transaction.objects.count(), 1)
        self.assertEqual(purchase.asset_transaction_purpose, Purpose.ACQUISITION)
        if results[0] == 302:
            self.assertEqual((purchase.asset, purchase.amount), (link_asset, Decimal("49.95")))
        else:
            self.assertEqual((purchase.asset, purchase.amount), (edit_asset, Decimal("60")))

    def test_concurrent_historical_links_cannot_reassign_purchase(self):
        purchase = self.posting()
        candidates = (self.asset("Camera one"), self.asset("Camera two"))
        results = self.competing_writes(*(self.link_request(purchase, asset) for asset in candidates))
        self.assertCountEqual(results, [302, 404])
        purchase.refresh_from_db()
        self.assertEqual((purchase.asset, purchase.asset_transaction_purpose),
                         (candidates[results.index(302)], Purpose.ACQUISITION))
        self.assertEqual(Transaction.objects.count(), 1)

    def test_equipment_reassignment_versus_destination_deletion(self):
        purchase = self.posting()
        original = self.asset("Original camera")
        destination = self.asset("Replacement camera")
        purchase.asset = original
        purchase.asset_transaction_purpose = Purpose.ACQUISITION
        purchase.save()
        deletion = (reverse("moneypro_equipment:asset_delete", args=[destination.pk]), {})
        results = self.competing_writes(self.edit_request(purchase, destination, "49.95"), deletion)
        purchase.refresh_from_db()
        self.assertEqual(results[1], 302)
        if results[0] == 302:
            self.assertEqual(purchase.asset, destination)
            self.assertTrue(Asset.objects.filter(pk=destination.pk).exists())
        else:
            self.assertEqual(results[0], 200)
            self.assertEqual(purchase.asset, original)
            self.assertFalse(Asset.objects.filter(pk=destination.pk).exists())
        self.assertEqual(Transaction.objects.count(), 1)

    def test_transaction_unlink_versus_equipment_deletion(self):
        purchase = self.posting()
        asset = self.asset("Camera")
        purchase.asset = asset
        purchase.asset_transaction_purpose = Purpose.ACQUISITION
        purchase.save()
        edit_url, data = self.edit_request(purchase, asset, "49.95")
        del data["asset"], data["asset_transaction_purpose"]
        unlink = (edit_url, {**data, "equipment_mode": "none"})
        deletion = (reverse("moneypro_equipment:asset_delete", args=[asset.pk]), {})
        self.assertEqual(self.competing_writes(unlink, deletion), [302, 302])
        purchase.refresh_from_db()
        self.assertIsNone(purchase.asset_id)
        self.assertEqual(purchase.asset_transaction_purpose, "")
        self.assertEqual(Transaction.objects.count(), 1)
