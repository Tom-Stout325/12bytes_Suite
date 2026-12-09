from django.core.exceptions import ValidationError
from django.db import connection, models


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


def lock_equipment_business(business):
    """Serialize equipment financial writes before taking any existing row locks.

    Web mutations enter an atomic block, acquire this business gate, then lock
    the ledger row before the equipment row when both are needed. New purchases
    lock their subcategory and only then insert the equipment and ledger rows.
    Reads and recurring expense processing do not take this gate.
    """
    from core.models import Business

    # PostgreSQL's weaker lock still serializes writers using this gate and
    # permits unrelated foreign-key checks on the business row.
    Business.objects.select_for_update(
        no_key=connection.features.has_select_for_no_key_update,
    ).only("pk").get(pk=business.pk)


def purchase_eligible(*, posting, amount, is_refund):
    return posting in PURCHASE_POSTINGS and amount is not None and amount > 0 and not is_refund


def posting_from_subcategory(subcategory):
    if subcategory.effective_schedule_c_line() == "returns_allowances":
        return "income"
    return (subcategory.account_type or "expense").lower()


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
