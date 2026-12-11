from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from io import BytesIO
from threading import Barrier
from types import SimpleNamespace
from unittest import skipUnless

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.db import IntegrityError, close_old_connections, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.models.deletion import ProtectedError
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from openpyxl import load_workbook

from accounts.models import CompanyProfile
from assets.forms import EquipmentAssetForm
from assets.models import Asset, AssetRoadDetails, AssetType
from assets.vehicle_integration import change_vehicle_equipment
from core.models import Business, BusinessMembership
from ledger.equipment import AssetTransactionPurpose
from ledger.models import Category, Contact, SubCategory, Transaction, VehicleTaxClassification
from ledger.vehicle_tax_choices import VehicleTaxAllocation, VehicleTaxClass
from reports.tax_packet import TaxPacketOptions, build_tax_packet_context
from vehicles.models import Vehicle, VehicleMiles, VehicleYear


class EquipmentIdentificationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.business = Business.objects.create(name="Fleet")
        cls.other = Business.objects.create(name="Foreign fleet")
        cls.asset_type = AssetType.objects.create(business=cls.business, name="Travel trailer")
        cls.asset = Asset.objects.create(
            business=cls.business, name="Trailer", asset_type=cls.asset_type,
            purchase_date=date(2026, 1, 1), purchase_price=8000, faa_registration="FAA-1",
        )
        cls.vehicle = Vehicle.objects.create(
            business=cls.business, label="Tow vehicle", year=1985, plate="ABC-1", vin_last6="999999",
        )
        cls.seller = Contact.objects.create(business=cls.business, display_name="Local seller")
        cls.foreign_seller = Contact.objects.create(business=cls.other, display_name="Foreign seller")
        cls.user = get_user_model().objects.create_user("fleet-user")
        cls.membership = BusinessMembership.objects.create(
            business=cls.business, user=cls.user, role=BusinessMembership.Role.OWNER,
        )
        CompanyProfile.objects.create(business=cls.business, created_by=cls.user, company_name="Fleet")

    def setUp(self):
        self.client.force_login(self.user)

    def data(self, **overrides):
        return {
            "name": self.asset.name, "asset_type": self.asset_type.pk, "purchase_date": "2026-01-01",
            "purchase_price": "8000", "useful_life_years": 5, "depreciation_method": "macrs_5",
            "is_active": "on", **overrides,
        }

    def vehicle_url(self, action):
        return reverse("vehicles:vehicle_equipment", args=[self.vehicle.pk, action])

    def asset_url(self, action="asset_detail"):
        return reverse(f"moneypro_equipment:{action}", args=[self.asset.pk])

    def test_optional_metadata_create_and_edit(self):
        self.assertIsNone(self.asset.business_use_percentage)
        self.assertEqual(self.asset.legal_ownership_type, "")
        self.assertFalse(AssetRoadDetails.objects.exists())
        response = self.client.post(reverse("moneypro_equipment:asset_create"), self.data(
            name="Camper", model_year=1985, legal_ownership_type="personal",
            business_use_percentage="12.50", acquisition_condition="used",
            purchase_contact=self.seller.pk, seller_name="Consignment", warranty_expiration="2027-05-01",
            vin="  old-999999  ", registration_number="  abc-1  ", registration_jurisdiction="  Indiana  ",
        ))
        camper = Asset.objects.get(name="Camper")
        self.assertRedirects(response, reverse("moneypro_equipment:asset_detail", args=[camper.pk]))
        self.assertEqual(camper.business_use_percentage, Decimal("12.50"))
        self.assertEqual(camper.purchase_contact, self.seller)
        self.assertEqual(camper.warranty_expiration, date(2027, 5, 1))
        self.assertEqual(camper.road_details.vin, "OLD-999999")
        self.assertEqual(camper.road_details.registration_number, "ABC-1")
        self.assertEqual(camper.road_details.registration_jurisdiction, "Indiana")
        self.assertEqual(camper.faa_registration, "")
        self.assertIsNone(getattr(camper, "vehicle", None))
        uid = camper.uid
        response = self.client.post(reverse("moneypro_equipment:asset_update", args=[camper.pk]), self.data(
            name="Camper", business_use_percentage="0", vin="older-123", registration_number="new-2",
        ))
        self.assertEqual(response.status_code, 302)
        camper.refresh_from_db()
        self.assertEqual(camper.uid, uid)
        self.assertEqual(camper.business_use_percentage, Decimal("0"))
        self.assertEqual(camper.road_details.registration_number, "NEW-2")
        self.assertEqual(camper.road_details.vin, "OLDER-123")

    def test_business_use_bounds_in_form_model_and_database(self):
        for value in ("", "0", "44.19", "100", "-0.01", "100.01"):
            with self.subTest(value=value):
                valid = value not in ("-0.01", "100.01")
                form = EquipmentAssetForm(self.data(business_use_percentage=value), business=self.business)
                self.assertEqual(form.is_valid(), valid, form.errors)
                self.asset.business_use_percentage = Decimal(value) if value else None
                if valid:
                    self.asset.full_clean()
                    self.asset.save(update_fields=["business_use_percentage"])
                    self.asset.refresh_from_db()
                    self.assertEqual(self.asset.business_use_percentage, Decimal(value) if value else None)
                else:
                    with self.assertRaises(ValidationError):
                        self.asset.full_clean()
                    with transaction.atomic(), self.assertRaises(IntegrityError):
                        Asset.objects.filter(pk=self.asset.pk).update(business_use_percentage=Decimal(value))

    def test_seller_and_road_business_isolation(self):
        response = self.client.post(self.asset_url("asset_update"), self.data(purchase_contact=self.foreign_seller.pk))
        self.assertIn("purchase_contact", response.context["form"].errors)
        self.asset.purchase_contact = self.foreign_seller
        with self.assertRaises(ValidationError):
            self.asset.save()
        with self.assertRaises(ValidationError):
            AssetRoadDetails.objects.create(business=self.other, asset=self.asset, vin="FOREIGN")

    def test_link_conflicts_and_authoritative_values(self):
        for field, value, error in (
            ("model_year", 2001, "Model years differ"),
            ("model_year", None, "Road registration and vehicle plate differ"),
        ):
            Asset.objects.filter(pk=self.asset.pk).update(**{field: value})
            AssetRoadDetails.objects.update_or_create(
                business=self.business, asset=self.asset, defaults={"registration_number": "OTHER"},
            )
            self.assertContains(self.client.post(self.vehicle_url("link"), {"asset": self.asset.pk}), error)
        road = AssetRoadDetails.objects.get(asset=self.asset)
        road.registration_number = "abc-1"
        road.vin = "legacy-123456"
        road.save()
        self.assertContains(self.client.post(self.vehicle_url("link"), {"asset": self.asset.pk}), "must match the VIN")
        road.vin = "legacy-999999"
        road.save()
        Asset.objects.filter(pk=self.asset.pk).update(model_year=1985)
        self.assertRedirects(self.client.post(self.vehicle_url("link"), {"asset": self.asset.pk}), self.asset_url())
        self.vehicle.refresh_from_db()
        self.asset.refresh_from_db()
        road.refresh_from_db()
        self.assertEqual(self.vehicle.asset, self.asset)
        self.assertIsNone(self.asset.model_year)
        self.assertEqual(road.registration_number, "")
        self.assertEqual(self.asset.faa_registration, "FAA-1")
        detail = self.client.get(self.asset_url())
        self.assertContains(detail, "1985")
        self.assertContains(detail, "ABC-1")
        self.assertContains(detail, "LEGACY-999999")
        edit = self.client.get(self.asset_url("asset_update"))
        self.assertNotIn("model_year", edit.context["form"].fields)
        self.assertNotIn("registration_number", edit.context["form"].fields)
        self.assertNotIn("section_179_amount", edit.context["form"].fields)
        self.assertIn("vin", self.client.post(
            self.asset_url("asset_update"), self.data(vin="CONFLICT", model_year=2000, registration_number="IGNORE"),
        ).context["form"].errors)
        self.assertIn("vin_last6", self.client.post(
            reverse("vehicles:vehicle_edit", args=[self.vehicle.pk]),
            {"label": self.vehicle.label, "vin_last6": "123456", "sort_order": 0},
        ).context["form"].errors)
        with self.assertRaises(ProtectedError):
            self.asset.delete()
        with self.assertRaises(ProtectedError), transaction.atomic():
            Vehicle.objects.filter(pk=self.vehicle.pk).delete()
        self.assertContains(self.client.post(self.vehicle_url("unlink"), {"asset_id": self.asset.pk + 10, "confirm": "on"}), "association changed")
        self.assertEqual(self.client.post(self.vehicle_url("unlink"), {"asset_id": self.asset.pk, "confirm": "on"}).status_code, 302)
        self.vehicle.refresh_from_db()
        self.asset.refresh_from_db()
        self.assertIsNone(self.vehicle.asset_id)
        self.assertEqual(self.asset.model_year, 1985)
        self.assertEqual(self.asset.road_details.registration_number, "ABC-1")

    def test_link_rejects_cross_business_and_duplicate_links(self):
        outsider_type = AssetType.objects.create(business=self.other, name="Road")
        foreign = Asset.objects.create(
            business=self.other, name="Foreign", asset_type=outsider_type, purchase_date=date(2026, 1, 1),
        )
        self.assertIn("asset", self.client.post(self.vehicle_url("link"), {"asset": foreign.pk}).context["form"].errors)
        self.vehicle.asset = foreign
        with self.assertRaises(ValidationError):
            self.vehicle.save()
        self.client.post(self.vehicle_url("link"), {"asset": self.asset.pk})
        second = Vehicle.objects.create(business=self.business, label="Other vehicle")
        with self.assertRaisesMessage(ValidationError, "already associated"):
            change_vehicle_equipment(business=self.business, vehicle_id=second.pk, asset_id=self.asset.pk)
        with transaction.atomic(), self.assertRaises(IntegrityError):
            Vehicle.objects.filter(pk=second.pk).update(asset=self.asset)

    def test_register_for_owner_admin_and_member(self):
        for role in (BusinessMembership.Role.OWNER, BusinessMembership.Role.ADMIN, BusinessMembership.Role.MEMBER):
            with self.subTest(role=role):
                self.membership.role = role
                self.membership.save()
                vehicle = Vehicle.objects.create(business=self.business, label=role, year=2001)
                response = self.client.post(reverse("vehicles:vehicle_equipment", args=[vehicle.pk, "register"]), {
                    "asset_type": self.asset_type.pk, "purchase_date": "2026-01-01", "purchase_price": "100",
                })
                self.assertEqual(response.status_code, 302)
                vehicle.refresh_from_db()
                self.assertEqual(vehicle.asset.depreciation_method, "")
                self.assertFalse(vehicle.asset.is_flightplan_equipment)
                self.assertContains(self.client.get(response.url + "?tab=depreciation"), "No annual record")
                self.assertEqual(self.client.post(
                    reverse("moneypro_equipment:asset_update", args=[vehicle.asset_id]),
                    self.data(section_179_amount="500", depreciation_method="section_179"),
                ).status_code, 302)
                vehicle.asset.refresh_from_db()
                self.assertEqual(vehicle.asset.depreciation_method, "")
                self.assertIsNone(vehicle.asset.section_179_amount)
        self.assertEqual(Vehicle.objects.count(), 4)
        self.assertFalse(Transaction.objects.exists())

    def test_viewer_cannot_write_equipment(self):
        self.membership.role = BusinessMembership.Role.VIEWER
        self.membership.save()
        self.assertContains(self.client.get(self.asset_url()), "Equipment identification")
        for url, payload in (
            (self.asset_url(), {"action": "archive"}),
            (self.asset_url("asset_update"), self.data()),
            (self.asset_url("asset_delete"), {}),
            (self.asset_url("link_purchase"), {}),
            (self.vehicle_url("link"), {"asset": self.asset.pk}),
            (self.vehicle_url("register"), {}),
            (self.vehicle_url("unlink"), {}),
            (reverse("moneypro_equipment:asset_create"), self.data()),
            (reverse("moneypro_equipment:asset_type_create"), {"name": "New"}),
            (reverse("ledger:transaction_create"), {"equipment_mode": "new"}),
        ):
            with self.subTest(url=url):
                self.assertEqual(self.client.post(url, payload).status_code, 403)

    def test_admin_is_scoped_and_viewer_is_read_only(self):
        self.user.is_staff = True
        self.user.user_permissions.add(*Permission.objects.filter(
            content_type__app_label="assets", codename__in=["view_asset", "change_asset"],
        ))
        self.user.save(update_fields=["is_staff"])
        foreign_type = AssetType.objects.create(business=self.other, name="Foreign equipment")
        foreign_asset = Asset.objects.create(
            business=self.other, asset_type=foreign_type, name="Foreign trailer", purchase_date=date(2026, 1, 1),
        )
        own_url = reverse("admin:assets_asset_change", args=[self.asset.pk])
        foreign_url = reverse("admin:assets_asset_change", args=[foreign_asset.pk])
        self.assertNotContains(self.client.get(own_url), self.foreign_seller.display_name)
        self.assertRedirects(self.client.get(foreign_url), reverse("admin:index"))
        self.membership.role = BusinessMembership.Role.VIEWER
        self.membership.save()
        self.assertEqual(self.client.post(own_url, self.data()).status_code, 403)

    def test_csv_and_authorized_workbook(self):
        AssetRoadDetails.objects.create(business=self.business, asset=self.asset, vin="=PRIVATE-999999")
        self.client.post(self.vehicle_url("link"), {"asset": self.asset.pk})
        for name in ("assets_csv", "vehicles_csv"):
            self.assertNotContains(self.client.get(reverse(f"exports:{name}")), "PRIVATE-999999")
        csv_url = reverse("dashboard:business_backup_table_csv", args=["assets-assetroaddetails"])
        self.assertNotContains(self.client.get(csv_url), "PRIVATE-999999")
        url = reverse("dashboard:business_backup_all_xlsx")
        download = self.client.get(url)
        self.assertEqual(download.status_code, 200)
        workbook = load_workbook(BytesIO(download.content), read_only=True)
        road_sheet = workbook["AssetRoadDetails"]
        self.assertIn("asset_id", next(road_sheet.values))
        self.assertTrue(any(cell.value == "=PRIVATE-999999" and cell.data_type == "s" for cell in road_sheet[2]))
        vehicle_sheet = list(workbook["Vehicle"].values)
        self.assertEqual(vehicle_sheet[1][vehicle_sheet[0].index("asset_id")], str(self.asset.pk))
        self.assertNotContains(self.client.get(reverse("moneypro_equipment:asset_list"), {"q": "PRIVATE-999999"}), "Trailer")
        self.membership.role = BusinessMembership.Role.VIEWER
        self.membership.save()
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_link_preserves_existing_tax_and_financial_calculations(self):
        subcategory = SubCategory.objects.create(
            business=self.business, name="Repairs", requires_vehicle=True,
            category=Category.objects.create(business=self.business, name="Vehicle expenses", category_type="expense", schedule_c_line="repairs"),
        )
        for year, method in ((2025, "standard_mileage"), (2026, "actual_expenses")):
            VehicleYear.objects.create(
                business=self.business, vehicle=self.vehicle, year=year, deduction_method=method,
                odometer_start=100 * (year - 2025), odometer_end=100 * (year - 2024),
                standard_mileage_rate=Decimal("0.70"), deduction_method_confirmed=True,
            )
            VehicleMiles.objects.create(
                business=self.business, vehicle=self.vehicle, date=date(year, 2, 1),
                begin=100 * (year - 2025), end=100 * (year - 2025) + 50,
            )
            posting = Transaction.objects.create(
                business=self.business, asset=self.asset, vehicle=self.vehicle, subcategory=subcategory,
                date=date(year, 2, 1), description="Dual-linked repair", amount=100,
                asset_transaction_purpose=AssetTransactionPurpose.REPAIR,
            )
            VehicleTaxClassification.objects.create(
                business=self.business, posting=posting, actor=self.user, reason="Verified operating repair",
                classification=VehicleTaxClass.OPERATING, allocation=VehicleTaxAllocation.ANNUAL,
            )

        def snapshot(year):
            packet = build_tax_packet_context(SimpleNamespace(business=self.business), year=year, options=TaxPacketOptions())
            return (
                packet["vehicle_summary"]["total_standard_deduction"],
                packet["vehicle_summary"]["total_actual_expenses"],
                packet["vehicle_summary"]["total_selected_deduction"],
                packet["section_179"]["total_section_179"],
                packet["schedule_total"], packet["pl"].net_profit,
                packet["estimated_taxable_business_income"],
            )

        before = [snapshot(year) for year in (2025, 2026)]
        self.assertEqual(before, [(35, 100, 35, 0, 35, -100, -35), (0, 100, 50, 0, 50, -100, -50)])
        transactions = list(Transaction.objects.values().order_by("pk"))
        method = self.asset.depreciation_method
        self.assertRedirects(self.client.post(self.vehicle_url("link"), {"asset": self.asset.pk}), self.asset_url())
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.depreciation_method, method)
        self.assertEqual(before, [snapshot(year) for year in (2025, 2026)])
        self.assertEqual(transactions, list(Transaction.objects.values().order_by("pk")))

    def test_existing_section_179_requires_review(self):
        Asset.objects.filter(pk=self.asset.pk).update(section_179_amount=Decimal("750"))
        self.assertContains(
            self.client.post(self.vehicle_url("link"), {"asset": self.asset.pk}), "Review its tax treatment",
        )
        self.vehicle.refresh_from_db()
        self.assertIsNone(self.vehicle.asset_id)


