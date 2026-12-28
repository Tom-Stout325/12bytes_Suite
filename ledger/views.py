from __future__ import annotations

from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.db import transaction as db_transaction
from django.db.models import Prefetch, Q
from django.db.models.deletion import ProtectedError
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse, reverse_lazy

from django.views.generic import (
        CreateView, 
        DeleteView, 
        DetailView,
        ListView, 
        UpdateView,
    )

from reports.job_financials import job_figures
from .job_navigation import bind_job, job_parameter, job_url
from django.utils import timezone
from .forms import (
        AIRSPACE_CHOICES,
        ContactForm, 
        SubCategoryForm, 
        TransactionForm, 
        RecurringExpenseForm,
        TeamForm,
        JobForm,
        JobSpecialRequestFormSet,
    )


from assets.models import Asset
from assets.permissions import EDIT_ROLES, MANAGEMENT_ROLES, equipment_role, require_equipment_role

from .equipment import AssetTransactionPurpose, lock_equipment_business

from .models import (
    Contact,
    SubCategory,
    Transaction,
    RecurringExpense,
    Team,
    Category,
    Job,
    JobSpecialRequest,
)
from .services import PurchaseAlreadySaved, completed_equipment_purchase, save_transaction_with_optional_asset
from documents.forms import JobDocumentFormSet
from documents.models import JobDocument


class LedgerPostingWriteMixin:
    def dispatch(self, request, *args, **kwargs):
        require_equipment_role(request, EDIT_ROLES)
        return super().dispatch(request, *args, **kwargs)


class TransactionListView(LoginRequiredMixin, ListView):
    model = Transaction
    template_name = "ledger/transactions/transaction_list.html"
    context_object_name = "transactions"
    paginate_by = 25

    @staticmethod
    def _normalize_year(value: str) -> str:
        value = (value or "").strip()
        if not value.isdigit():
            return ""
        year = int(value)
        if not 1 <= year <= 9999:
            return ""
        return str(year)

    def _filter_values(self) -> dict[str, str]:
        return {
            "q": (self.request.GET.get("q") or "").strip(),
            "type": (self.request.GET.get("type") or "").strip(),
            "category": (self.request.GET.get("category") or "").strip(),
            "subcategory": (self.request.GET.get("subcategory") or "").strip(),
            "year": self._normalize_year(self.request.GET.get("year") or ""),
            "invoice_number": (self.request.GET.get("invoice_number") or "").strip(),
        }

    def get_queryset(self):
        qs = (
            Transaction.objects.filter(business=self.request.business)
            .select_related("category", "subcategory", "team", "contact", "job", "vehicle")
            .order_by("-date", "-id")
        )

        filters = self._filter_values()
        q = filters["q"]
        ttype = filters["type"]  # income|expense
        cat = filters["category"]
        subcat = filters["subcategory"]

        scope = job_parameter(self.request, "job")
        if scope:
            qs = qs.filter(job=scope)
        if q:
            qs = qs.filter(
                Q(description__icontains=q)
                | Q(notes__icontains=q)
                | Q(subcategory__name__icontains=q)
                | Q(category__name__icontains=q)

                | Q(team__name__icontains=q)
            )

        if ttype in ("income", "expense"):
            qs = qs.filter(trans_type=ttype)

        if filters["year"]:
            qs = qs.filter(date__year=int(filters["year"]))

        if filters["invoice_number"]:
            qs = qs.filter(invoice_number__icontains=filters["invoice_number"])

        if cat:
            try:
                cat_id = int(cat)
            except ValueError:
                cat_id = None
            if cat_id:
                qs = qs.filter(category_id=cat_id)

        if subcat:
            try:
                subcat_id = int(subcat)
            except ValueError:
                subcat_id = None
            if subcat_id:
                qs = qs.filter(subcategory_id=subcat_id)

        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)

        # current filters
        ctx.update(self._filter_values())

        # dropdown options
        ctx["categories"] = Category.objects.filter(business=self.request.business, is_active=True).order_by("name")
        ctx["subcategories"] = SubCategory.objects.filter(business=self.request.business, is_active=True).order_by("name")
        ctx["years"] = [
            value.year
            for value in Transaction.objects.filter(business=self.request.business)
            .dates("date", "year", order="DESC")
        ]

        # for pagination links (preserve filters/search)
        params = self.request.GET.copy()
        params.pop("page", None)
        ctx["qs"] = params.urlencode()

        return ctx


