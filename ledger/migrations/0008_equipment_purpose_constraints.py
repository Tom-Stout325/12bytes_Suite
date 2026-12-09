from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("ledger", "0007_asset_transaction_purpose")]

    operations = [
        migrations.AddConstraint(
            model_name="recurringexpense",
            constraint=models.CheckConstraint(
                condition=models.Q(asset__isnull=True, asset_transaction_purpose="")
                | models.Q(asset__isnull=False, asset_transaction_purpose__in=(
                    "unclassified", "operating_expense", "maintenance", "repair",
                )),
                name="ledger_recurring_equipment_purpose",
            ),
        ),
        migrations.AddConstraint(
            model_name="transaction",
            constraint=models.CheckConstraint(
                condition=models.Q(asset__isnull=True, asset_transaction_purpose="")
                | models.Q(asset__isnull=False, asset_transaction_purpose__in=[
                    "unclassified", "acquisition", "operating_expense", "maintenance",
                    "repair", "capital_improvement", "disposal",
                ]),
                name="ledger_transaction_equipment_purpose",
            ),
        ),
    ]
