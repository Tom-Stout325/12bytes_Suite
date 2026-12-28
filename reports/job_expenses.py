from collections import Counter, defaultdict
from decimal import Decimal

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods

from assets.permissions import require_equipment_role
from core.models import Business
from ledger.models import Job, SubCategory
from reports.models import JobExpensePresentation


def expense_choices(business):
    return (
        SubCategory.objects.filter(
            business=business,
            category__business=business,
            category__category_type="expense",
            is_active=True,
        )
        .select_related("category")
        .order_by("category__name", "name", "pk")
    )


class ExpenseChoices(forms.ModelMultipleChoiceField):
    def label_from_instance(self, obj):
        return f"{obj.category.name} · {obj.name}"


class PresentationForm(forms.Form):
    subcategories = ExpenseChoices(
        queryset=SubCategory.objects.none(),
        required=False,
        widget=forms.CheckboxSelectMultiple,
        label="Expense subcategories",
    )

    def __init__(self, *args, business, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["subcategories"].queryset = expense_choices(business)


def customized_amounts(business, expenses):
    preference = JobExpensePresentation.objects.filter(business=business).first()
    if preference is None:
        return None
    selected = set(
        expense_choices(business)
        .filter(pk__in=preference.subcategories.values("pk"))
        .values_list("pk", flat=True)
    )
    amounts = defaultdict(Decimal)
    labels = {}
    for tx in expenses:
        key = tx.subcategory_id if tx.subcategory_id in selected else None
        amounts[key] += tx.effective_amount
        if key is not None:
            labels[key] = (tx.subcategory.name, tx.category.name)
    names = Counter(name for name, category in labels.values())
    rows = [
        (name if names[name] == 1 else f"{category} · {name}", amounts[pk])
        for pk, (name, category) in labels.items()
    ]
    rows.sort(key=lambda row: (-row[1], row[0]))
    rows.append(("All Other Expenses", amounts[None]))
    return rows


@login_required
@require_http_methods(["GET", "POST"])
def customize(request, pk):
    require_equipment_role(request)
    job = get_object_or_404(Job, business=request.business, pk=pk)
    pref = JobExpensePresentation.objects.filter(business=request.business).first()
    initial = {"subcategories": pref.subcategories.values_list("pk", flat=True)} if pref else {}
    form = PresentationForm(
        request.POST if request.method == "POST" else None, business=request.business, initial=initial
    )
    if request.method == "POST":
        reset = request.POST.get("action") == "reset"
        if reset or form.is_valid():
            with transaction.atomic():
                business = Business.objects.select_for_update().get(pk=request.business.pk)
                if reset:
                    JobExpensePresentation.objects.filter(business=business).delete()
                else:
                    pref, _ = JobExpensePresentation.objects.get_or_create(business=business)
                    pref.subcategories.set(form.cleaned_data["subcategories"])
            messages.success(request, "Expense breakdown preferences saved.")
            return redirect("reports:job_profitability", pk=job.pk)
    return render(request, "reports/jobs/customize.html", {"job": job, "form": form})