class TransactionCreateView(LoginRequiredMixin, LedgerPostingWriteMixin, CreateView):
    model = Transaction
    form_class = TransactionForm
    template_name = "ledger/transactions/transaction_form.html"
    success_url = reverse_lazy("ledger:transaction_list")

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["business"] = self.request.business
        kwargs["user"] = self.request.user
        return kwargs

    def get_initial(self):
        initial = super().get_initial()
        self.origin = job_parameter(self.request, "from_job", current=True)
        if self.origin:
            initial.update(job=self.origin.pk, contact=self.origin.client_id, date=timezone.localdate())
        asset_id = self.request.GET.get("asset")
        if asset_id is not None:
            try:
                asset_id = int(asset_id)
            except ValueError:
                asset_id = None
            self.preselected_asset = get_object_or_404(
                Asset.objects.filter(Asset.ACTIVE), pk=asset_id, business=self.request.business,
            )
            initial["asset"] = self.preselected_asset.pk
            initial["asset_transaction_purpose"] = AssetTransactionPurpose.UNCLASSIFIED
        return initial

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        if getattr(self, "preselected_asset", None):
            ctx["cancel_url"] = reverse(
                "moneypro_equipment:asset_detail", args=[self.preselected_asset.pk],
            )
        if self.origin:
            ctx["cancel_url"] = job_url(self.origin)
        return ctx

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        bind_job(form, self.origin)
        return form

    def get_success_url(self):
        return job_url(self.origin) if self.origin else super().get_success_url()

    def purchase_replay(self):
        if self.request.POST.get("equipment_mode") != "new":
            return None
        uid = self.form_class.purchase_uuid(
            self.request.POST.get("purchase_token", ""), business=self.request.business, user=self.request.user,
        )
        if uid:
            return completed_equipment_purchase(business=self.request.business, submission_id=uid)
        return None

    def purchase_redirect(self, submission):
        original = submission.transaction
        if original is not None and original.business_id == self.request.business.pk:
            if original.asset_id is None:
                messages.info(self.request, "This purchase was already saved. It no longer has linked equipment.")
            else:
                messages.info(self.request, "This purchase was already saved.")
            return redirect("ledger:transaction_detail", pk=original.pk)
        messages.info(self.request, "This purchase was already saved. Its original transaction is no longer available.")
        return redirect("ledger:transaction_list")

    @db_transaction.atomic
    def post(self, request, *args, **kwargs):
        if request.POST.get("equipment_mode") == "new" or request.POST.get("asset"):
            require_equipment_role(request)
        if submission := self.purchase_replay():
            return self.purchase_redirect(submission)
        return super().post(request, *args, **kwargs)

    def form_invalid(self, form):
        if submission := self.purchase_replay():
            return self.purchase_redirect(submission)
        return super().form_invalid(form)

    def form_valid(self, form):
        try:
            self.object = save_transaction_with_optional_asset(form=form, business=self.request.business)
        except PurchaseAlreadySaved as replay:
            return self.purchase_redirect(replay.submission)
        except ValidationError as error:
            form.add_error(None, ValidationError(error.messages))
            return self.form_invalid(form)
        except IntegrityError:
            form.add_error(None, "The purchase could not be saved. Review the equipment details and try again.")
            return self.form_invalid(form)
        if getattr(self, "preselected_asset", None) and self.object.asset_id == self.preselected_asset.pk:
            return redirect(
                reverse(
                    "moneypro_equipment:asset_detail", args=[self.object.asset_id],
                    query={"year": self.object.date.year},
                )
            )
        return redirect(self.get_success_url())


