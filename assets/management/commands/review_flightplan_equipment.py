from django.core.management.base import BaseCommand, CommandError
from django.db.models import Exists, OuterRef

from assets.models import Asset
from core.models import Business
from flightlogs.models import FlightLog


class Command(BaseCommand):
    help = "List equipment excluded from FlightPlan for one business. Makes no changes."

    def add_arguments(self, parser):
        parser.add_argument("--business", required=True, help="Business ID or slug.")

    def handle(self, *args, business, **options):
        selector = str(business).strip()
        lookup = {"pk": selector} if selector.isdecimal() else {"slug": selector}
        tenant = Business.objects.filter(**lookup).first()
        if tenant is None:
            raise CommandError("Business not found.")

        equipment = (
            Asset.objects.filter(business=tenant, is_flightplan_equipment=False)
            .select_related("asset_type")
            .annotate(has_flight_history=Exists(FlightLog.objects.filter(
                business=tenant, equipment_id=OuterRef("pk"),
            )))
            .order_by("-has_flight_history", "asset_type__slug", "pk")
        )
        self.stdout.write(f"Equipment outside FlightPlan for {tenant.slug}")
        count = 0
        for asset in equipment.iterator():
            if asset.has_flight_history:
                reason = "has flight history"
            elif asset.aircraft_model_id or asset.drone_model_id:
                reason = "linked aircraft catalog"
            else:
                reason = "confirm whether used in FlightPlan"
            self.stdout.write(f"{asset.pk}\t{asset.asset_type.slug}\t{asset.name}\t{reason}")
            count += 1
        self.stdout.write(f"Total outside FlightPlan: {count}")
