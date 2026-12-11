from django.core.exceptions import ValidationError
from django.db import transaction

from assets.models import Asset, AssetRoadDetails, normalize_road_identifier
from ledger.equipment import lock_equipment_business
from vehicles.models import Vehicle


@transaction.atomic
def change_vehicle_equipment(*, business, vehicle_id, asset_id=None, new_asset=None, unlink_asset_id=None):
    """Apply an explicit association change using fresh, locked records."""
    lock_equipment_business(business)
    vehicle = Vehicle.objects.select_for_update().filter(business=business, pk=vehicle_id).first()
    if vehicle is None:
        raise ValidationError("This vehicle is no longer available.")

    if unlink_asset_id is not None:
        if vehicle.asset_id != unlink_asset_id:
            raise ValidationError("The equipment association changed. Reload before unlinking.")
        asset = Asset.objects.select_for_update().get(business=business, pk=unlink_asset_id)
        if vehicle.year is not None and not 1 <= vehicle.year <= 9999:
            raise ValidationError("Correct the model year in Vehicles before unlinking.")
        vehicle.asset = None
        vehicle.save(update_fields=["asset"])
        # Retain the last authoritative identification on the now independent equipment.
        asset.model_year = vehicle.year
        asset.save(update_fields=["model_year"])
        if vehicle.plate:
            road, _ = AssetRoadDetails.objects.get_or_create(asset=asset, business=business)
            road.registration_number = vehicle.plate
            road.save(update_fields=["registration_number"])
        return asset

    if vehicle.asset_id:
        raise ValidationError("This vehicle is already associated with equipment.")

    if new_asset is not None:
        asset = new_asset
        asset.business = business
        asset.name = vehicle.label
        asset.manufacturer = vehicle.make
        asset.model = vehicle.model
        asset.depreciation_method = ""
        asset.full_clean()
        asset.save()
    else:
        asset = Asset.objects.select_for_update().filter(business=business, pk=asset_id).first()
        if asset is None:
            raise ValidationError("This equipment is no longer available.")
        if Vehicle.objects.filter(asset=asset).exists():
            raise ValidationError("This equipment is already associated with a vehicle.")
        if asset.depreciation_method == Asset.DepreciationMethod.SECTION_179 or asset.section_179_amount:
            raise ValidationError("This equipment has recorded Section 179 settings. Review its tax treatment before linking.")
        if asset.model_year is not None and asset.model_year != vehicle.year:
            raise ValidationError(
                "Model years differ. Equipment shows %(equipment)s and Vehicles shows %(vehicle)s.",
                params={"equipment": asset.model_year, "vehicle": vehicle.year or "unspecified"},
            )
        road = AssetRoadDetails.objects.filter(asset=asset, business=business).first()
        if road and road.registration_number:
            if road.registration_number != normalize_road_identifier(vehicle.plate):
                raise ValidationError(
                    "Road registration and vehicle plate differ. Equipment shows %(equipment)s and Vehicles shows %(vehicle)s.",
                    params={"equipment": road.registration_number, "vehicle": vehicle.plate or "unspecified"},
                )
            road.registration_number = ""
            road.save(update_fields=["registration_number"])
        if asset.model_year is not None:
            asset.model_year = None
            asset.save(update_fields=["model_year"])

    vehicle.asset = asset
    vehicle.save(update_fields=["asset"])
    return asset