class TransactionUpdateView(LoginRequiredMixin, LedgerPostingWriteMixin, UpdateView):
    model = Transaction
    form_class = TransactionForm
    template_name = "ledger/transactions/transaction_form.html"
    success_url = reverse_lazy("ledger:transaction_list")

    @db_transaction.atomic
    def post(self, request, *args, **kwargs):
        lock_equipment_business(request.business)
        return super().post(request, *args, **kwargs)

    def get_success_url(self):
        origin = job_parameter(self.request, "report_job")
        if origin:
            return reverse("reports:job_profitability", args=[origin.pk])
        if self.request.GET.get("from_review") == "1":
            query = self.request.GET.copy()
            del query["from_review"]
            return reverse("moneypro_equipment:classification_review", query=query)
        return super().get_success_url()

    def get_context_data(self, **kwargs):
        return super().get_context_data(cancel_url=self.get_success_url(), **kwargs)

    def get_queryset(self):
        transactions = Transaction.objects.filter(business=self.request.business)
        return transactions.select_for_update() if self.request.method in {"POST", "PUT"} else transactions

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["business"] = self.request.business
        kwargs["user"] = self.request.user
        return kwargs

    def form_valid(self, form):
        job_parameter(self.request, "report_job")
        if {"transport_type", "vehicle", "asset", "date", "subcategory"}.intersection(form.changed_data):
            from ledger.tax_locks import locked_posting_year

            previous = self.get_queryset().get(pk=self.object.pk)
            if any(locked_posting_year(self.request.business, tx) for tx in (previous, form.instance)):
                form.add_error(None, "The vehicle tax year is locked.")
                return self.form_invalid(form)
        if {"asset", "asset_transaction_purpose"}.intersection(form.changed_data):
            require_equipment_role(self.request)
        try:
            self.object = save_transaction_with_optional_asset(form=form, business=self.request.business)
        except ValidationError as error:
            form.add_error(None, ValidationError(error.messages))
            return self.form_invalid(form)
        return redirect(self.get_success_url())


class TransactionDetailView(LoginRequiredMixin, DetailView):
    model = Transaction
    template_name = "ledger/transactions/transaction_detail.html"
    context_object_name = "transaction"

    def get_queryset(self):
        return (
            Transaction.objects.filter(business=self.request.business)
            .select_related("category", "subcategory", "team", "contact", "job", "vehicle", "asset")
        )

    def get_context_data(self, **kwargs):
        from vehicles.tax_calculation import posting_tax_summary

        context = super().get_context_data(**kwargs)
        context["can_review_vehicle_tax"] = equipment_role(self.request) in MANAGEMENT_ROLES
        context["vehicle_tax_summary"] = posting_tax_summary(self.object)
        return context


class TransactionDeleteView(LoginRequiredMixin, LedgerPostingWriteMixin, DeleteView):
    model = Transaction
    template_name = "ledger/transactions/transaction_confirm_delete.html"
    success_url = reverse_lazy("ledger:transaction_list")

    @db_transaction.atomic
    def post(self, request, *args, **kwargs):
        lock_equipment_business(request.business)
        try:
            with db_transaction.atomic():
                return super().post(request, *args, **kwargs)
        except ProtectedError:
            messages.error(request, "This transaction is linked to protected records, including any reporting decisions.")
            return redirect("ledger:transaction_detail", pk=kwargs["pk"])

    @db_transaction.atomic
    def delete(self, request, *args, **kwargs):
        lock_equipment_business(request.business)
        try:
            with db_transaction.atomic():
                return super().delete(request, *args, **kwargs)
        except ProtectedError:
            messages.error(request, "This transaction is linked to protected records, including any reporting decisions.")
            return redirect("ledger:transaction_detail", pk=kwargs["pk"])

    def get_queryset(self):
        transactions = Transaction.objects.filter(business=self.request.business)
        return transactions.select_for_update() if self.request.method in {"POST", "DELETE"} else transactions


