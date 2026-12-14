# ledger/admin.py
from __future__ import annotations

from django import forms
from django.contrib import admin
from django.db.models import Q, QuerySet

from assets.models import Asset
from assets.permissions import EDIT_ROLES, equipment_role
from core.models import Business, BusinessMembership
from .forms import EquipmentPurposeFormMixin
from .models import Category, Job, Contact, SubCategory, Team, Transaction, RecurringExpense, RecurringExpenseRun


class BusinessAdminMixin(admin.ModelAdmin):
    """Scope objects to the user's business in Django Admin (for non-superusers)."""

    def _user_business(self, request):
        membership = (
            BusinessMembership.objects.filter(user=request.user, is_active=True)
            .select_related("business")
            .first()
        )
        return membership.business if membership else None

    def get_queryset(self, request):
        qs: QuerySet = super().get_queryset(request)
        if request.user.is_superuser:
            return qs
        biz = self._user_business(request)
        return qs.filter(business=biz) if biz else qs.none()

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if not request.user.is_superuser:
            business = self._user_business(request)
            model = db_field.remote_field.model
            if model is Business:
                kwargs["queryset"] = Business.objects.filter(pk=getattr(business, "pk", None))
            elif hasattr(model, "business_id"):
                kwargs["queryset"] = model.objects.filter(business=business)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def save_model(self, request, obj, form, change):
        if not change and getattr(obj, "business_id", None) is None and not request.user.is_superuser:
            biz = self._user_business(request)
            obj.business = biz
        super().save_model(request, obj, form, change)


class LedgerPostingAdmin(BusinessAdminMixin):
    def can_write(self, request):
        return request.user.is_superuser or equipment_role(request) in EDIT_ROLES

    def has_add_permission(self, request):
        return self.can_write(request) and super().has_add_permission(request)

    def has_change_permission(self, request, obj=None):
        return self.can_write(request) and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return self.can_write(request) and super().has_delete_permission(request, obj)


@admin.register(Category)
class CategoryAdmin(LedgerPostingAdmin):
    list_display = ("name", "category_type", "schedule_c_line", "business")
    list_filter = ("category_type", "business")
    search_fields = ("name",)


@admin.register(SubCategory)
class SubCategoryAdmin(LedgerPostingAdmin):
    list_display = ("name", "category", "deduction_rule", "business")
    list_filter = ("deduction_rule", "business")
    search_fields = ("name", "category__name")


@admin.register(Contact)
class ContactAdmin(BusinessAdminMixin):
    list_display = ("display_name", "client_code", "is_vendor", "is_customer", "is_contractor", "business")
    list_filter = ("is_vendor", "is_customer", "is_contractor", "business")
    search_fields = ("display_name", "client_code", "legal_name", "business_name")

    def get_readonly_fields(self, request, obj=None):
        ro = list(super().get_readonly_fields(request, obj=obj))
        if obj and obj.pk:
            ro.append("client_code")
        return ro



@admin.register(Job)
class JobAdmin(BusinessAdminMixin):
    list_display = ("job_number", "label", "job_year", "job_type", "client", "is_active", "business")
    list_filter = ("job_type", "is_active", "business")
    search_fields = ("job_number", "label", "client__display_name")


@admin.register(Team)
class TeamAdmin(BusinessAdminMixin):
    list_display = ("name", "is_active", "sort_order", "business")
    list_filter = ("is_active", "business")
    search_fields = ("name",)


class EquipmentPurposeAdminForm(EquipmentPurposeFormMixin, forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if "asset" in self.fields:
            field = self.fields["asset"]
            field.queryset = field.queryset.filter(Asset.ACTIVE | Q(pk=self.instance.asset_id))


@admin.register(Transaction)
class TransactionAdmin(LedgerPostingAdmin):
    form = EquipmentPurposeAdminForm
    list_display = ("date", "description", "amount", "category", "subcategory", "business")
    list_filter = ("category", "business")
    search_fields = ("description", "notes", "invoice_number")



@admin.register(RecurringExpense)
class RecurringExpenseAdmin(LedgerPostingAdmin):
    form = EquipmentPurposeAdminForm
    list_display = ("name", "amount", "subcategory", "frequency", "next_run_date", "last_run_date", "is_active", "business")
    list_filter = ("frequency", "is_active", "business")
    search_fields = ("name", "description", "notes", "invoice_number")


@admin.register(RecurringExpenseRun)
class RecurringExpenseRunAdmin(BusinessAdminMixin):
    list_display = ("recurring_expense", "run_date", "transaction", "business", "created_at")
    list_filter = ("run_date", "business")
    search_fields = ("recurring_expense__name", "transaction__description")
    readonly_fields = ("created_at",)
