from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.signals import m2m_changed
from django.dispatch import receiver

from core.models import Business
from ledger.models import SubCategory


class JobExpensePresentation(models.Model):
    """A row means customized, including an intentionally empty selection."""

    business = models.OneToOneField(Business, on_delete=models.CASCADE, related_name="job_expense_presentation")
    subcategories = models.ManyToManyField(SubCategory, blank=True, related_name="+")


@receiver(m2m_changed, sender=JobExpensePresentation.subcategories.through)
def validate_expense_choices(sender, instance, action, pk_set, using, **kwargs):
    if action != "pre_add":
        return
    valid = SubCategory.objects.using(using).filter(
        pk__in=pk_set, business_id=instance.business_id, category__business_id=instance.business_id,
        category__category_type="expense",
    )
    if valid.count() != len(pk_set):
        raise ValidationError("Select expense subcategories belonging to this business.")