class RecurringExpenseListView(LoginRequiredMixin, ListView):
    model = RecurringExpense
    template_name = "ledger/recurring_expenses/recurring_expense_list.html"
    context_object_name = "recurring_expenses"
    paginate_by = 25

    def get_queryset(self):
        qs = (
            RecurringExpense.objects.filter(business=self.request.business)
            .select_related("category", "subcategory", "team", "contact", "job", "vehicle")
            .order_by("next_run_date", "name")
        )
        q = (self.request.GET.get("q") or "").strip()
        status = (self.request.GET.get("status") or "").strip()
        if q:
            qs = qs.filter(
                Q(name__icontains=q)
                | Q(description__icontains=q)
                | Q(notes__icontains=q)
                | Q(subcategory__name__icontains=q)
                | Q(category__name__icontains=q)
                | Q(team__name__icontains=q)
            )
        if status == "active":
            qs = qs.filter(is_active=True)
        elif status == "inactive":
            qs = qs.filter(is_active=False)
        elif status == "due":
            from django.utils import timezone
            qs = qs.filter(is_active=True, next_run_date__lte=timezone.localdate())
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["q"] = (self.request.GET.get("q") or "").strip()
        ctx["status"] = (self.request.GET.get("status") or "").strip()

        from django.utils import timezone
        today = timezone.localdate()
        ctx["process_month"] = today.month
        ctx["process_year"] = today.year
        ctx["process_month_choices"] = [
            (1, "January"),
            (2, "February"),
            (3, "March"),
            (4, "April"),
            (5, "May"),
            (6, "June"),
            (7, "July"),
            (8, "August"),
            (9, "September"),
            (10, "October"),
            (11, "November"),
            (12, "December"),
        ]
        ctx["process_year_choices"] = range(today.year - 5, today.year + 2)

        params = self.request.GET.copy()
        params.pop("page", None)
        ctx["qs"] = params.urlencode()
        return ctx


class RecurringExpenseCreateView(LoginRequiredMixin, LedgerPostingWriteMixin, CreateView):
    model = RecurringExpense
    form_class = RecurringExpenseForm
    template_name = "ledger/recurring_expenses/recurring_expense_form.html"
    success_url = reverse_lazy("ledger:recurring_expense_list")

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["business"] = self.request.business
        return kwargs

    def form_valid(self, form):
        form.instance.business = self.request.business
        return super().form_valid(form)


class RecurringExpenseUpdateView(LoginRequiredMixin, LedgerPostingWriteMixin, UpdateView):
    model = RecurringExpense
    form_class = RecurringExpenseForm
    template_name = "ledger/recurring_expenses/recurring_expense_form.html"
    success_url = reverse_lazy("ledger:recurring_expense_list")

    def get_queryset(self):
        return RecurringExpense.objects.filter(business=self.request.business)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["business"] = self.request.business
        return kwargs

    def form_valid(self, form):
        form.instance.business = self.request.business
        return super().form_valid(form)


class RecurringExpenseDeleteView(LoginRequiredMixin, LedgerPostingWriteMixin, DeleteView):
    model = RecurringExpense
    template_name = "ledger/recurring_expenses/recurring_expense_confirm_delete.html"
    success_url = reverse_lazy("ledger:recurring_expense_list")

    def get_queryset(self):
        return RecurringExpense.objects.filter(business=self.request.business)


@login_required
def process_recurring_expenses(request):
    if request.method != "POST":
        return redirect("ledger:recurring_expense_list")

    require_equipment_role(request, EDIT_ROLES)
    from datetime import date
    from django.utils import timezone

    today = timezone.localdate()
    try:
        selected_month = int(request.POST.get("process_month") or today.month)
        selected_year = int(request.POST.get("process_year") or today.year)
        as_of = date(selected_year, selected_month, 1)
    except (TypeError, ValueError):
        messages.error(request, "Select a valid month and year to process recurring expenses.")
        return redirect("ledger:recurring_expense_list")

    if selected_year < today.year - 10 or selected_year > today.year + 2:
        messages.error(request, "Select a year within the available processing range.")
        return redirect("ledger:recurring_expense_list")

    recurring_expenses = (
        RecurringExpense.objects.filter(
            business=request.business,
            is_active=True,
        )
        .order_by("name")
    )

    created = 0
    skipped = 0
    errors = []
    with db_transaction.atomic():
        for expense in recurring_expenses.select_for_update():
            try:
                did_create, tx, reason = expense.process(as_of=as_of)
                if did_create:
                    created += 1
                else:
                    skipped += 1
            except Exception as exc:
                skipped += 1
                errors.append(f"{expense.name}: {exc}")

    month_label = as_of.strftime("%B %Y")
    if created:
        messages.success(
            request,
            f"Processed {created} recurring expense{'s' if created != 1 else ''} for {month_label} into transactions."
        )
    if skipped and not errors:
        messages.info(
            request,
            f"Skipped {skipped} recurring expense{'s' if skipped != 1 else ''}; duplicates are blocked for {month_label}."
        )
    if errors:
        messages.warning(request, "Some recurring expenses were skipped: " + " | ".join(errors[:5]))
    if not created and not skipped:
        messages.info(request, "No active recurring expenses were available to process.")

    return redirect("ledger:recurring_expense_list")


