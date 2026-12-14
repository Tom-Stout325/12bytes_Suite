from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from assets.models import Asset
from core.models import Business
from ledger.equipment import lock_equipment_business


class Command(BaseCommand):
    help = "Report disposed equipment still marked active. Use --apply to deactivate it."

    def add_arguments(self, parser):
        parser.add_argument("--business", required=True, help="Business ID or slug")
        parser.add_argument("--apply", action="store_true")

    @transaction.atomic
    def handle(self, *args, business, apply, **options):
        selector = str(business).strip()
        lookup = {"pk": selector} if selector.isdecimal() else {"slug": selector}
        tenant = Business.objects.filter(**lookup).first() if selector else None
        if tenant is None:
            raise CommandError("Business not found.")
        if apply:
            lock_equipment_business(tenant)
        candidates = Asset.objects.filter(Asset.DISPOSED, business=tenant, is_active=True)
        rows = candidates.order_by("pk").only("name", "disposed_date", "is_active")
        if apply:
            rows = rows.select_for_update()
        self.stdout.write(f"{'Apply' if apply else 'Dry run'} for {tenant.slug}")
        ids = []
        for asset in rows:
            ids.append(asset.pk)
            self.stdout.write(f"{asset.pk}\t{asset.name}\t{asset.disposed_date}\tis_active={asset.is_active}")
        self.stdout.write(f"Affected records: {len(ids)}")
        if apply:
            changed = candidates.filter(pk__in=ids).update(is_active=False)
            self.stdout.write(f"Deactivated: {changed}")