class EquipmentIdentificationMigrationTests(TransactionTestCase):
    def test_existing_asset_and_vehicle_keep_identity_and_blank_metadata(self):
        old = [("assets", "0008_asset_flightplan_visibility"),
               ("vehicles", "0005_rename_vehicles_ve_busines_loanpd_idx_vehicles_ve_busines_ad11d0_idx")]
        executor = MigrationExecutor(connection)
        newest = executor.loader.graph.leaf_nodes()
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(newest))
        executor.migrate(old)
        before = MigrationExecutor(connection).loader.project_state(old).apps
        business = before.get_model("core", "Business").objects.create(name="Legacy Equipment")
        asset_type = before.get_model("assets", "AssetType").objects.create(business=business, name="Aircraft")
        asset = before.get_model("assets", "Asset").objects.create(
            business=business, asset_type=asset_type, name="Legacy", purchase_date=date(2026, 1, 1),
            serial_number="old-serial", faa_registration="FAATEST", is_flightplan_equipment=True,
        )
        vehicle = before.get_model("vehicles", "Vehicle").objects.create(business=business, label="Legacy truck", year=2002)
        MigrationExecutor(connection).migrate(newest)
        restored = Asset.objects.get(pk=asset.pk)
        self.assertEqual((restored.uid, restored.serial_number, restored.faa_registration), (asset.uid, "old-serial", "FAATEST"))
        self.assertTrue(restored.is_flightplan_equipment)
        self.assertIsNone(restored.business_use_percentage)
        self.assertIsNone(restored.purchase_contact_id)
        self.assertIsNone(restored.model_year)
        self.assertFalse(AssetRoadDetails.objects.exists())
        self.assertIsNone(Vehicle.objects.get(pk=vehicle.pk).asset_id)


@skipUnless(connection.vendor == "postgresql", "Requires PostgreSQL row locking")
class VehicleEquipmentConcurrencyTests(TransactionTestCase):
    def test_competing_links_to_one_asset(self):
        business = Business.objects.create(name="Race")
        asset_type = AssetType.objects.create(business=business, name="Camper")
        asset = Asset.objects.create(business=business, asset_type=asset_type, name="Camper", purchase_date=date(2026, 1, 1))
        vehicles = [Vehicle.objects.create(business=business, label=name) for name in ("First", "Second")]
        ready = Barrier(2)

        def link(vehicle):
            close_old_connections()
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET lock_timeout = '5s'")
                ready.wait(timeout=5)
                change_vehicle_equipment(business=business, vehicle_id=vehicle.pk, asset_id=asset.pk)
            except ValidationError as error:
                return error.messages[0]
            finally:
                connection.close()
            return "linked"

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(link, vehicles))
        self.assertCountEqual(results, ["linked", "This equipment is already associated with a vehicle."])
        self.assertEqual(Vehicle.objects.filter(asset=asset).count(), 1)