# <----------------------------------    P A Y E E   V I E W S          ------------------------------>


class ContactListView(LoginRequiredMixin, ListView):
    model = Contact
    template_name = "ledger/contacts/contact_list.html"
    context_object_name = "contacts"
    paginate_by = 25

    def get_queryset(self):
        qs = Contact.objects.filter(business=self.request.business).order_by("display_name")
        q = (self.request.GET.get("q") or "").strip()
        role = (self.request.GET.get("role") or "").strip()

        if q:
            qs = qs.filter(
                Q(display_name__icontains=q)
                | Q(legal_name__icontains=q)
                | Q(business_name__icontains=q)
                | Q(email__icontains=q)
            )

        if role == "vendor":
            qs = qs.filter(is_vendor=True)
        elif role == "customer":
            qs = qs.filter(is_customer=True)
        elif role == "contractor":
            qs = qs.filter(is_contractor=True)

        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["q"] = (self.request.GET.get("q") or "").strip()
        ctx["role"] = (self.request.GET.get("role") or "").strip()
        return ctx


class ContactCreateView(LoginRequiredMixin, CreateView):
    model = Contact
    form_class = ContactForm
    template_name = "ledger/contacts/contact_form.html"
    success_url = reverse_lazy("ledger:contact_list")

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["business"] = self.request.business
        return kwargs

    def form_valid(self, form):
        form.instance.business = self.request.business
        return super().form_valid(form)


class ContactUpdateView(LoginRequiredMixin, UpdateView):
    model = Contact
    form_class = ContactForm
    template_name = "ledger/contacts/contact_form.html"
    success_url = reverse_lazy("ledger:contact_list")

    def get_queryset(self):
        return Contact.objects.filter(business=self.request.business)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["business"] = self.request.business
        return kwargs

    def form_valid(self, form):
        form.instance.business = self.request.business
        return super().form_valid(form)


class ContactDeleteView(LoginRequiredMixin, DeleteView):
    model = Contact
    template_name = "ledger/contacts/contact_confirm_delete.html"
    success_url = reverse_lazy("ledger:contact_list")

    def get_queryset(self):
        return Contact.objects.filter(business=self.request.business)


# <-------------------------------  S U B C A T E G O R Y   V I E W S  ------------------------------>


class SubCategoryListView(LoginRequiredMixin, ListView):
    model = SubCategory
    template_name = "ledger/subcategories/subcategory_list.html"
    context_object_name = "subcategories"
    paginate_by = 50

    def get_queryset(self):
        qs = (
            SubCategory.objects.filter(business=self.request.business)
            .select_related("category")
            .order_by(
                "category__category_type",
                "category__sort_order",
                "category__name",
                "sort_order",
                "name",
            )
        )

        q = (self.request.GET.get("q") or "").strip()
        ctype = (self.request.GET.get("type") or "").strip()
        cat = (self.request.GET.get("category") or "").strip()

        if q:
            qs = qs.filter(Q(name__icontains=q) | Q(category__name__icontains=q))

        if ctype in ("income", "expense"):
            qs = qs.filter(category__category_type=ctype)

        if cat:
            try:
                cat_id = int(cat)
            except ValueError:
                cat_id = None
            if cat_id:
                qs = qs.filter(category_id=cat_id)

        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["q"] = (self.request.GET.get("q") or "").strip()
        ctx["type"] = (self.request.GET.get("type") or "").strip()
        ctx["category"] = (self.request.GET.get("category") or "").strip()

        ctx["categories"] = Category.objects.filter(
            business=self.request.business,
            is_active=True,
        ).order_by(
            "category_type",
            "sort_order",
            "name",
        )

        return ctx



