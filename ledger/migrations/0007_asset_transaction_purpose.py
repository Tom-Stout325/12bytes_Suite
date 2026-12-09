from django.db import migrations, models


def set_unclassified_purpose(apps, schema_editor):
    for name in ("Transaction", "RecurringExpense"):
        model = apps.get_model("ledger", name)
        model.objects.using(schema_editor.connection.alias).filter(
            asset__isnull=False, asset_transaction_purpose="",
        ).update(asset_transaction_purpose="unclassified")


class Migration(migrations.Migration):
    dependencies = [("ledger", "0006_alter_job_options")]

    operations = [
        migrations.AddField(
            model_name="recurringexpense",
            name="asset_transaction_purpose",
            field=models.CharField(
                verbose_name="Equipment transaction purpose", max_length=24, blank=True, default="",
                choices=[
                    ("unclassified", "Unclassified"), ("operating_expense", "Operating Expense"),
                    ("maintenance", "Maintenance"), ("repair", "Repair"),
                ],
            ),
        ),
        migrations.AddField(
            model_name="transaction",
            name="asset_transaction_purpose",
            field=models.CharField(
                verbose_name="Equipment transaction purpose", max_length=24, blank=True, default="",
                choices=[
                    ("unclassified", "Unclassified"), ("acquisition", "Acquisition"),
                    ("operating_expense", "Operating Expense"), ("maintenance", "Maintenance"),
                    ("repair", "Repair"), ("capital_improvement", "Capital Improvement"),
                    ("disposal", "Disposal"),
                ],
            ),
        ),
        migrations.RunPython(set_unclassified_purpose, migrations.RunPython.noop),
    ]
