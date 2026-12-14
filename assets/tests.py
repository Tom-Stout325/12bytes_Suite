from datetime import date, timedelta
from decimal import Decimal
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse

from accounts.models import CompanyProfile
from assets.models import Asset, AssetType
from assets.forms import AssetForm
from core.models import Business, BusinessMembership
from flightlogs.models import FlightLog
from drones.models import BatteryFamily, DroneModel
from ledger.equipment import AssetTransactionPurpose as Purpose
from ledger.models import Category, RecurringExpense, SubCategory, Transaction


class EquipmentTests(TestCase):
    def setUp(self):
        self.business = Business.objects.create(name="Equipment Business")
        self.other_business = Business.objects.create(name="Other Equipment Business")
        self.user = get_user_model().objects.create_user("equipment-owner", password="test-password")
        BusinessMembership.objects.create(business=self.business, user=self.user, role=BusinessMembership.Role.OWNER)
        CompanyProfile.objects.create(business=self.business, created_by=self.user, company_name="Equipment Business")
        self.drone_type = AssetType.objects.create(business=self.business, name="Drone", slug="drone")
        self.controller_type = AssetType.objects.create(business=self.business, name="Controller", slug="controller")
        self.family = BatteryFamily.objects.create(manufacturer="DJI", name="Mavic 4 Pro")
        self.model = DroneModel.objects.create(
            manufacturer="DJI", name="Mavic 4 Pro", battery_family=self.family,
        )
        self.client.force_login(self.user)

    def equipment(self, name, *, active=True, model=None, asset_type=None, business=None, flightplan=True):
        return Asset.objects.create(
            business=business or self.business,
            name=name,
            asset_type=asset_type or self.drone_type,
            is_active=active,
            is_flightplan_equipment=flightplan,
            purchase_date=date(2026, 1, 1),
            purchase_price=Decimal("1000.00"),
            drone_model=model,
        )

    def test_list_requires_authentication_and_is_tenant_scoped(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse("assets:asset_list")).status_code, 302)
        self.client.force_login(self.user)
        self.equipment("Mine")
        other_type = AssetType.objects.create(business=self.other_business, name="Drone", slug="drone")
        self.equipment("Not Mine", business=self.other_business, asset_type=other_type)
        response = self.client.get(reverse("assets:asset_list"))
        self.assertContains(response, "Mine")
        self.assertNotContains(response, "Not Mine")

    def test_active_default_show_all_and_toggle_preserve_type(self):
        self.equipment("Active Drone", active=True)
        inactive = self.equipment("Inactive Drone", active=False)
        default = self.client.get(reverse("assets:asset_list"), {"type": self.drone_type.pk})
        self.assertContains(default, "Active Drone")
        self.assertNotContains(default, "Inactive Drone")
        self.assertContains(default, "Show All Equipment")
        self.assertContains(default, f"show=all&amp;type={self.drone_type.pk}")
        all_response = self.client.get(reverse("assets:asset_list"), {"show": "all", "type": self.drone_type.pk})
        self.assertContains(all_response, "Inactive Drone")
        self.assertContains(all_response, "Show Active Equipment")
        self.assertEqual(self.client.get(reverse("assets:asset_detail", args=[inactive.pk])).status_code, 200)

    def test_identity_fields_and_shared_aircraft_model(self):
        first = self.equipment("Primary", model=self.model)
        second = self.equipment("Backup", model=self.model)
        first.manufacturer, first.model, first.serial_number = "DJI", "Mavic 4 Pro", "AIRCRAFT-1"
        first.save()
        first.refresh_from_db()
        self.assertEqual(first.drone_model, second.drone_model)
        self.assertEqual((first.manufacturer, first.model, first.serial_number), ("DJI", "Mavic 4 Pro", "AIRCRAFT-1"))

    def test_identification_fields_appear_on_create_edit_and_detail(self):
        create_response = self.client.get(reverse("assets:asset_create"))
        self.assertContains(create_response, 'name="serial_number"')
        self.assertContains(create_response, 'name="faa_registration"')
        equipment = self.equipment("Identified", model=self.model)
        equipment.serial_number = "Aircraft-Serial-1"
        equipment.faa_registration = "fa1234"
        equipment.save()
        edit_response = self.client.get(reverse("assets:asset_update", args=[equipment.pk]))
        self.assertContains(edit_response, 'name="serial_number"')
        self.assertContains(edit_response, 'name="faa_registration"')
        detail_response = self.client.get(reverse("assets:asset_detail", args=[equipment.pk]))
        self.assertContains(detail_response, "Identification")
        self.assertContains(detail_response, "Aircraft-Serial-1")
        self.assertContains(detail_response, "FA1234")

    def test_blank_identifiers_are_optional_and_do_not_conflict(self):
        first = self.equipment("Blank One")
        second = self.equipment("Blank Two")
        first.full_clean()
        second.full_clean()
        self.assertEqual(first.serial_number, "")
        self.assertEqual(second.faa_registration, "")

    def test_identifiers_are_trimmed_with_serial_case_preserved_and_registration_uppercased(self):
        equipment = self.equipment("Normalized")
        equipment.serial_number = "  AbC-Serial-9  "
        equipment.faa_registration = "  fa-77x  "
        equipment.save()
        equipment.refresh_from_db()
        self.assertEqual(equipment.serial_number, "AbC-Serial-9")
        self.assertEqual(equipment.normalized_serial_number, "abc-serial-9")
        self.assertEqual(equipment.faa_registration, "FA-77X")

    def test_duplicate_nonblank_serial_is_rejected_within_business(self):
        first = self.equipment("First")
        first.serial_number = "Aircraft-AbC"
        first.save()
        duplicate = Asset(
            business=self.business,
            name="Duplicate",
            asset_type=self.drone_type,
            purchase_date=date(2026, 1, 2),
            serial_number=" aircraft-abc ",
        )
        with self.assertRaises(ValidationError) as error:
            duplicate.full_clean()
        self.assertIn("serial_number", error.exception.message_dict)

    def test_same_serial_is_allowed_in_different_businesses(self):
        first = self.equipment("Mine")
        first.serial_number = "SHARED-SERIAL"
        first.save()
        other_type = AssetType.objects.create(business=self.other_business, name="Drone", slug="drone")
        other = self.equipment("Theirs", business=self.other_business, asset_type=other_type)
        other.serial_number = " shared-serial "
        other.save()
        self.assertNotEqual(first.business_id, other.business_id)

    def test_creator_variant_is_distinct_but_can_share_battery_family(self):
        creator = DroneModel.objects.create(
            manufacturer="DJI",
            name="Mavic 4 Pro Creator",
            battery_family=self.family,
        )
        self.assertNotEqual(self.model.normalized_name, creator.normalized_name)
        self.assertEqual(creator.normalized_name, "mavic-4-pro-creator")
        self.assertEqual(self.model.battery_family, creator.battery_family)

    def test_model_level_flight_and_battery_summary(self):
        first = self.equipment("Primary", model=self.model)
        second = self.equipment("Backup", model=self.model)
        FlightLog.objects.create(business=self.business, drone_model=self.model, flight_date=date(2026, 8, 1), air_time=timedelta(hours=1), battery_serial_internal="INT-1", battery_serial_printed="PRINT-IGNORED", battery_cycle_count=41, battery_name="Pack A")
        FlightLog.objects.create(business=self.business, drone_model=self.model, flight_date=date(2026, 8, 10), air_time=timedelta(minutes=30), battery_serial_internal="INT-1", battery_cycle_count=42)
        FlightLog.objects.create(business=self.business, drone_model=self.model, flight_date=date(2026, 8, 8), air_time=None, battery_serial_printed="PRINT-2")
        FlightLog.objects.create(business=self.business, drone_model=self.model, flight_date=date(2026, 8, 9), battery_name="No serial")
        other_model = DroneModel.objects.create(manufacturer="DJI", name="Mavic 3 Pro")
        FlightLog.objects.create(business=self.business, drone_model=other_model, flight_date=date(2026, 8, 11), air_time=timedelta(hours=10), battery_serial_internal="OTHER")
        FlightLog.objects.create(business=self.other_business, drone_model=self.model, flight_date=date(2026, 8, 12), battery_serial_internal="FOREIGN")

        for equipment in (first, second):
            response = self.client.get(reverse("assets:asset_detail", args=[equipment.pk]))
            self.assertEqual(response.context["flight_summary"]["flights"], 4)
            self.assertEqual(response.context["flight_summary"]["hours"], 1.5)
            self.assertEqual(response.context["flight_summary"]["last_flight"], date(2026, 8, 10))
            batteries = {item["identifier"]: item for item in response.context["battery_summary"]}
            self.assertEqual(set(batteries), {"INT-1", "PRINT-2"})
            self.assertEqual(batteries["INT-1"]["flights"], 2)
            self.assertEqual(batteries["INT-1"]["cycle_count"], 42)
            self.assertEqual(batteries["INT-1"]["hours"], 1.5)
            self.assertIsNone(batteries["PRINT-2"]["cycle_count"])
            self.assertNotContains(response, "FOREIGN")

    def test_non_aircraft_equipment_has_no_flight_summary(self):
        controller = self.equipment("Controller", asset_type=self.controller_type)
        response = self.client.get(reverse("assets:asset_detail", args=[controller.pk]))
        self.assertNotIn("flight_summary", response.context)

    def test_variant_flights_are_separate_but_family_batteries_are_shared(self):
        creator = DroneModel.objects.create(
            manufacturer="DJI", name="Mavic 4 Pro Creator",
            battery_family=self.family,
        )
        standard_equipment = self.equipment("Standard", model=self.model)
        creator_equipment = self.equipment("Creator", model=creator)
        FlightLog.objects.create(
            business=self.business, drone_model=self.model, flight_date=date(2026, 8, 1),
            air_time=timedelta(hours=1), battery_serial_internal="SHARED", battery_cycle_count=41,
        )
        FlightLog.objects.create(
            business=self.business, drone_model=creator, flight_date=date(2026, 8, 2),
            air_time=timedelta(hours=2), battery_serial_internal="SHARED", battery_cycle_count=42,
        )
        other_family = BatteryFamily.objects.create(manufacturer="DJI", name="Mavic 3")
        other_model = DroneModel.objects.create(manufacturer="DJI", name="Mavic 3 Pro", battery_family=other_family)
        FlightLog.objects.create(
            business=self.business, drone_model=other_model, flight_date=date(2026, 8, 3),
            air_time=timedelta(hours=10), battery_serial_internal="OTHER-FAMILY",
        )
        for equipment, expected_hours in ((standard_equipment, 1.0), (creator_equipment, 2.0)):
            response = self.client.get(reverse("assets:asset_detail", args=[equipment.pk]))
            self.assertEqual(response.context["flight_summary"]["flights"], 1)
            self.assertEqual(response.context["flight_summary"]["hours"], expected_hours)
            self.assertEqual(len(response.context["battery_summary"]), 1)
            battery = response.context["battery_summary"][0]
            self.assertEqual(battery["identifier"], "SHARED")
            self.assertEqual(battery["flights"], 2)
            self.assertEqual(battery["hours"], 3.0)
            self.assertEqual(battery["cycle_count"], 42)

    def test_equipment_terminology_and_urls_remain(self):
        response = self.client.get(reverse("assets:asset_list"))
        self.assertContains(response, "Equipment")
        self.assertNotContains(response, ">Assets<")
        self.assertEqual(reverse("assets:asset_list"), "/assets/")

    def test_normal_equipment_form_hides_internal_canonical_relationship(self):
        form = AssetForm(business=self.business)
        self.assertNotIn("aircraft_model", form.fields)
        self.assertNotIn("battery_family", form.fields)

    def test_moneypro_list_shares_registry_and_filters_business_type_search_and_status(self):
        self.equipment("Flight equipment", model=self.model)
        trailer_type = AssetType.objects.create(business=self.business, name="Travel Trailer")
        trailer = self.equipment("Travel trailer", asset_type=trailer_type, active=False, flightplan=False)
        trailer.manufacturer = "Forest River"
        trailer.disposed_date = date(2026, 12, 1)
        trailer.save()
        foreign_type = AssetType.objects.create(business=self.other_business, name="Travel Trailer")
        foreign_asset = self.equipment("Foreign trailer", business=self.other_business, asset_type=foreign_type)
        url = reverse("moneypro_equipment:asset_list")

        active = self.client.get(url)
        self.assertEqual(active.context["portfolio"]["active_count"], 1)
        self.assertEqual(active.context["portfolio"]["recorded_acquisition"], Decimal("1000"))
        self.assertContains(active, 'class="kpi-card equipment-kpi ', count=4)
        self.assertContains(active, 'class="kpi-card equipment-kpi kpi-accent-secondary"')
        self.assertContains(active, "Flight equipment")
        self.assertNotContains(active, trailer.name)
        self.assertContains(active, 'id="suiteMoneyProMenu"')
        self.assertContains(active, 'id="suiteMoneyProMenuMobile"')
        self.assertContains(active, f'href="{url}"', count=2)
        self.assertContains(active, f'href="{reverse("assets:asset_list")}"')
        scoped = self.client.get(url, {"type": trailer_type.pk, "status": "disposed", "q": "forest"})
        self.assertEqual(list(scoped.context["assets"]), [trailer])
        self.assertContains(scoped, "Disposed")
        self.assertEqual(list(self.client.get(url, {"status": "all"}).context["assets"]), [
            Asset.objects.get(name="Flight equipment"), trailer,
        ])
        self.assertEqual(self.client.get(reverse("moneypro_equipment:asset_detail", args=[foreign_asset.pk])).status_code, 404)

    def test_moneypro_create_and_edit_general_equipment_preserve_route_and_identity(self):
        type_list = reverse("moneypro_equipment:asset_type_list")
        response = self.client.post(reverse("moneypro_equipment:asset_type_create"), {
            "name": "Travel Trailer", "is_active": "on", "sort_order": 5,
        })
        self.assertRedirects(response, type_list)
        asset_type = AssetType.objects.get(business=self.business, name="Travel Trailer")
        data = {
            "name": "Test trailer", "asset_type": asset_type.pk, "is_active": "on",
            "manufacturer": "Forest River", "model": "16BHS", "purchase_date": "2021-05-01",
            "purchase_price": "1000", "useful_life_years": 5,
            "depreciation_method": Asset.DepreciationMethod.MACRS_5,
        }
        response = self.client.post(reverse("moneypro_equipment:asset_create"), data)
        asset = Asset.objects.get(business=self.business, name="Test trailer")
        detail = reverse("moneypro_equipment:asset_detail", args=[asset.pk])
        self.assertRedirects(response, detail)
        uid = asset.uid
        edit = reverse("moneypro_equipment:asset_update", args=[asset.pk])
        self.assertContains(self.client.get(edit), "FAA Registration")
        self.assertNotContains(self.client.get(edit), "Mavic 4 Pro")
        self.assertRedirects(self.client.post(edit, {**data, "notes": "Updated notes"}), detail)
        asset.refresh_from_db()
        self.assertEqual(asset.uid, uid)
        self.assertEqual(asset.notes, "Updated notes")
        self.assertIsNone(asset.drone_model_id)
        self.assertFalse(asset.is_flightplan_equipment)
        self.assertFalse(Transaction.objects.exists())

    def test_equipment_summary_cards_show_consistent_repair_totals(self):
        asset = self.equipment("Field equipment")
        asset.purchase_price = Decimal("8000.00")
        asset.save()
        category = Category.objects.create(business=self.business, name="Equipment", category_type="expense")
        repairs = SubCategory.objects.create(business=self.business, category=category, name="Repairs")
        for amount in ("749.00", "1350.00"):
            Transaction.objects.create(
                business=self.business, asset=asset, subcategory=repairs, description="Field equipment repair",
                date=date(2026, 6, 1), amount=Decimal(amount), asset_transaction_purpose=Purpose.REPAIR,
            )

        listing = self.client.get(reverse("moneypro_equipment:asset_list"), {"year": 2026})
        detail = self.client.get(reverse("moneypro_equipment:asset_detail", args=[asset.pk]), {"year": 2026})
        self.assertEqual(listing.context["portfolio"]["year_operating"], Decimal("2099.00"))
        self.assertEqual(listing.context["portfolio"]["ownership_cost"], Decimal("10099.00"))
        summary = detail.context["asset"]
        self.assertEqual(summary.year_operating, Decimal("2099.00"))
        self.assertEqual(summary.lifetime_operating, Decimal("2099.00"))
        self.assertEqual(summary.ownership_cost, Decimal("10099.00"))
        for response in (listing, detail):
            self.assertContains(response, 'class="equipment-summary-grid mb-3"', count=1)
            self.assertNotContains(response, 'class="kpi-grid')
            self.assertContains(response, 'class="equipment-kpi-text"', count=4)
            self.assertContains(response, 'class="kpi-card equipment-kpi ', count=4)
            self.assertContains(response, '<p class="kpi-value">$10,099.00</p>', html=True)
        self.assertContains(detail, '<p class="kpi-value">$2,099.00</p>', html=True, count=2)

    def test_moneypro_detail_summarizes_signed_postings_without_double_counting(self):
        asset = self.equipment("Trailer")
        asset.purchase_price = Decimal("8000")
        asset.disposal_price = Decimal("3000")
        asset.save()
        category = Category.objects.create(business=self.business, name="Equipment", category_type="expense")
        operating = SubCategory.objects.create(business=self.business, category=category, name="Repairs")
        purchase = SubCategory.objects.create(
            business=self.business, category=category, name="Equipment purchase", account_type="asset",
        )
        income = Category.objects.create(business=self.business, name="Income", category_type="income")
        disposal = SubCategory.objects.create(
            business=self.business, category=income, name="Equipment sale", account_type="income",
        )
        url = reverse("moneypro_equipment:asset_detail", args=[asset.pk])

        def post(description, amount, purpose, subcategory=operating, *, year=2026, refund=False):
            return Transaction.objects.create(
                business=self.business, asset=asset, date=date(year, 1, 1), amount=Decimal(amount),
                subcategory=subcategory, description=description, is_refund=refund,
                asset_transaction_purpose=purpose,
            )

        post("Purchase", "8000", Purpose.ACQUISITION, purchase)
        post("Repair", "749", Purpose.REPAIR)
        initial = self.client.get(url, {"year": 2026})
        summary = initial.context["asset"]
        self.assertContains(initial, "Fully reconciled")
        self.assertEqual(initial.context["reconciliation"]["difference"], Decimal("0"))
        self.assertNotContains(initial, "capital improvements")
        self.assertEqual((summary.purchase_price, summary.year_operating, summary.ownership_cost), (8000, 749, 8749))
        self.assertEqual(summary.linked_acquisitions, 8000)

        post("Repair refund", "100", Purpose.REPAIR, refund=True)
        summary = self.client.get(url, {"year": 2026}).context["asset"]
        self.assertEqual((summary.year_operating, summary.ownership_cost), (649, 8649))

        post("Upgrade", "500", Purpose.CAPITAL_IMPROVEMENT, purchase)
        post("Unknown transaction", "200", Purpose.UNCLASSIFIED)
        post("Disposal", "3000", Purpose.DISPOSAL, disposal)
        post("Disposal refund", "25", Purpose.DISPOSAL, disposal, refund=True)
        recurring = RecurringExpense.objects.create(
            business=self.business, asset=asset, subcategory=operating, asset_transaction_purpose=Purpose.MAINTENANCE,
            name="Roadside plan", description="Roadside plan", amount=Decimal("30"),
        )
        response = self.client.get(url, {"year": 2026})
        summary = response.context["asset"]
        self.assertEqual((summary.year_operating, summary.lifetime_improvements, summary.ownership_cost), (649, 500, 9149))
        self.assertEqual((summary.unclassified_count, summary.unclassified_amount), (1, 200))
        self.assertEqual((summary.disposal_price, summary.linked_disposal), (3000, 2975))
        self.assertContains(response, 'class="kpi-card equipment-kpi ', count=4)
        self.assertContains(response, 'class="kpi-card equipment-kpi kpi-accent-danger"', count=2)
        self.assertContains(response, "nav nav-tabs equipment-tabs")
        self.assertContains(response, "$9,149.00")
        self.assertContains(response, "1 unclassified transaction")
        self.assertContains(response, "Recorded disposal price")
        self.assertContains(response, "Linked disposal proceeds")

        recurring.process(as_of=date(2025, 1, 1))
        prior_year = self.client.get(url, {"year": 2025})
        previous = prior_year.context["asset"]
        self.assertEqual(
            list(prior_year.context["operating_breakdown"].values_list(
                "subcategory__name", "selected_year", "lifetime",
            )),
            [("Repairs", Decimal("30"), Decimal("679"))],
        )
        self.assertContains(prior_year, "Lifetime capital improvements")
        self.assertNotContains(prior_year, "2025 capital improvements")
        self.assertContains(prior_year, 'scope="row">Total</th>')
        self.assertEqual((previous.year_operating, previous.lifetime_operating, previous.ownership_cost), (30, 679, 9179))
        expenses = self.client.get(url, {"year": 2026, "tab": "expenses", "purpose": "repair"})
        self.assertContains(expenses, "Roadside plan")
        self.assertContains(expenses, "-$100.00")
        self.assertEqual(list(expenses.context["category_totals"].values_list("total", flat=True)), [649])
        self.assertNotContains(expenses, "Unknown transaction")
        unclassified = self.client.get(url, {"year": 2026, "tab": "expenses", "purpose": "unclassified"})
        self.assertContains(unclassified, "Unknown transaction")
        self.assertContains(unclassified, "Classify")
        overview = self.client.get(reverse("moneypro_equipment:asset_list"), {"year": 2026})
        self.assertEqual(overview.context["portfolio"]["ownership_cost"], previous.ownership_cost)
        self.assertEqual(overview.context["portfolio"]["year_operating"], 649)
        self.assertContains(self.client.get(url, {"tab": "depreciation"}), "Recorded depreciation details")
        post("Acquisition refund", "50", Purpose.ACQUISITION, purchase, refund=True)
        reconciliation = self.client.get(url, {"year": 2026})
        self.assertContains(reconciliation, "Difference from original purchase price")
        self.assertEqual(reconciliation.context["reconciliation"]["difference"], Decimal("-50"))
        self.assertEqual(reconciliation.context["asset"].ownership_cost, previous.ownership_cost)
        self.assertRedirects(
            self.client.post(reverse("moneypro_equipment:asset_delete", args=[asset.pk])),
            url, fetch_redirect_response=False,
        )
        self.assertContains(self.client.get(url), "linked to financial records")
        self.assertTrue(Asset.objects.filter(pk=asset.pk).exists())

    @override_settings(STORAGES={
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    })
    def test_equipment_document_downloads_require_business_and_linked_transaction(self):
        asset = self.equipment("Camera")
        other = self.equipment("Unrelated")
        category = Category.objects.create(business=self.business, name="Equipment", category_type="expense")
        subcategory = SubCategory.objects.create(business=self.business, category=category, name="Repair")
        asset.receipt.save("receipt.pdf", ContentFile(b"purchase"))
        posting = Transaction.objects.create(
            business=self.business, asset=asset, subcategory=subcategory, description="Camera repair",
            asset_transaction_purpose=Purpose.REPAIR,
        )
        posting.receipt.save("repair.pdf", ContentFile(b"repair"))
        url = reverse("moneypro_equipment:asset_detail", args=[asset.pk])
        document = reverse("moneypro_equipment:transaction_receipt", args=[asset.pk, posting.pk])
        self.assertContains(self.client.get(url, {"tab": "documents"}), document)
        response = self.client.get(document)
        self.assertEqual(b"".join(response.streaming_content), b"repair")
        self.assertEqual(self.client.get(reverse("moneypro_equipment:transaction_receipt", args=[other.pk, posting.pk])).status_code, 404)
        membership = BusinessMembership.objects.get(user=self.user)
        membership.business = self.other_business
        membership.save()
        CompanyProfile.objects.create(business=self.other_business, created_by=self.user, company_name="Other Business")
        self.assertEqual(self.client.get(document).status_code, 404)
        self.assertEqual(self.client.get(reverse("moneypro_equipment:asset_receipt", args=[asset.pk])).status_code, 404)

    def test_financials_exclude_legacy_cross_business_posting_and_include_inactive_equipment(self):
        asset = self.equipment("Retired equipment")
        foreign_type = AssetType.objects.create(business=self.other_business, name="Equipment")
        foreign_asset = self.equipment("Foreign equipment", business=self.other_business, asset_type=foreign_type)
        foreign_category = Category.objects.create(business=self.other_business, name="Costs", category_type="expense")
        foreign_subcategory = SubCategory.objects.create(
            business=self.other_business, category=foreign_category, name="Repairs",
        )
        foreign_transaction = Transaction.objects.create(
            business=self.other_business, asset=foreign_asset, subcategory=foreign_subcategory,
            description="Foreign repair sample", amount=Decimal("999"),
            asset_transaction_purpose=Purpose.REPAIR, date=date(2026, 1, 1),
        )
        # Emulate a legacy link created outside the normal model validation path.
        Transaction.objects.filter(pk=foreign_transaction.pk).update(asset=asset)
        url = reverse("moneypro_equipment:asset_detail", args=[asset.pk])
        self.assertRedirects(self.client.post(url, {"action": "archive"}), url)
        detail = self.client.get(url, {"year": 2026})
        self.assertEqual(detail.context["asset"].ownership_cost, Decimal("1000"))
        self.assertNotContains(self.client.get(url, {"year": 2026, "tab": "expenses"}), "Foreign repair sample")
        response = self.client.get(reverse("moneypro_equipment:asset_list"), {"status": "inactive", "year": 2026})
        self.assertEqual(list(response.context["assets"]), [asset])
        self.assertEqual(response.context["portfolio"]["active_count"], 0)
        self.assertEqual(response.context["portfolio"]["year_operating"], 0)
        self.assertEqual(response.context["portfolio"]["ownership_cost"], 1000)

    def test_historical_purchase_link_and_reconciliation_without_new_transactions(self):
        asset = self.equipment("Workstation")
        other_asset = self.equipment("Other equipment")
        category = Category.objects.create(business=self.business, name="Equipment", category_type="expense")
        subcategory = SubCategory.objects.create(business=self.business, category=category, name="Purchases")
        foreign_category = Category.objects.create(business=self.other_business, name="Foreign", category_type="expense")
        foreign_subcategory = SubCategory.objects.create(
            business=self.other_business, category=foreign_category, name="Foreign purchases",
        )

        def entry(description, amount, **extra):
            values = {"business": self.business, "subcategory": subcategory, "date": date(2026, 2, 1)}
            values.update(extra)
            return Transaction.objects.create(description=description, amount=Decimal(amount), **values)

        first = entry("Workstation deposit", "400")
        second = entry("Workstation balance", "600")
        third = entry("Additional purchase", "50", asset=asset, asset_transaction_purpose=Purpose.UNCLASSIFIED)
        elsewhere = entry("Other purchase", "400", asset=other_asset, asset_transaction_purpose=Purpose.ACQUISITION)
        foreign = entry("Foreign purchase", "400", business=self.other_business, subcategory=foreign_subcategory)
        refund = entry("Workstation refund", "1050", is_refund=True)
        url = reverse("moneypro_equipment:link_purchase", args=[asset.pk])
        detail = reverse("moneypro_equipment:asset_detail", args=[asset.pk])
        initial = self.client.get(detail)
        self.assertContains(initial, "No acquisition transaction linked")
        self.assertNotContains(initial, "Difference from original purchase price")
        self.assertContains(initial, url)
        search = self.client.get(url, {
            "start": "2026-01-01", "end": "2026-02-02", "query": "Workstation",
            "amount": "400", "category": category.pk, "subcategory": subcategory.pk,
        })
        self.assertEqual(list(search.context["purchases"]), [first])
        for invalid in (elsewhere, foreign, refund):
            self.assertEqual(self.client.get(url, {"purchase": invalid.pk}).status_code, 404)
            self.assertEqual(self.client.post(url, {"purchase": invalid.pk}).status_code, 404)

        confirmation = self.client.get(url, {"purchase": first.pk})
        self.assertContains(confirmation, "Confirm link")
        self.assertIsNone(Transaction.objects.get(pk=first.pk).asset_id)
        self.client.post(url, {"purchase": first.pk, "revision": "stale"})
        self.assertIsNone(Transaction.objects.get(pk=first.pk).asset_id)
        for purchase, status, difference in (
            (first, "Partially reconciled", Decimal("-600")),
            (second, "Fully reconciled", Decimal("0")),
            (third, "Linked acquisition amount exceeds recorded purchase price", Decimal("50")),
        ):
            self.assertRedirects(self.client.post(url, {
                "purchase": purchase.pk, "revision": purchase.updated_at.isoformat(),
            }), detail)
            purchase.refresh_from_db()
            self.assertEqual((purchase.asset, purchase.asset_transaction_purpose), (asset, Purpose.ACQUISITION))
            self.assertEqual((purchase.date, purchase.category, purchase.subcategory, purchase.trans_type),
                             (date(2026, 2, 1), category, subcategory, Transaction.TransactionType.EXPENSE))
            result = self.client.get(detail)
            self.assertContains(result, status)
            self.assertContains(result, reverse("ledger:transaction_detail", args=[purchase.pk]))
            self.assertEqual(result.context["reconciliation"]["difference"], difference)

        refund.asset = asset
        refund.asset_transaction_purpose = Purpose.ACQUISITION
        refund.save()
        result = self.client.get(detail)
        self.assertContains(result, "Partially reconciled")
        self.assertEqual(result.context["asset"].acquisition_count, 4)
        self.assertEqual(result.context["asset"].linked_acquisitions, 0)
        self.assertEqual(result.context["asset"].ownership_cost, 1000)
        self.assertEqual(Transaction.objects.count(), 6)

    def test_user_facing_delete_protects_flight_history_in_both_contexts(self):
        asset = self.equipment("Aircraft with history", model=self.model)
        flight = FlightLog.objects.create(business=self.business, equipment=asset, flight_date=date(2026, 1, 3))

        for namespace in ("assets", "moneypro_equipment"):
            url = reverse(f"{namespace}:asset_delete", args=[asset.pk])
            detail = reverse(f"{namespace}:asset_detail", args=[asset.pk])
            self.assertEqual(self.client.delete(url).status_code, 405)
            self.assertRedirects(self.client.post(url), detail, fetch_redirect_response=False)
            self.assertContains(self.client.get(detail), "has flight history")
        flight.refresh_from_db()
        self.assertEqual(flight.equipment, asset)

    def test_application_filters_and_flightplan_object_scope(self):
        drone = self.equipment("Operational aircraft")
        trailer = self.equipment("Travel trailer", flightplan=False)
        foreign_type = AssetType.objects.create(business=self.other_business, name="Aircraft")
        foreign = self.equipment("Foreign drone", business=self.other_business, asset_type=foreign_type)
        moneypro = reverse("moneypro_equipment:asset_list")
        flightplan = reverse("assets:asset_list")

        self.assertEqual(list(self.client.get(flightplan).context["assets"]), [drone])
        self.assertEqual(list(self.client.get(flightplan, {"show": "all"}).context["assets"]), [drone])
        for visibility, expected in (("", [drone, trailer]), ("flightplan", [drone]), ("moneypro", [trailer])):
            response = self.client.get(moneypro, {"visibility": visibility})
            self.assertEqual(list(response.context["assets"]), expected)
            self.assertEqual(response.context["portfolio"]["active_count"], len(expected))
        self.assertContains(self.client.get(moneypro), 'border">FlightPlan</span>', count=2)
        for action in ("asset_detail", "asset_update", "asset_delete"):
            self.assertEqual(self.client.get(reverse(f"assets:{action}", args=[trailer.pk])).status_code, 404)
            self.assertEqual(self.client.get(reverse(f"assets:{action}", args=[foreign.pk])).status_code, 404)
            self.assertEqual(self.client.get(reverse(f"moneypro_equipment:{action}", args=[foreign.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("assets:asset_delete", args=[trailer.pk])).status_code, 404)
        export_url = reverse("exports:assets_csv")
        response = self.client.get(export_url, {"visibility": "flightplan"})
        self.assertContains(response, drone.name)
        self.assertNotContains(response, trailer.name)
        self.assertNotContains(response, foreign.name)
        self.assertContains(self.client.get(export_url), trailer.name)

    @override_settings(STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    })
    def test_context_defaults_and_visibility_edits_preserve_flight_history(self):
        flightplan_create = reverse("assets:asset_create")
        moneypro_create = reverse("moneypro_equipment:asset_create")
        self.assertIs(self.client.get(flightplan_create).context["form"]["is_flightplan_equipment"].value(), True)
        self.assertIs(self.client.get(moneypro_create).context["form"]["is_flightplan_equipment"].value(), False)
        data = {
            "name": "Survey aircraft", "asset_type": self.drone_type.pk, "is_active": "on",
            "purchase_date": "2026-01-01", "purchase_price": "100",
            "useful_life_years": 5, "depreciation_method": Asset.DepreciationMethod.MACRS_5,
        }
        response = self.client.post(flightplan_create, {**data, "is_flightplan_equipment": "on"})
        asset = Asset.objects.get(name=data["name"])
        self.assertTrue(asset.is_flightplan_equipment)
        flightplan_detail = reverse("assets:asset_detail", args=[asset.pk])
        moneypro_detail = reverse("moneypro_equipment:asset_detail", args=[asset.pk])
        self.assertRedirects(response, flightplan_detail)
        flight = FlightLog.objects.create(business=self.business, equipment=asset, flight_date=date(2026, 1, 2))
        flight_url = reverse("flightlogs:flightlog_detail", args=[flight.pk])
        self.assertContains(self.client.get(flight_url), f'href="{flightplan_detail}"')
        moneypro_edit = reverse("moneypro_equipment:asset_update", args=[asset.pk])
        flightplan_edit = reverse("assets:asset_update", args=[asset.pk])
        self.assertIs(self.client.get(moneypro_edit).context["form"]["is_flightplan_equipment"].value(), True)
        response = self.client.post(flightplan_edit, data, follow=True)
        self.assertRedirects(response, reverse("assets:asset_list"))
        self.assertContains(response, "It remains available in MoneyPro.")
        asset.refresh_from_db()
        flight.refresh_from_db()
        self.assertFalse(asset.is_flightplan_equipment)
        self.assertEqual(flight.equipment_id, asset.pk)
        self.assertEqual(self.client.get(flightplan_detail).status_code, 404)
        self.assertContains(self.client.get(flight_url), f'href="{moneypro_detail}"')
        self.assertIs(self.client.get(moneypro_edit).context["form"]["is_flightplan_equipment"].value(), False)
        self.assertRedirects(
            self.client.post(moneypro_edit, {**data, "is_flightplan_equipment": "on"}),
            moneypro_detail,
        )
        asset.refresh_from_db()
        self.assertTrue(asset.is_flightplan_equipment)
        self.assertEqual(self.client.get(flightplan_detail).status_code, 200)
        self.assertRedirects(
            self.client.post(flightplan_create, {**data, "name": "Opted out"}),
            reverse("assets:asset_list"),
        )
        self.assertFalse(Asset.objects.get(name="Opted out").is_flightplan_equipment)

    def test_disposal_and_explicit_activation(self):
        asset = self.equipment("Retired")
        asset.disposed_date = date(2026, 2, 1)
        asset.disposal_price = Decimal("250")
        asset.save(update_fields=["disposed_date", "disposal_price"])
        asset.refresh_from_db()
        self.assertFalse(asset.is_active)
        asset.is_active = True
        asset.save()
        self.assertFalse(asset.is_active)
        asset.disposed_date = None
        asset.is_active = True
        asset.save(update_fields=["is_active"])
        asset.refresh_from_db()
        self.assertFalse(asset.is_active)
        self.assertIsNotNone(asset.disposed_date)
        asset.disposed_date = None
        asset.save(update_fields=["disposed_date"])
        asset.refresh_from_db()
        self.assertFalse(asset.is_active)
        self.assertEqual(asset.disposal_price, 250)
        asset.is_active = True
        asset.save(update_fields=["is_active"])
        asset.refresh_from_db()
        self.assertTrue(asset.currently_active)

    def test_disposal_on_equipment_edit(self):
        asset = self.equipment("Survey aircraft")
        edit = reverse("moneypro_equipment:asset_update", args=[asset.pk])
        detail = reverse("moneypro_equipment:asset_detail", args=[asset.pk])
        data = {
            "name": asset.name, "asset_type": self.drone_type.pk, "is_flightplan_equipment": "on",
            "purchase_date": "2026-01-01", "purchase_price": "1000", "disposal_price": "200",
            "useful_life_years": 5, "depreciation_method": Asset.DepreciationMethod.MACRS_5,
        }
        self.assertRedirects(self.client.post(edit, {
            **data, "disposed_date": "2026-03-01", "is_active": "on",
        }), detail)
        asset.refresh_from_db()
        self.assertFalse(asset.is_active)
        self.assertEqual(asset.status_label, "Disposed")
        self.assertNotContains(self.client.get(detail), "Add Expense")
        self.assertRedirects(self.client.post(edit, data), detail)
        asset.refresh_from_db()
        self.assertEqual(asset.status_label, "Inactive")
        self.assertEqual(asset.disposal_price, 200)
        self.assertRedirects(self.client.post(edit, {**data, "is_active": "on"}), detail)
        asset.refresh_from_db()
        self.assertTrue(asset.currently_active)

    def test_legacy_disposal_filters_and_history(self):
        from django.contrib import admin
        from django.test import RequestFactory
        from ledger.forms import equipment_choices

        active = self.equipment("Active drone")
        inactive = self.equipment("Inactive drone", active=False)
        sold = self.equipment("Sold drone")
        flight = FlightLog.objects.create(business=self.business, equipment=sold, flight_date=date(2026, 1, 2))
        category = Category.objects.create(business=self.business, name="Equipment", category_type="expense")
        sub = SubCategory.objects.create(business=self.business, category=category, name="Repairs")
        tx = Transaction.objects.create(
            business=self.business, asset=sold, date=date(2026, 1, 2), amount=Decimal("25"),
            subcategory=sub, description="Old repair", asset_transaction_purpose=Purpose.REPAIR,
        )
        Asset.objects.filter(business=self.business, pk=sold.pk).update(disposed_date=date(2026, 3, 1))
        url = reverse("moneypro_equipment:asset_list")
        self.assertEqual(self.client.get(reverse("dashboard:home")).context["active_assets"], 1)
        for status, expected in (("active", [active]), ("inactive", [inactive]), ("disposed", [sold]),
                                 ("all", [active, inactive, sold])):
            response = self.client.get(url, {"status": status, "year": 2026})
            self.assertCountEqual(response.context["assets"], expected)
            portfolio = response.context["portfolio"]
            self.assertEqual(portfolio["active_count"], int(active in expected))
            self.assertEqual(portfolio["ownership_cost"], 1000 * len(expected) + (25 if sold in expected else 0))
        flightplan = reverse("assets:asset_list")
        self.assertNotContains(self.client.get(flightplan), sold.name)
        self.assertContains(self.client.get(flightplan, {"show": "all"}), sold.name)
        self.assertNotIn(sold, equipment_choices(self.business, None))
        self.assertIn(sold, equipment_choices(self.business, tx.asset_id))
        request = RequestFactory().get("/")
        request.business = self.business
        request.user = self.user
        log_admin = admin.site._registry[FlightLog]
        self.assertCountEqual(log_admin.get_form(request).base_fields["equipment"].queryset, [active])
        self.assertIn(sold, log_admin.get_form(request, flight).base_fields["equipment"].queryset)
        sold.refresh_from_db()
        self.assertFalse(AssetForm(instance=sold, business=self.business)["is_active"].value())
        sold.refresh_from_db()
        sold.disposed_date = None
        sold.save()
        sold.refresh_from_db()
        self.assertFalse(sold.is_active)
        tx.refresh_from_db()
        flight.refresh_from_db()
        self.assertEqual((tx.asset_id, flight.equipment_id), (sold.pk, sold.pk))

    def test_repair_equipment_status(self):
        sold = self.equipment("Legacy aircraft")
        active = self.equipment("Working aircraft")
        other_type = AssetType.objects.create(business=self.other_business, name="Other", slug="other")
        foreign = self.equipment("Foreign aircraft", business=self.other_business, asset_type=other_type)
        for item in (sold, foreign):
            Asset.objects.filter(business=item.business, pk=item.pk).update(
                disposed_date=date(2026, 3, 1), disposal_price=Decimal("350"),
            )
        rows = Asset.objects.filter(business=self.business, pk=sold.pk)
        before = rows.values().get()
        output = StringIO()
        call_command("repair_equipment_status", business=self.business.pk, stdout=output)
        self.assertIn("Dry run", output.getvalue())
        self.assertIn("Legacy aircraft", output.getvalue())
        self.assertIn("2026-03-01", output.getvalue())
        self.assertNotIn(foreign.name, output.getvalue())
        self.assertEqual(rows.values().get(), before)
        for count in (1, 0):
            output = StringIO()
            call_command("repair_equipment_status", business=self.business.slug, apply=True, stdout=output)
            self.assertIn(f"Deactivated: {count}", output.getvalue())
            self.assertEqual(rows.values().get(), {**before, "is_active": False})
        for item in (foreign, active):
            item.refresh_from_db()
            self.assertTrue(item.is_active)

    def test_choose_existing_equipment(self):
        url = reverse("assets:choose_equipment")
        quick = reverse("moneypro_equipment:choose_equipment")
        first = self.equipment("Existing aircraft", flightplan=False)
        second = self.equipment("Existing controller", flightplan=False)
        camper = self.equipment("Camper", flightplan=False)
        inactive = self.equipment("Inactive drone", active=False, flightplan=False)
        disposed = self.equipment("Sold drone", flightplan=False)
        disposed.disposed_date = date(2026, 3, 1)
        disposed.save()
        foreign_type = AssetType.objects.create(business=self.other_business, name="Other", slug="other")
        foreign = self.equipment("Foreign drone", business=self.other_business, asset_type=foreign_type, flightplan=False)
        flight = FlightLog.objects.create(business=self.business, equipment=first, flight_date=date(2026, 1, 2))
        count = Asset.objects.count()
        self.assertContains(self.client.get(reverse("assets:asset_list")), "Choose Existing Equipment")
        page = self.client.get(url)
        self.assertContains(page, first.name)
        for excluded in (inactive, disposed, foreign):
            self.assertNotContains(page, excluded.name)
            self.assertEqual(self.client.post(url, {"equipment": [first.pk, excluded.pk]}).status_code, 400)
        self.assertFalse(Asset.objects.filter(is_flightplan_equipment=True).exists())
        self.assertRedirects(self.client.post(url, {"equipment": [first.pk, second.pk]}), reverse("assets:asset_list"))
        self.assertContains(self.client.get(reverse("assets:asset_list")), first.name)
        self.assertEqual(Asset.objects.filter(is_flightplan_equipment=True).count(), 2)
        self.assertEqual(Asset.objects.count(), count)
        flight.refresh_from_db()
        self.assertEqual(flight.equipment_id, first.pk)
        BusinessMembership.objects.filter(user=self.user).update(role=BusinessMembership.Role.VIEWER)
        for path in (quick, url):
            self.assertEqual(self.client.post(path, {"equipment": camper.pk}).status_code, 403)
        camper.refresh_from_db()
        self.assertFalse(camper.is_flightplan_equipment)

    def test_quick_inclusion_preserves_visibility_on_edit(self):
        asset = self.equipment("Aircraft", flightplan=False)
        url = reverse("moneypro_equipment:asset_list")
        self.assertContains(self.client.get(url), "Include in FlightPlan")
        self.assertRedirects(self.client.post(reverse("moneypro_equipment:choose_equipment"),
                                              {"equipment": asset.pk}), url)
        self.assertNotContains(self.client.get(url), "Include in FlightPlan")
        edit = reverse("moneypro_equipment:asset_update", args=[asset.pk])
        form = self.client.get(edit).context["form"]
        data = {field.name: field.value() for field in form if field.value() and field.name != "receipt"}
        self.assertRedirects(self.client.post(edit, {**data, "name": "Renamed"}),
                             reverse("moneypro_equipment:asset_detail", args=[asset.pk]))
        asset.refresh_from_db()
        self.assertTrue(asset.is_flightplan_equipment)

    def test_classification_review_and_editor(self):
        asset = self.equipment("Survey drone")
        other = self.equipment("Camper")
        category = Category.objects.create(business=self.business, name="Equipment", category_type="expense")
        sub = SubCategory.objects.create(business=self.business, category=category, name="Repairs")
        entries = [
            Transaction.objects.create(
                business=self.business, asset=item, subcategory=sub, date=date(year, 1, 1),
                amount=Decimal("25"), description=f"Repair {year}", asset_transaction_purpose=Purpose.UNCLASSIFIED,
            )
            for item, year in [(asset, 2025), (asset, 2026), (other, 2024)]
        ]
        listing = reverse("moneypro_equipment:asset_list") + "?q=Survey&year=2026"
        review = reverse("moneypro_equipment:classification_review")
        single = f"{review}?equipment={asset.pk}"
        page = self.client.get(listing)
        self.assertContains(page, "Needs Classification (2)", count=2)
        self.assertContains(page, single)
        self.assertContains(self.client.get(reverse("moneypro_equipment:asset_detail", args=[asset.pk])), single)
        self.assertContains(self.client.get(review), "Repair 2024")
        for url in (single, review + "?q=Survey&year=2026"):
            page = self.client.get(url)
            self.assertContains(page, "Repair 2025")
            self.assertContains(page, "Repair 2026")
            self.assertNotContains(page, "Repair 2024")
        for tx in entries[:2]:
            editor = reverse("ledger:transaction_update", args=[tx.pk]) + f"?equipment={asset.pk}&from_review=1"
            self.assertContains(self.client.get(editor), f'href="{single}"')
            response = self.client.post(editor, {
                "asset": asset.pk, "equipment_mode": "existing", "date": tx.date, "amount": tx.amount,
                "description": tx.description, "subcategory": sub.pk, "revision": tx.updated_at.isoformat(),
                "asset_transaction_purpose": Purpose.REPAIR,
            })
            self.assertRedirects(response, single)
        page = self.client.get(listing)
        self.assertNotContains(page, "Needs Classification")
        self.assertNotContains(page, "Review &amp; Classify")
        self.assertContains(self.client.get(single), "No unclassified transactions")

    def test_review_command_is_read_only_and_business_scoped(self):
        hidden = self.equipment("Unclassified camera", flightplan=False)
        self.equipment("Visible aircraft")
        self.equipment("Foreign equipment", business=self.other_business, flightplan=False,
                       asset_type=AssetType.objects.create(business=self.other_business, name="Camera"))
        FlightLog.objects.create(business=self.business, equipment=hidden, flight_date=date(2026, 1, 3))
        out = StringIO()
        call_command("review_flightplan_equipment", business=self.business.slug, stdout=out)
        result = out.getvalue()
        self.assertIn("Unclassified camera", result)
        self.assertIn("has flight history", result)
        self.assertNotIn("Visible aircraft", result)
        self.assertNotIn("Foreign equipment", result)
        hidden.refresh_from_db()
        self.assertFalse(hidden.is_flightplan_equipment)


class EquipmentTypeSeedTests(TestCase):
    def setUp(self):
        self.business = Business.objects.create(name="Seed Business")
        self.other_business = Business.objects.create(name="Other Seed Business")

    def run_seed(self):
        output = StringIO()
        call_command("seed_equipment_types", business=str(self.business.pk), stdout=output)
        return output.getvalue()

    def test_seeded_types_appear_in_business_scoped_equipment_form(self):
        AssetType.objects.create(
            business=self.other_business,
            name="Other Tenant Only",
            slug="other-tenant-only",
        )
        output = self.run_seed()
        choices = AssetForm(business=self.business).fields["asset_type"].queryset
        self.assertEqual(
            list(choices.values_list("name", flat=True)),
            ["Drone", "Controller", "Camera", "Computer", "Storage", "Accessory", "Other"],
        )
        self.assertTrue(choices.filter(name="Drone").exists())
        self.assertFalse(choices.filter(name="Other Tenant Only").exists())
        self.assertIn("created=7 existing=0", output)

    def test_seed_is_idempotent_preserves_custom_types_and_omits_battery(self):
        custom = AssetType.objects.create(
            business=self.business,
            name="Thermal Sensor",
            slug="thermal-sensor",
            sort_order=5,
            is_active=False,
        )
        self.run_seed()
        second_output = self.run_seed()
        custom.refresh_from_db()
        self.assertFalse(custom.is_active)
        self.assertEqual(custom.name, "Thermal Sensor")
        self.assertEqual(AssetType.objects.filter(business=self.business).count(), 8)
        self.assertFalse(AssetType.objects.filter(business=self.business, name__iexact="Battery").exists())
        self.assertIn("created=0 existing=7", second_output)

    def test_existing_name_is_not_duplicated_or_renamed(self):
        existing = AssetType.objects.create(
            business=self.business,
            name="Drone",
            slug="custom-drone-slug",
            sort_order=77,
            is_active=False,
        )
        self.run_seed()
        existing.refresh_from_db()
        self.assertEqual((existing.slug, existing.sort_order, existing.is_active), ("custom-drone-slug", 77, False))
        self.assertEqual(AssetType.objects.filter(business=self.business, name__iexact="Drone").count(), 1)


class FlightPlanEquipmentMigrationTests(TransactionTestCase):
    previous = ("assets", "0007_asset_faa_registration")
    current = ("assets", "0008_asset_flightplan_visibility")

    def test_backfill_uses_catalog_and_type_evidence_and_preserves_relationships(self):
        latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        before = MigrationExecutor(connection).migrate([self.previous]).apps
        business = before.get_model("core", "Business").objects.create(name="Legacy", slug="legacy")
        old_asset = before.get_model("assets", "Asset")
        old_type = before.get_model("assets", "AssetType")
        aircraft = before.get_model("assets", "AircraftModel").objects.create(
            business=business, name="Survey Aircraft", normalized_name="survey-aircraft",
        )
        drone = before.get_model("drones", "DroneModel").objects.create(
            manufacturer="DJI", name="Catalog Drone", normalized_name="catalog-drone",
        )
        cases = [
            ("Legacy Aircraft", "aircraft", True, {}),
            ("Legacy Drone", "UAV", True, {}),
            ("Legacy Controller", "controller", True, {}),
            ("Spare pack", "drone-battery", True, {}),
            ("Catalog Aircraft", "equipment", True, {"aircraft_model": aircraft}),
            ("Catalog Drone", "equipment", True, {"drone_model": drone}),
            ("Drone camera", "camera", False, {}),
            ("Survey controller", "accessory", False, {}),
            ("Backup battery", "battery", False, {}),
            ("Photo laptop", "computer", False, {}),
            ("Travel Trailer", "travel-trailer", False, {}),
            ("Truck", "vehicle", False, {}),
        ]
        expected = {}
        for name, slug, include, catalog in cases:
            kind, _ = old_type.objects.get_or_create(business=business, slug=slug, defaults={"name": slug})
            asset = old_asset.objects.create(
                business=business, name=name, asset_type=kind, purchase_date=date(2026, 1, 1), **catalog,
            )
            expected[asset.pk] = (include, asset.uid, asset.aircraft_model_id, asset.drone_model_id)

        general_equipment = old_asset.objects.get(name="Drone camera")
        # A historical link alone does not classify the physical asset.
        flight = before.get_model("flightlogs", "FlightLog").objects.create(
            business=business, equipment=general_equipment, flight_date=date(2026, 2, 1),
        )
        category = before.get_model("ledger", "Category").objects.create(
            business=business, name="Insurance", slug="insurance", category_type="expense",
        )
        subcategory = before.get_model("ledger", "SubCategory").objects.create(
            business=business, category=category, name="Equipment insurance", slug="equipment-insurance",
        )
        posting = {
            "business": business, "asset": general_equipment, "category": category, "subcategory": subcategory,
            "description": "Equipment insurance", "amount": Decimal("50"), "trans_type": "expense",
            "asset_transaction_purpose": "unclassified",
        }
        transaction = before.get_model("ledger", "Transaction").objects.create(**posting)
        recurring = before.get_model("ledger", "RecurringExpense").objects.create(name="Insurance", **posting)

        after = MigrationExecutor(connection).migrate([self.current]).apps
        actual = {
            row.pk: (row.is_flightplan_equipment, row.uid, row.aircraft_model_id, row.drone_model_id)
            for row in after.get_model("assets", "Asset").objects.filter(business_id=business.pk)
        }
        self.assertEqual(actual, expected)
        self.assertEqual(after.get_model("flightlogs", "FlightLog").objects.get(pk=flight.pk).equipment_id,
                         general_equipment.pk)
        self.assertEqual(after.get_model("ledger", "Transaction").objects.get(pk=transaction.pk).asset_id,
                         general_equipment.pk)
        self.assertEqual(after.get_model("ledger", "RecurringExpense").objects.get(pk=recurring.pk).asset_id,
                         general_equipment.pk)