class SubCategoryCreateView(LoginRequiredMixin, LedgerPostingWriteMixin, CreateView):
    model = SubCategory
    form_class = SubCategoryForm
    template_name = "ledger/subcategories/subcategory_form.html"
    success_url = reverse_lazy("ledger:subcategory_list")

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["business"] = self.request.business
        return kwargs

    def form_valid(self, form):
        form.instance.business = self.request.business
        return super().form_valid(form)


class SubCategoryUpdateView(LoginRequiredMixin, LedgerPostingWriteMixin, UpdateView):
    model = SubCategory
    form_class = SubCategoryForm
    template_name = "ledger/subcategories/subcategory_form.html"
    success_url = reverse_lazy("ledger:subcategory_list")

    def get_queryset(self):
        return SubCategory.objects.filter(business=self.request.business)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["business"] = self.request.business
        return kwargs

    def form_valid(self, form):
        form.instance.business = self.request.business
        return super().form_valid(form)

    def get_context_data(self, **kwargs):
        return super().get_context_data(
            can_review_vehicle_tax=equipment_role(self.request) in MANAGEMENT_ROLES, **kwargs,
        )


class SubCategoryDeleteView(LoginRequiredMixin, LedgerPostingWriteMixin, DeleteView):
    model = SubCategory
    template_name = "ledger/subcategories/subcategory_confirm_delete.html"
    success_url = reverse_lazy("ledger:subcategory_list")

    def get_queryset(self):
        return SubCategory.objects.filter(business=self.request.business)


# <----------------------------------    J O B   V I E W S          ------------------------------>


class JobPlanningFormsetsMixin:
    special_request_prefix = "special_requests"
    document_prefix = "documents"

    def _job_formset_instance(self, form):
        instance = getattr(self, "object", None) or form.instance
        if not instance.business_id:
            instance.business = self.request.business
        return instance

    def _job_formsets(self, form):
        instance = self._job_formset_instance(form)
        special_request_queryset = (
            JobSpecialRequest.objects.filter(
                business=self.request.business,
                job=instance,
            ).order_by("sort_order", "id")
            if instance.pk
            else JobSpecialRequest.objects.none()
        )
        special_request_formset = JobSpecialRequestFormSet(
            self.request.POST or None,
            instance=instance,
            prefix=self.special_request_prefix,
            queryset=special_request_queryset,
        )
        document_queryset = (
            JobDocument.objects.filter(business=self.request.business, job=instance)
            .order_by("uploaded_at", "id")
            if instance.pk
            else JobDocument.objects.none()
        )
        document_formset = JobDocumentFormSet(
            self.request.POST or None,
            self.request.FILES or None,
            job=instance,
            business=self.request.business,
            queryset=document_queryset,
            prefix=self.document_prefix,
        )
        return special_request_formset, document_formset

    def post(self, request, *args, **kwargs):
        if isinstance(self, UpdateView):
            self.object = self.get_object()
        else:
            self.object = None

        form = self.get_form()
        special_request_formset, document_formset = self._job_formsets(form)
        if form.is_valid() and special_request_formset.is_valid() and document_formset.is_valid():
            return self._job_forms_valid(form, special_request_formset, document_formset)
        return self.render_to_response(
            self.get_context_data(
                form=form,
                special_request_formset=special_request_formset,
                document_formset=document_formset,
            )
        )

    def _job_forms_valid(self, form, special_request_formset, document_formset):
        saved_uploads = document_formset.saved_uploads
        try:
            with db_transaction.atomic():
                self.object = form.save(commit=False)
                self.object.business = self.request.business
                self.object.save()

                special_request_formset.instance = self.object
                special_request_formset.save()

                document_formset.job = self.object
                document_formset.business = self.request.business
                document_formset.save()
        except Exception:
            for storage, name in saved_uploads:
                try:
                    storage.delete(name)
                except Exception:
                    pass
            raise
        return redirect(self.get_success_url())

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        form = context["form"]
        if "special_request_formset" not in context or "document_formset" not in context:
            special_request_formset, document_formset = self._job_formsets(form)
            context["special_request_formset"] = special_request_formset
            context["document_formset"] = document_formset
        context["airspace_choices"] = AIRSPACE_CHOICES
        return context


