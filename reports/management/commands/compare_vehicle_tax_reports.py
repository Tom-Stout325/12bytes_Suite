import json

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.core.serializers.json import DjangoJSONEncoder

from core.models import Business
from reports.tax_comparison import compare_vehicle_tax_reports


class Command(BaseCommand):
    help = "Compare legacy and corrected tax reports for one development business and year without writing data."

    def add_arguments(self, parser):
        parser.add_argument("--business-id", type=int, required=True)
        parser.add_argument("--year", type=int, required=True)
        parser.add_argument("--development-data", action="store_true", required=True)

    def handle(self, *args, **options):
        if not options["development_data"] or not settings.DEBUG or settings.SETTINGS_MODULE != "project.settings.dev":
            raise CommandError("Use this command only with development settings and authorized development data.")
        if not 1 <= options["year"] <= 9998:
            raise CommandError("Choose a valid tax year.")
        business = Business.objects.filter(pk=options["business_id"]).first()
        if business is None:
            raise CommandError("Business not found.")
        self.stdout.write(json.dumps(
            compare_vehicle_tax_reports(business=business, year=options["year"]),
            cls=DjangoJSONEncoder, indent=2,
        ))
