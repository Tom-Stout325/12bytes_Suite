from datetime import date
from decimal import Decimal
from io import BytesIO, StringIO
from types import SimpleNamespace
from unittest.mock import patch

from pypdf import PdfReader

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.http import HttpResponse
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import CompanyProfile
from assets.models import Asset, AssetType
from core.models import Business, BusinessMembership
from ledger.models import Category, SubCategory, Transaction, VehicleTaxClassification
from ledger.vehicle_tax_choices import VehicleTaxAllocation as Allocation, VehicleTaxClass as Classification
from reports.profit_loss import build_profit_loss_single
from reports.schedule_c import build_schedule_c_report
from reports.tax_comparison import compare_vehicle_tax_reports
from vehicles.models import Vehicle, VehicleMiles, VehicleYear
from vehicles.queries import get_yearly_mileage_summary

YEAR = 2025


class VehicleTaxReportsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.business = Business.objects.create(name="Reports business")
        cls.foreign = Business.objects.create(name="Other business")
        CompanyProfile.objects.create(business=cls.business, company_name=cls.business.name)
        cls.user = get_user_model().objects.create_user("tax-report-owner")
        cls.member = BusinessMembership.objects.create(
            business=cls.business, user=cls.user, role=BusinessMembership.Role.OWNER,
        )
        cls.vehicle = Vehicle.objects.create(business=cls.business, label="Truck")
        cls.annual = VehicleYear.objects.create(
            business=cls.business, vehicle=cls.vehicle, year=YEAR, odometer_start=0, odometer_end=20000,
            deduction_method=VehicleYear.DeductionMethod.ACTUAL_EXPENSES, deduction_method_confirmed=True,
            standard_mileage_rate=Decimal("0.70"),
        )
        VehicleMiles.objects.create(
            business=cls.business, vehicle=cls.vehicle, date=date(YEAR, 3, 1), begin=0, end=15000,
        )

    def setUp(self):
        self.client.force_login(self.user)

    def subcategory(self, name, line, **kwargs):
        kind = kwargs.pop("category_type", "expense")
        category = Category.objects.create(
            business=self.business, name=name, category_type=kind, schedule_c_line=line,
        )
        return SubCategory.objects.create(business=self.business, category=category, name=name, **kwargs)

    def post(self, subcategory, amount, **kwargs):
        return Transaction.objects.create(
            business=self.business, date=date(YEAR, 4, 1), description=subcategory.name,
            subcategory=subcategory, amount=amount, **kwargs,
        )

    def decide(self, entry, classification=Classification.OPERATING, allocation=Allocation.ANNUAL, **kwargs):
        return VehicleTaxClassification.objects.create(
            business=self.business, posting=entry, actor=self.user, reason="Checked source",
            classification=classification, allocation=allocation, **kwargs,
        )

    def get_report(self, name, **query):
        return self.client.get(reverse(f"reports:{name}"), {"year": YEAR, **query})

    def test_actual_fuel_independent_equipment_rental_and_separate_expenses(self):
        fuel = self.subcategory("Vehicle Gas", "car_truck", requires_vehicle=True)
        equipment_fuel = self.subcategory("Generator Fuel", "supplies")
        rental = self.subcategory("Rental Fuel", "travel", requires_transport=True)
        asset = Asset.objects.create(
            business=self.business, asset_type=AssetType.objects.create(business=self.business, name="Generator"),
            name="Generator", purchase_date=date(YEAR, 1, 1),
        )
        original = self.post(fuel, 1000, vehicle=self.vehicle)
        self.decide(original)
        self.decide(self.post(fuel, 100, vehicle=self.vehicle, is_refund=True), original_posting=original)
        self.post(equipment_fuel, 200, asset=asset, asset_transaction_purpose="operating_expense")
        self.post(rental, 100, transport_type="rental_car")
        for name, amount, classification, allocation in (
            ("Business Parking", 40, Classification.PARKING_TOLLS, Allocation.DIRECT),
            ("Loan Interest", 200, Classification.INTEREST, Allocation.ANNUAL),
            ("Property Tax", 60, Classification.PROPERTY_TAX, Allocation.ANNUAL),
        ):
            entry = self.post(self.subcategory(name, "car_truck", requires_vehicle=True), amount, vehicle=self.vehicle)
            self.decide(entry, classification, allocation)
        self.annual.annual_interest_paid = Decimal("200")
        self.annual.save()
        report = build_schedule_c_report(business=self.business, year=YEAR)
        self.assertEqual({line.line: line.total for line in report.lines}, {
            "9": 715, "16b": 150, "23": 45, "22": 200, "24a": 100,
        })
        self.assertEqual(report.total, 1210)
        summary = get_yearly_mileage_summary(business=self.business, vehicle_id=self.vehicle.pk, year=YEAR)
        self.assertEqual(summary.eligible_actual_expenses, 675)
        self.assertEqual(summary.business_interest_amount, 150)
        self.assertEqual(summary.deduction_amount, 910)
        self.assertFalse(summary.tax_provisional)
        self.assertEqual(report.vehicles[0].interest_source, "ledger_reconciled")
        self.assertEqual(Transaction.objects.count(), 7)

    def test_report_parity_and_reconciliation(self):
        self.annual.deduction_method = VehicleYear.DeductionMethod.STANDARD_MILEAGE
        self.annual.save()
        sales = self.subcategory("Sales", "gross_receipts", category_type="income", account_type="income")
        self.post(sales, 100000)
        self.post(self.subcategory("Meals", "meals", deduction_rule="meals_50"), 1000)
        op = self.subcategory("Repairs", "car_truck", requires_vehicle=True)
        self.decide(self.post(op, 12000, vehicle=self.vehicle))
        expected = {"schedule_c": "$11,000", "schedule_c_yoy": "$11,000", "tax_packet": "$89,000"}
        for name, amount in expected.items():
            with self.subTest(report=name):
                response = self.get_report(name)
                self.assertContains(response, amount)
                if name == "tax_packet":
                    bridge = dict(response.context["reconciliation"])
                    components = list(bridge.values())[2:-1]
                    self.assertEqual(sum(components), 89000)
                    self.assertEqual(bridge["Vehicle book expenses added back"], 12000)
                    self.assertEqual(bridge["Nonvehicle expense adjustment"], 500)
                pdf = self.get_report(f"{name}_pdf_preview")
                self.assertEqual(pdf.status_code, 200)
                self.assertEqual(pdf["Content-Type"], "application/pdf")
                rendered = PdfReader(BytesIO(pdf.content))
                text = "\n".join(page.extract_text() for page in rendered.pages)
                self.assertIn(amount, text)
        report = self.get_report("schedule_c")
        self.assertContains(report, "Standard mileage")
        self.assertContains(report, "Calculated")
        self.assertEqual(report.context["grand_total"], 11000)
        self.assertEqual(self.get_report("schedule_c_yoy").context["year_totals"][YEAR], 11000)
        self.assertEqual(self.get_report("schedule_c", mode="books").context["grand_total"], 13000)
        self.assertEqual(build_profit_loss_single(business=self.business, year=YEAR).net_profit, 87000)

    def test_tax_review_and_pending_versus_confirmed_zero(self):
        expense = self.subcategory("Repair", "repairs", requires_vehicle=True)
        self.annual.deduction_method_confirmed = False
        self.annual.save()
        entry = self.post(expense, 80, vehicle=self.vehicle)
        self.decide(entry)
        response = self.get_report("tax_review", vehicle=self.vehicle.pk)
        self.assertContains(response, "Annual deduction method unconfirmed")
        self.assertContains(response, reverse("ledger:transaction_vehicle_tax", args=[entry.pk]))
        self.assertEqual(response.context["summary"].transaction_count, 1)
        self.assertEqual(response.context["summary"].signed_amount, 80)
        self.assertContains(self.get_report("schedule_c"), "Provisional")
        self.assertContains(self.get_report("tax_packet"), "Provisional")
        self.assertIsNone(get_yearly_mileage_summary(
            business=self.business, vehicle_id=self.vehicle.pk, year=YEAR,
        ).deduction_amount)
        other_vehicle = Vehicle.objects.create(business=self.foreign, label="Private foreign vehicle")
        denied = self.get_report("tax_review", vehicle=other_vehicle.pk)
        self.assertIn("vehicle", denied.context["form"].errors)
        self.assertNotContains(denied, other_vehicle.label)
        self.member.role = BusinessMembership.Role.VIEWER
        self.member.save()
        self.assertNotContains(self.get_report("tax_review"), reverse("ledger:transaction_vehicle_tax", args=[entry.pk]))
        self.assertEqual(self.client.post(reverse("ledger:transaction_vehicle_tax", args=[entry.pk]), {}).status_code, 403)

        self.annual.deduction_method_confirmed = True
        self.annual.save()
        VehicleMiles.objects.filter(vehicle=self.vehicle).delete()
        self.assertEqual(get_yearly_mileage_summary(
            business=self.business, vehicle_id=self.vehicle.pk, year=YEAR,
        ).deduction_amount, 0)
        self.assertContains(self.get_report("tax_review"), "No unresolved vehicle tax items")

    def test_tax_packet_pdf_actions_submit_current_year_and_detail_selections(self):
        page = self.get_report("tax_packet", include_transactions="1")
        self.assertContains(page, 'name="year"')
        self.assertContains(page, 'name="include_transactions"')
        self.assertContains(page, 'name="include_mileage"')
        self.assertContains(page, 'formaction="/reports/tax-packet/pdf/preview/"')
        self.assertContains(page, 'formaction="/reports/tax-packet/pdf/download/"')
        self.assertContains(page, 'formtarget="_blank"')

        for endpoint, download in (("tax_packet_pdf_preview", False), ("tax_packet_pdf_download", True)):
            for transactions in (False, True):
                for mileage in (False, True):
                    params = {"year": YEAR}
                    if transactions:
                        params["include_transactions"] = "1"
                    if mileage:
                        params["include_mileage"] = "1"
                    with self.subTest(endpoint=endpoint, transactions=transactions, mileage=mileage):
                        with patch("reports.views.render_pdf_from_template", return_value=SimpleNamespace(
                            response=HttpResponse(b"pdf", content_type="application/pdf"),
                        )) as render_pdf:
                            response = self.client.get(reverse(f"reports:{endpoint}"), params)
                        self.assertEqual(response.status_code, 200)
                        kwargs = render_pdf.call_args.kwargs
                        self.assertEqual(kwargs["download"], download)
                        self.assertEqual(kwargs["context"]["selected_year"], YEAR)
                        self.assertEqual(kwargs["context"]["include_transaction_detail"], transactions)
                        self.assertEqual(kwargs["context"]["include_mileage_detail"], mileage)

    def test_review_reason_pagination_preserves_signed_totals(self):
        expense = self.subcategory("Repair", "repairs", requires_vehicle=True)
        for _ in range(26):
            self.post(expense, 10, vehicle=self.vehicle)
        self.post(expense, 5, vehicle=self.vehicle, is_refund=True)
        response = self.get_report("tax_review", page=2, reason="unclassified_vehicle_expense")
        self.assertEqual(response.context["page"].number, 2)
        self.assertEqual(len(response.context["page"]), 1)
        self.assertEqual(response.context["summary"].signed_amount, 260)
        response = self.get_report("tax_review", reason="refund_original_unresolved")
        self.assertEqual(response.context["summary"].signed_amount, -5)
        self.assertContains(response, "Refund original posting unresolved")

    def test_section_179_without_service_date_is_withheld_and_capital_purchase_is_excluded(self):
        asset = Asset.objects.create(
            business=self.business, asset_type=AssetType.objects.create(business=self.business, name="Camera"),
            name="Camera", purchase_date=date(YEAR, 1, 1), purchase_price=900,
            depreciation_method=Asset.DepreciationMethod.SECTION_179, section_179_amount=200,
        )
        purchase = self.subcategory("Purchase", "depreciation", account_type="asset")
        self.post(purchase, 900, asset=asset, asset_transaction_purpose="acquisition")
        response = self.get_report("tax_packet")
        self.assertContains(response, "Section 179 placed-in-service date missing")
        self.assertContains(response, "Provisional")
        self.assertEqual(response.context["estimated_taxable_business_income"], 0)
        self.assertEqual(response.context["pl"].net_profit, 0)
        self.assertEqual(response.context["section_179"]["total_section_179"], 200)

    @override_settings(DEBUG=True, SETTINGS_MODULE="project.settings.dev")
    def test_read_only_historical_comparison_and_export(self):
        fuel = self.subcategory("Fuel", "car_truck", requires_vehicle=True)
        self.decide(self.post(fuel, 1000, vehicle=self.vehicle))
        comparison = compare_vehicle_tax_reports(business=self.business, year=YEAR)
        self.assertEqual(comparison["legacy_expenses"], 0)
        self.assertEqual(comparison["corrected_expenses"], 750)
        self.assertEqual(comparison["vehicles"][0]["vehicle_id"], self.vehicle.pk)
        stdout = StringIO()
        call_command("compare_vehicle_tax_reports", business_id=self.business.pk, year=YEAR,
                     development_data=True, stdout=stdout)
        self.assertIn('"corrected_expenses": "750.00"', stdout.getvalue())
        csv = self.client.get(reverse("exports:transactions_csv"))
        self.assertNotContains(csv, "deductible_amount")
        self.assertEqual(Transaction.objects.count(), 1)
