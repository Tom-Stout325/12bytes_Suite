from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from accounts.models import CompanyProfile
from core.models import Business, BusinessMembership
from invoices.models import Invoice
from ledger.models import Category, Contact, SubCategory, Transaction


class TransactionListFilterTests(TestCase):
    def setUp(self):
        self.business = Business.objects.create(name="Transaction Filters Business")
        self.other_business = Business.objects.create(name="Other Transaction Business")
        self.user = get_user_model().objects.create_user(
            "transaction-filters-owner",
            password="test-password",
        )
        BusinessMembership.objects.create(
            business=self.business,
            user=self.user,
            role=BusinessMembership.Role.OWNER,
        )
        CompanyProfile.objects.create(
            business=self.business,
            created_by=self.user,
            company_name="Transaction Filters Business",
        )
        self.contact = Contact.objects.create(
            business=self.business,
            display_name="Transaction Filters Customer",
            is_customer=True,
        )
        self.other_contact = Contact.objects.create(
            business=self.other_business,
            display_name="Other Customer",
            is_customer=True,
        )
        self.income_category = Category.objects.create(
            business=self.business,
            name="Income",
            category_type=Category.CategoryType.INCOME,
        )
        self.expense_category = Category.objects.create(
            business=self.business,
            name="Expenses",
            category_type=Category.CategoryType.EXPENSE,
        )
        self.income = SubCategory.objects.create(
            business=self.business,
            category=self.income_category,
            name="Services",
            account_type=SubCategory.AccountType.INCOME,
        )
        self.expense = SubCategory.objects.create(
            business=self.business,
            category=self.expense_category,
            name="Supplies",
            account_type=SubCategory.AccountType.EXPENSE,
        )
        self.other_category = Category.objects.create(
            business=self.other_business,
            name="Other Expenses",
            category_type=Category.CategoryType.EXPENSE,
        )
        self.other_expense = SubCategory.objects.create(
            business=self.other_business,
            category=self.other_category,
            name="Other Supplies",
            account_type=SubCategory.AccountType.EXPENSE,
        )
        self.url = reverse("ledger:transaction_list")
        self.client.force_login(self.user)

    def transaction(
        self,
        *,
        transaction_date,
        subcategory=None,
        invoice_number="",
        description="Transaction",
        business=None,
    ):
        business = business or self.business
        subcategory = subcategory or self.expense
        return Transaction.objects.create(
            business=business,
            date=transaction_date,
            amount=Decimal("10.00"),
            description=description,
            subcategory=subcategory,
            invoice_number=invoice_number,
        )

    def listed_transactions(self, response):
        return list(response.context["transactions"])

    def test_year_defaults_to_all_and_available_years_are_business_scoped_descending(self):
        current = self.transaction(transaction_date=date(2026, 8, 12))
        older = self.transaction(transaction_date=date(2024, 8, 12))
        self.transaction(
            transaction_date=date(2030, 8, 12),
            business=self.other_business,
            subcategory=self.other_expense,
        )

        response = self.client.get(self.url)

        self.assertEqual(response.context["year"], "")
        self.assertEqual(response.context["years"], [2026, 2024])
        self.assertEqual(self.listed_transactions(response), [current, older])
        self.assertContains(response, "All years")

    def test_year_filter_uses_transaction_date_and_invalid_year_is_ignored(self):
        current = self.transaction(transaction_date=date(2026, 8, 12))
        older = self.transaction(transaction_date=date(2025, 8, 12))

        response = self.client.get(self.url, {"year": "2025"})
        self.assertEqual(response.context["year"], "2025")
        self.assertEqual(self.listed_transactions(response), [older])

        invalid = self.client.get(self.url, {"year": "not-a-year"})
        self.assertEqual(invalid.context["year"], "")
        self.assertEqual(self.listed_transactions(invalid), [current, older])

    def test_invoice_filter_supports_exact_partial_case_insensitive_and_leading_zero_values(self):
        leading_zero = self.transaction(
            transaction_date=date(2026, 8, 12),
            invoice_number="260007",
            description="Leading zero invoice",
        )
        second = self.transaction(
            transaction_date=date(2026, 8, 11),
            invoice_number="260008",
            description="Second invoice",
        )
        case_variant = self.transaction(
            transaction_date=date(2026, 8, 10),
            invoice_number="INV-A007",
            description="Case invoice",
        )
        self.transaction(
            transaction_date=date(2026, 8, 9),
            description="260007 appears only in notes-like text",
        )

        exact = self.client.get(self.url, {"invoice_number": "260007"})
        self.assertEqual(self.listed_transactions(exact), [leading_zero])
        self.assertEqual(exact.context["invoice_number"], "260007")

        partial = self.client.get(self.url, {"invoice_number": "26000"})
        self.assertEqual(self.listed_transactions(partial), [leading_zero, second])

        case_insensitive = self.client.get(self.url, {"invoice_number": "  inv-a007  "})
        self.assertEqual(self.listed_transactions(case_insensitive), [case_variant])
        self.assertEqual(case_insensitive.context["invoice_number"], "inv-a007")

    def test_invoice_filter_is_tenant_scoped_and_does_not_duplicate_transactions(self):
        linked = self.transaction(
            transaction_date=date(2026, 8, 12),
            subcategory=self.income,
            invoice_number="INV-A007",
            description="Linked income",
        )
        duplicate_number = self.transaction(
            transaction_date=date(2026, 8, 11),
            invoice_number="INV-A007",
            description="Linked expense",
        )
        self.transaction(
            transaction_date=date(2026, 8, 10),
            invoice_number="INV-A007",
            description="Other business transaction",
            business=self.other_business,
            subcategory=self.other_expense,
        )
        self.transaction(
            transaction_date=date(2026, 8, 9),
            description="No invoice transaction",
        )
        Invoice.objects.create(
            business=self.business,
            contact=self.contact,
            invoice_number="INV-A007",
            issue_date=date(2026, 8, 12),
            income_transaction=linked,
        )

        response = self.client.get(self.url, {"invoice_number": "inv-a007"})

        self.assertEqual(self.listed_transactions(response), [linked, duplicate_number])
        self.assertEqual(len(self.listed_transactions(response)), 2)

    def test_year_invoice_and_existing_filters_are_combined_with_and_logic(self):
        match = self.transaction(
            transaction_date=date(2026, 8, 12),
            invoice_number="INV-0007",
            description="Target payment",
        )
        self.transaction(
            transaction_date=date(2025, 8, 12),
            invoice_number="INV-0007",
            description="Target payment",
        )
        self.transaction(
            transaction_date=date(2026, 8, 11),
            invoice_number="INV-0007",
            description="Different description",
        )
        self.transaction(
            transaction_date=date(2026, 8, 10),
            invoice_number="OTHER-0007",
            description="Target payment",
            subcategory=self.income,
        )

        response = self.client.get(
            self.url,
            {
                "q": "Target",
                "type": "expense",
                "category": self.expense_category.pk,
                "subcategory": self.expense.pk,
                "year": "2026",
                "invoice_number": "0007",
            },
        )

        self.assertEqual(self.listed_transactions(response), [match])
        self.assertEqual(response.context["year"], "2026")
        self.assertEqual(response.context["invoice_number"], "0007")

    def test_type_pills_preserve_year_and_invoice_filters(self):
        response = self.client.get(
            self.url,
            {"year": "2026", "invoice_number": "INV-0007", "category": self.expense_category.pk},
        )

        content = response.content.decode()
        self.assertIn("year=2026", content)
        self.assertIn("invoice_number=INV-0007", content)
        self.assertIn("?type=income", content)
        self.assertIn("?type=expense", content)

    def test_pagination_preserves_year_and_invoice_filters(self):
        for index in range(26):
            self.transaction(
                transaction_date=date(2026, 8, 12),
                invoice_number="PAGE-0001",
                description=f"Page transaction {index}",
            )

        response = self.client.get(
            self.url,
            {"page": 2, "year": "2026", "invoice_number": "PAGE-0001"},
        )

        self.assertEqual(response.context["page_obj"].number, 2)
        self.assertContains(response, "?page=1&year=2026&amp;invoice_number=PAGE-0001")

    def test_empty_results_use_existing_empty_state(self):
        response = self.client.get(self.url, {"invoice_number": "missing-invoice"})

        self.assertEqual(self.listed_transactions(response), [])
        self.assertContains(response, "No transactions yet. Add your first one.")

    def test_transaction_csv_export_retains_existing_all_business_transactions_behavior(self):
        older = self.transaction(
            transaction_date=date(2025, 8, 12),
            invoice_number="OLD-0001",
            description="Older export transaction",
        )
        current = self.transaction(
            transaction_date=date(2026, 8, 12),
            invoice_number="CURRENT-0001",
            description="Current export transaction",
        )

        response = self.client.get(
            reverse("exports:transactions_csv"),
            {"year": "2026", "invoice_number": "CURRENT-0001"},
        )
        csv_text = response.content.decode()

        self.assertEqual(response.status_code, 200)
        self.assertIn(older.description, csv_text)
        self.assertIn(current.description, csv_text)
