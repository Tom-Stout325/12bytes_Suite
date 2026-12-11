from django.core.management.base import BaseCommand, CommandError

from core.models import Business
from vehicles.tax_calculation import calculate_vehicle_tax


class Command(BaseCommand):
    help = "List unresolved vehicle tax items for one business and tax year. Read-only."

    def add_arguments(self, parser):
        parser.add_argument("--business-id", type=int, required=True)
        parser.add_argument("--year", type=int, required=True)

    def handle(self, *args, **options):
        year = options["year"]
        if not 1 <= year <= 9998:
            raise CommandError("Choose a valid tax year.")
        try:
            business = Business.objects.get(pk=options["business_id"])
        except Business.DoesNotExist as error:
            raise CommandError("Business not found.") from error
        count = 0
        for result in calculate_vehicle_tax(business=business, year=year):
            for item in result.review:
                self.stdout.write(
                    f"business={business.pk} year={year} vehicle={result.vehicle_id or '-'} "
                    f"posting={item.posting_id or '-'} amount={item.amount if item.amount is not None else '-'} "
                    f"reason={item.code}"
                )
                count += 1
        self.stdout.write(f"Unresolved items: {count}")