class JobListView(LoginRequiredMixin, ListView):
    model = Job
    template_name = "ledger/jobs/job_list.html"
    context_object_name = "jobs"
    paginate_by = 25

    def get_queryset(self):
        qs = Job.objects.filter(business=self.request.business).select_related("client").order_by(
            "-is_active", "-job_year", "-job_seq", "label"
        )
        q = (self.request.GET.get("q") or "").strip()
        state = self.request.GET.get("archive", "current")
        if state != "all":
            qs = qs.filter(archived_at__isnull=state != "archived")
        year = self.request.GET.get("year", "")
        client = self.request.GET.get("client", "")
        if year.isascii() and year.isdigit() and len(year) == 4:
            qs = qs.filter(job_year=int(year))
        if client.isascii() and client.isdigit() and len(client) <= 18:
            qs = qs.filter(client_id=int(client))
        if self.request.GET.get("sort") == "name":
            qs = qs.order_by("label", "pk")
        jtype = (self.request.GET.get("job_type") or "").strip()
        active = (self.request.GET.get("active") or "").strip()

        if q:
            qs = qs.filter(
                Q(job_number__icontains=q)
                | Q(label__icontains=q)
                | Q(client__display_name__icontains=q)
                | Q(city__icontains=q)
                | Q(address__icontains=q)
                | Q(notes__icontains=q)
            )

        if jtype:
            qs = qs.filter(job_type=jtype)

        if active in ("1", "0"):
            qs = qs.filter(is_active=(active == "1"))

        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["q"] = (self.request.GET.get("q") or "").strip()
        ctx["job_type"] = (self.request.GET.get("job_type") or "").strip()
        ctx["active"] = (self.request.GET.get("active") or "").strip()
        ctx["job_type_choices"] = Job.JobType.choices
        ctx["clients"] = Contact.objects.filter(business=self.request.business, is_customer=True).order_by("display_name")
        ctx["years"] = Job.objects.filter(business=self.request.business).order_by("-job_year").values_list("job_year", flat=True).distinct()

        params = self.request.GET.copy()
        params.pop("page", None)
        ctx["qs"] = params.urlencode()
        return ctx


class JobDetailView(LoginRequiredMixin, DetailView):
    model = Job
    template_name = "ledger/jobs/job_detail.html"
    context_object_name = "job"

    def get_queryset(self):
        return (
            Job.objects.filter(business=self.request.business)
            .select_related("client")
            .prefetch_related(
                Prefetch("special_requests", queryset=JobSpecialRequest.objects.filter(business=self.request.business)),
                Prefetch("documents", queryset=JobDocument.objects.filter(business=self.request.business)),
            )
        )


    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["figures"] = job_figures(self.object)
        context["can_write"] = equipment_role(self.request) in EDIT_ROLES
        return context


class JobCreateView(JobPlanningFormsetsMixin, LedgerPostingWriteMixin, LoginRequiredMixin, CreateView):
    model = Job
    form_class = JobForm
    template_name = "ledger/jobs/job_form.html"

    def get_success_url(self):
        return reverse_lazy("ledger:job_detail", kwargs={"pk": self.object.pk})

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["business"] = self.request.business
        return kwargs

    def form_valid(self, form):
        form.instance.business = self.request.business
        return super().form_valid(form)


class JobUpdateView(JobPlanningFormsetsMixin, LedgerPostingWriteMixin, LoginRequiredMixin, UpdateView):
    model = Job
    form_class = JobForm
    template_name = "ledger/jobs/job_form.html"

    @db_transaction.atomic
    def post(self, request, *args, **kwargs):
        return super().post(request, *args, **kwargs)

    def get_queryset(self):
        jobs = Job.objects.filter(business=self.request.business, archived_at__isnull=True)
        return jobs.select_for_update() if self.request.method == "POST" else jobs

    def get_success_url(self):
        return reverse_lazy("ledger:job_detail", kwargs={"pk": self.object.pk})

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["business"] = self.request.business
        return kwargs

    def form_valid(self, form):
        form.instance.business = self.request.business
        return super().form_valid(form)


