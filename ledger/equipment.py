from django.core.exceptions import ValidationError
from django.db import models


class AssetTransactionPurpose(models.TextChoices):
    UNCLASSIFIED = "unclassified", "Unclassified"
    ACQUISITION = "acquisition", "Acquisition"
    OPERATING_EXPENSE = "operating_expense", "Operating Expense"
    MAINTENANCE = "maintenance", "Maintenance"
    REPAIR = "repair", "Repair"
    CAPITAL_IMPROVEMENT = "capital_improvement", "Capital Improvement"
    DISPOSAL = "disposal", "Disposal"


OPERATING_PURPOSES = (
    AssetTransactionPurpose.OPERATING_EXPENSE,
    AssetTransactionPurpose.MAINTENANCE,
    AssetTransactionPurpose.REPAIR,
)
RECURRING_PURPOSES = (AssetTransactionPurpose.UNCLASSIFIED, *OPERATING_PURPOSES)
PURCHASE_POSTINGS = ("expense", "asset")


def validate_asset_purpose(*, has_asset, purpose, posting, recurring=False):
    if not has_asset:
        if purpose:
            raise ValidationError({"asset_transaction_purpose": "Select equipment before assigning a purpose."})
        return

    if purpose == AssetTransactionPurpose.UNCLASSIFIED:
        return
    if purpose in OPERATING_PURPOSES and posting == "expense":
        return
    if not recurring:
        if purpose in (AssetTransactionPurpose.ACQUISITION, AssetTransactionPurpose.CAPITAL_IMPROVEMENT):
            if posting in PURCHASE_POSTINGS:
                return
        if purpose == AssetTransactionPurpose.DISPOSAL and posting == "income":
            return
    raise ValidationError({
        "asset_transaction_purpose": "Select a purpose compatible with this equipment and posting type."
    })
