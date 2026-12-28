from vehicles.models import VehicleYear


def locked_posting_year(business, posting, *, vehicle=None):
    associated = getattr(posting.asset, "vehicle", None) if posting.asset_id else None
    ids = {posting.vehicle_id, getattr(associated, "pk", None), getattr(vehicle, "pk", None)} - {None}
    return (
        bool(ids)
        and VehicleYear.objects.filter(
            business=business, vehicle_id__in=ids, year=posting.date.year, is_locked=True
        ).exists()
    )