# <----------------------------------    T E A M   V I E W S          ------------------------------>


class TeamListView(LoginRequiredMixin, ListView):
    model = Team
    template_name = "ledger/teams/team_list.html"
    context_object_name = "teams"
    paginate_by = 50

    def get_queryset(self):
        qs = Team.objects.filter(business=self.request.business).order_by("sort_order", "name")
        q = (self.request.GET.get("q") or "").strip()
        status = (self.request.GET.get("status") or "").strip()

        if q:
            qs = qs.filter(name__icontains=q)

        if status == "active":
            qs = qs.filter(is_active=True)
        elif status == "inactive":
            qs = qs.filter(is_active=False)

        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["q"] = (self.request.GET.get("q") or "").strip()
        ctx["status"] = (self.request.GET.get("status") or "").strip()
        return ctx


class TeamCreateView(LoginRequiredMixin, CreateView):
    model = Team
    form_class = TeamForm
    template_name = "ledger/teams/team_form.html"
    success_url = reverse_lazy("ledger:team_list")

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["business"] = self.request.business
        return kwargs

    def form_valid(self, form):
        form.instance.business = self.request.business
        return super().form_valid(form)


class TeamUpdateView(LoginRequiredMixin, UpdateView):
    model = Team
    form_class = TeamForm
    template_name = "ledger/teams/team_form.html"
    success_url = reverse_lazy("ledger:team_list")

    def get_queryset(self):
        return Team.objects.filter(business=self.request.business)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["business"] = self.request.business
        return kwargs

    def form_valid(self, form):
        form.instance.business = self.request.business
        return super().form_valid(form)


class TeamDeleteView(LoginRequiredMixin, DeleteView):
    model = Team
    template_name = "ledger/teams/team_confirm_delete.html"
    success_url = reverse_lazy("ledger:team_list")

    def get_queryset(self):
        return Team.objects.filter(business=self.request.business)



@login_required
def subcategory_requirements(request, pk: int):
    """Return requirement flags + helper hints for a subcategory (JSON).

    Used by the transaction form to show/hide fields and surface "required" hints.
    Server-side validation remains the source of truth (Transaction.clean()).
    """
    sc = get_object_or_404(SubCategory, pk=pk, business=request.business)

    requires = {
        "description": True,
        "amount": True,
        "date": True,
        "contact": bool(sc.requires_contact),
        "team": bool(sc.requires_team),
        "job": bool(sc.requires_job),
        "invoice_number": bool(sc.requires_invoice_number),
        "receipt": bool(sc.requires_receipt),
        "asset": bool(sc.requires_asset),
        "transport": bool(sc.requires_transport),
        # vehicle is nuanced: see vehicle_rule below
        "vehicle": bool(sc.requires_vehicle) or bool(sc.requires_transport),
    }

    # Vehicle rule semantics for UI:
    # - if transport required: vehicle required only when transport_type == business_vehicle
    # - else if requires_vehicle: vehicle required always
    if sc.requires_transport:
        vehicle_rule = "business_vehicle"
    elif sc.requires_vehicle:
        vehicle_rule = "always"
    else:
        vehicle_rule = "none"

    hints: list[str] = []
    if sc.account_type:
        hints.append(f"Account type: {sc.get_account_type_display()}.")

    if sc.requires_transport:
        hints.append("Choose Business vehicle to select a Vehicle.")

    if sc.requires_contact:
        role = (sc.contact_role or "any")
        if role and role != "any":
            hints.append(f"Contact role needed: {role}.")

    payload = {
        "id": sc.pk,
        "name": sc.name,
        "account_type": sc.account_type,
        "category": {
            "id": sc.category_id,
            "name": sc.category.name,
            "type": sc.category.category_type,
        },
        "requires": requires,
        "contact_role": sc.contact_role,
        "vehicle_rule": vehicle_rule,
        "hints": hints,
    }
    return JsonResponse(payload)
