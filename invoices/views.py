from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.files.base import ContentFile
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.forms import inlineformset_factory
from django.http import FileResponse, Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.generic import DetailView, ListView
from decimal import Decimal

from .forms import InvoiceForm, InvoiceItemForm
from .models import Invoice, InvoiceItem, allocate_next_invoice_number, bump_counter_if_needed
from .services import (
    create_revision,
    recalc_totals,
    mark_paid,
    render_invoice_pdf_bytes,
    send_invoice,
    snapshot_bill_to,
    void_invoice,
)


class BusinessScopedMixin:
    def get_business(self):
        b = getattr(self.request, "business", None)
        if not b:
            raise Http404("No active business.")
        return b


from ledger.job_navigation import bind_job, job_parameter, job_url


class InvoiceListView(LoginRequiredMixin, BusinessScopedMixin, ListView):
    model = Invoice
    template_name = "invoices/invoice_list.html"
    context_object_name = "invoices"
    paginate_by = 25

    def get_queryset(self):
        scope = job_parameter(self.request, "job")
        invoices = Invoice.objects.filter(business=self.get_business())
        if scope:
            invoices = invoices.filter(job=scope)
        status = self.request.GET.get("status")
        if status in Invoice.Status.values:
            invoices = invoices.filter(status=status)
        term = self.request.GET.get("q", "").strip()
        if term:
            invoices = invoices.filter(Q(invoice_number__icontains=term) | Q(contact__display_name__icontains=term)
                                       | Q(job__label__icontains=term) | Q(job__job_number__icontains=term))
        year = self.request.GET.get("year", "")
        if year.isascii() and year.isdigit() and len(year) == 4 and int(year):
            invoices = invoices.filter(issue_date__year=int(year))
        return (
            invoices
            .select_related("contact", "job")
            .order_by("-issue_date", "-id")
        )




class InvoiceDetailView(LoginRequiredMixin, BusinessScopedMixin, DetailView):
    model = Invoice
    template_name = "invoices/invoice_detail.html"
    context_object_name = "invoice"

    def get_queryset(self):
        return (
            Invoice.objects.filter(business=self.get_business())
            .select_related("contact", "job", "income_transaction")
            .prefetch_related("items__subcategory")
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        invoice: Invoice = ctx["invoice"]
        business = self.get_business()
        recalc_totals(invoice=invoice, save=False)

        from collections import defaultdict
        from vehicles.mileage_rates import mileage_total, trip_rates
        from vehicles.models import VehicleMiles, VehicleYear
        from vehicles.tax_calculation import calculate_vehicle_tax

        entries = list(VehicleMiles.objects.filter(
            business=business, vehicle__business=business, invoice=invoice,
        ).select_related("vehicle", "job").order_by("date", "pk"))
        ctx["mileage_entries"] = entries
        ctx["mileage_total_miles"] = sum((e.total or Decimal("0") for e in entries), Decimal("0.0"))
        trips = defaultdict(list)
        for entry in entries:
            if entry.mileage_type == VehicleMiles.MileageType.BUSINESS:
                trips[(entry.date.year, entry.vehicle_id)].append((entry.date, entry.total))

        # ------------------------------------------------------------------
        # Related ledger transactions (income + expenses) linked by invoice_number
        # ------------------------------------------------------------------
        tx_list: list = []
        income_total = Decimal("0.00")
        expense_total = Decimal("0.00")
        taxable_income_total = Decimal("0.00")
        taxable_expense_total = Decimal("0.00")
        expense_groups: dict[tuple[int | None, int | None, str], Decimal] = {}

        inv_num = (invoice.invoice_number or "").strip()

        if inv_num:
            from ledger.models import Transaction

            qs = (
                Transaction.objects.filter(business=business, invoice_number__iexact=inv_num)
                .select_related("subcategory", "subcategory__category", "contact", "job")
                .order_by("date", "pk")
            )

            def _kind(t: Transaction) -> str:
                trans_type = getattr(t, "trans_type", None)
                if trans_type:
                    val = str(trans_type).strip().lower()
                    if "income" in val:
                        return "income"
                    if "expense" in val:
                        return "expense"

                sub = getattr(t, "subcategory", None)
                cat = getattr(sub, "category", None) if sub else None
                cat_type = getattr(cat, "category_type", None) if cat else None
                if cat_type:
                    val = str(cat_type).strip().lower()
                    if "income" in val:
                        return "income"
                    if "expense" in val:
                        return "expense"

                amt = getattr(t, "amount", None)
                try:
                    return "income" if (amt or Decimal("0")) >= 0 else "expense"
                except Exception:
                    return "expense"

            def _deductible_expense_amount(t: Transaction, amt: Decimal) -> Decimal:
                da = getattr(t, "deductible_amount", None)
                try:
                    val = da() if callable(da) else da
                    if val is not None:
                        return -abs(Decimal(val)) if t.is_refund else Decimal(val)
                except Exception:
                    pass
                return amt

            def _mark_pills(t: Transaction) -> None:
                is_meals_50 = getattr(t, "is_meals_50", None)
                is_travel_gas = getattr(t, "is_travel_gas", None)

                try:
                    t.pill_meals = bool(is_meals_50()) if callable(is_meals_50) else False
                except Exception:
                    t.pill_meals = False

                try:
                    t.pill_gas = bool(is_travel_gas()) if callable(is_travel_gas) else False
                except Exception:
                    t.pill_gas = False

            tx_list = list(qs)

        years = {t.date.year for t in tx_list} | {year for year, _ in trips}
        annuals = {}
        allowances = {}
        for year in years:
            for result in calculate_vehicle_tax(business=business, year=year):
                annuals[year, result.vehicle_id] = result
                for posting in result.postings:
                    allowed = posting.allowable_amount
                    if posting.classification == "interest" and result.interest_source not in ("ledger", "ledger_reconciled"):
                        allowed = None
                    allowances[posting.posting_id] = allowed
        mileage_amounts = []
        for key, dated_trips in trips.items():
            annual = annuals.get(key)
            if not annual or not annual.method:
                mileage_amounts.append(None)
            elif annual.method == VehicleYear.DeductionMethod.STANDARD_MILEAGE:
                blocked = any(item.code in {"invalid_annual_mileage", "incompatible_smr_asset_section_179"}
                              for item in annual.review)
                mileage_amounts.append(None if blocked else mileage_total(
                    trip_rates(dated_trips, annual.rate_periods, annual.mileage_rate)))
        taxable_mileage_total = None if None in mileage_amounts else sum(mileage_amounts, Decimal("0.00"))
        ctx["mileage_deduction_total"] = taxable_mileage_total

        if tx_list:
            for t in tx_list:
                amt = t.effective_amount
                kind = _kind(t)
                _mark_pills(t)

                if kind == "income":
                    income_total += amt
                    taxable_income_total += amt
                else:
                    expense_total += amt
                    allowed = allowances[t.pk] if t.pk in allowances else _deductible_expense_amount(t, amt)
                    if allowed is None:
                        taxable_expense_total = None
                    elif taxable_expense_total is not None:
                        taxable_expense_total += allowed
                    subcategory = getattr(t, "subcategory", None)
                    category = getattr(subcategory, "category", None) if subcategory else None
                    category_name = (getattr(category, "name", "") or "").strip()
                    subcategory_name = (getattr(subcategory, "name", "") or "").strip()
                    if ":" in subcategory_name:
                        label = subcategory_name
                    elif category_name and subcategory_name and category_name != subcategory_name:
                        label = f"{category_name}: {subcategory_name}"
                    else:
                        label = subcategory_name or category_name or "Uncategorized"
                    key = (
                        getattr(category, "pk", None),
                        getattr(subcategory, "pk", None),
                        label,
                    )
                    expense_groups[key] = expense_groups.get(key, Decimal("0.00")) + amt

        if taxable_mileage_total is None or taxable_expense_total is None:
            taxable_expense_total = None
        else:
            taxable_expense_total += taxable_mileage_total
        net_income = income_total - expense_total
        taxable_net_income = None if taxable_expense_total is None else taxable_income_total - taxable_expense_total
        expense_breakdown = [
            {"label": key[2], "amount": amount}
            for key, amount in sorted(
                expense_groups.items(),
                key=lambda item: item[0][2].casefold(),
            )
        ]

        ctx.update(
            {
                "tx_list": tx_list,
                "income_total": income_total,
                "expense_total": expense_total,
                "expense_breakdown": expense_breakdown,
                "net_income": net_income,
                "taxable_income_total": taxable_income_total,
                "taxable_expense_total": taxable_expense_total,
                "taxable_mileage_total": taxable_mileage_total,
                "taxable_net_income": taxable_net_income,
                "has_transactions": bool(tx_list or taxable_mileage_total),
            }
        )
        return ctx





def _get_item_formset(*, business):
    return inlineformset_factory(
        Invoice,
        InvoiceItem,
        form=InvoiceItemForm,
        fields=["description", "subcategory", "qty", "unit_price", "sort_order"],
        extra=0,
        can_delete=True,
    )


@transaction.atomic
def _save_new_invoice(form, formset, business):
    invoice = form.save(commit=False)
    invoice.business = business
    invoice.status = Invoice.Status.DRAFT

    entered = (form.cleaned_data.get("invoice_number") or "").strip()
    if entered:
        # The bound form validated this number against the submitted issue date.
        invoice.invoice_number = entered
        bump_counter_if_needed(
            business=business,
            issue_date=invoice.issue_date,
            invoice_number=invoice.invoice_number,
        )
    else:
        # Reserve next number on draft save
        invoice.invoice_number = allocate_next_invoice_number(
            business=business,
            issue_date=invoice.issue_date,
            job=invoice.job,
        )

    snapshot_bill_to(invoice=invoice)
    invoice.save()

    items = formset.save(commit=False)
    for it in items:
        it.business = business
        it.invoice = invoice
        it.save()
    for it in formset.deleted_objects:
        it.delete()
    recalc_totals(invoice=invoice, save=True)
    return invoice


@login_required
@transaction.atomic
def invoice_create(request: HttpRequest) -> HttpResponse:
    business = request.business
    origin = job_parameter(request, "from_job", current=True)
    invoice = Invoice(business=business)
    if origin:
        invoice.job = origin
        invoice.contact_id = origin.client_id
        invoice.location = origin.address or origin.city
        invoice.memo = f"{origin.job_number} · {origin.label}"
        if origin.client_id:
            snapshot_bill_to(invoice=invoice)

    ItemFormSet = _get_item_formset(business=business)

    if request.method == "POST":
        form = InvoiceForm(request.POST, instance=invoice, business=business, origin=origin)
        formset = ItemFormSet(request.POST, instance=invoice, prefix="items", form_kwargs={"business": business})

        bind_job(form, origin)
        if form.is_valid() and formset.is_valid():
            try:
                invoice = _save_new_invoice(form, formset, business)
            except (IntegrityError, ValidationError):
                number = form.cleaned_data.get("invoice_number")
                if not number or not Invoice.objects.filter(business=business, invoice_number=number).exists():
                    raise
                form.add_error("invoice_number", "Invoice number already exists for this business.")
            else:
                messages.success(request, "Invoice created.")
                return redirect(job_url(origin)) if origin else redirect("invoices:invoice_detail", pk=invoice.pk)

        messages.error(request, "Please fix the errors below.")
    else:
        form = InvoiceForm(instance=invoice, business=business, origin=origin)
        bind_job(form, origin)
        formset = ItemFormSet(instance=invoice, prefix="items", form_kwargs={"business": business})

    return render(
        request,
        "invoices/invoice_form.html",
        {"form": form, "formset": formset, "invoice": None, "origin": origin, "billing": invoice},
    )


@login_required
def invoice_update(request: HttpRequest, pk: int) -> HttpResponse:
    business = request.business
    invoice = get_object_or_404(Invoice, business=business, pk=pk)

    if invoice.status != Invoice.Status.DRAFT:
        messages.error(request, "This invoice is locked and cannot be edited.")
        return redirect("invoices:invoice_detail", pk=invoice.pk)

    ItemFormSet = _get_item_formset(business=business)

    if request.method == "POST":
        form = InvoiceForm(request.POST, instance=invoice, business=business)
        formset = ItemFormSet(request.POST, instance=invoice, prefix="items", form_kwargs={"business": business})

        if form.is_valid() and formset.is_valid():
            invoice = form.save(commit=False)
            invoice.business = business
            snapshot_bill_to(invoice=invoice)

            entered = (form.cleaned_data.get("invoice_number") or "").strip()
            if entered:
                invoice.invoice_number = entered
                bump_counter_if_needed(
                    business=business,
                    issue_date=invoice.issue_date,
                    invoice_number=invoice.invoice_number,
                )
            else:
                # Do not allow clearing an existing reserved number
                if not invoice.invoice_number:
                    invoice.invoice_number = allocate_next_invoice_number(
                        business=business,
                        issue_date=invoice.issue_date,
                        job=invoice.job,
                    )

            invoice.save()

            items = formset.save(commit=False)
            for it in items:
                it.business = business
                it.invoice = invoice
                it.save()
            for it in formset.deleted_objects:
                it.delete()
            recalc_totals(invoice=invoice, save=True)
            messages.success(request, "Invoice updated.")
            return redirect("invoices:invoice_detail", pk=invoice.pk)

        messages.error(request, "Please fix the errors below.")
    else:
        form = InvoiceForm(instance=invoice, business=business)
        formset = ItemFormSet(instance=invoice, prefix="items", form_kwargs={"business": business})

    return render(
        request,
        "invoices/invoice_form.html",
        {"form": form, "formset": formset, "invoice": invoice},
    )


@login_required
def invoice_send(request: HttpRequest, pk: int) -> HttpResponse:
    invoice = get_object_or_404(Invoice, business=request.business, pk=pk)
    if request.method != "POST":
        return redirect("invoices:invoice_detail", pk=invoice.pk)

    try:
        send_invoice(invoice=invoice, base_url=request.build_absolute_uri("/"), sent_by=request.user)
        messages.success(request, "Invoice sent (PDF frozen).")
    except Exception as e:
        messages.error(request, f"Could not send invoice: {e}")
    return redirect("invoices:invoice_detail", pk=invoice.pk)


@login_required
def invoice_mark_paid(request: HttpRequest, pk: int) -> HttpResponse:
    invoice = get_object_or_404(Invoice, business=request.business, pk=pk)
    if request.method != "POST":
        return redirect("invoices:invoice_detail", pk=invoice.pk)

    try:
        mark_paid(invoice=invoice)
        messages.success(request, "Invoice marked as paid and income transaction recorded.")
    except Exception as e:
        messages.error(request, f"Could not mark as paid: {e}")
    return redirect("invoices:invoice_detail", pk=invoice.pk)


@login_required
def invoice_void(request: HttpRequest, pk: int) -> HttpResponse:
    invoice = get_object_or_404(Invoice, business=request.business, pk=pk)
    if request.method != "POST":
        return redirect("invoices:invoice_detail", pk=invoice.pk)

    try:
        void_invoice(invoice=invoice)
        messages.success(request, "Invoice voided.")
    except Exception as e:
        messages.error(request, f"Could not void invoice: {e}")
    return redirect("invoices:invoice_detail", pk=invoice.pk)


@login_required
def invoice_revise(request: HttpRequest, pk: int) -> HttpResponse:
    invoice = get_object_or_404(Invoice, business=request.business, pk=pk)
    if request.method != "POST":
        return redirect("invoices:invoice_detail", pk=invoice.pk)

    try:
        rev = create_revision(invoice=invoice)
        messages.success(request, f"Revision created: {rev.invoice_number}")
        return redirect("invoices:invoice_update", pk=rev.pk)
    except Exception as e:
        messages.error(request, f"Could not create revision: {e}")
        return redirect("invoices:invoice_detail", pk=invoice.pk)


# -----------------------------------------------------------------------------
# PDF preview/download
# -----------------------------------------------------------------------------


def _invoice_pdf_fileresponse(*, invoice: Invoice, inline: bool) -> FileResponse:
    """Serve the stored PDF file field."""
    filename = f"{invoice.invoice_number or 'invoice'}.pdf"
    resp = FileResponse(invoice.pdf_file.open("rb"), content_type="application/pdf")
    disp = "inline" if inline else "attachment"
    resp["Content-Disposition"] = f'{disp}; filename="{filename}"'
    return resp


@login_required
def invoice_pdf_preview(request: HttpRequest, pk: int) -> HttpResponse:
    """Inline PDF preview.

    - If a frozen PDF exists (sent/paid), serve it.
    - Otherwise render on-demand via WeasyPrint.
    """
    invoice = get_object_or_404(
        Invoice.objects.filter(business=request.business)
        .select_related("contact", "job")
        .prefetch_related("items"),
        pk=pk,
    )

    if invoice.pdf_file:
        return _invoice_pdf_fileresponse(invoice=invoice, inline=True)

    pdf_bytes = render_invoice_pdf_bytes(invoice=invoice, base_url=request.build_absolute_uri("/"))
    filename = f"{invoice.invoice_number or 'invoice'}.pdf"
    resp = HttpResponse(pdf_bytes, content_type="application/pdf")
    resp["Content-Disposition"] = f'inline; filename="{filename}"'
    return resp



@login_required
def invoice_pdf_regenerate(request: HttpRequest, pk: int) -> HttpResponse:
    """Regenerate and store the final invoice PDF.

    This replaces any previously stored PDF so template/logo/footer fixes show up
    immediately for invoices that already had a saved PDF.
    """
    invoice = get_object_or_404(
        Invoice.objects.filter(business=request.business)
        .select_related("contact", "job")
        .prefetch_related("items"),
        pk=pk,
    )

    if request.method != "POST":
        return redirect("invoices:invoice_detail", pk=invoice.pk)

    try:
        pdf_bytes = render_invoice_pdf_bytes(invoice=invoice, base_url=request.build_absolute_uri("/"))
        filename = f"{invoice.invoice_number or 'invoice'}.pdf"

        if invoice.pdf_file:
            invoice.pdf_file.delete(save=False)

        invoice.pdf_file.save(filename, ContentFile(pdf_bytes), save=False)
        invoice.save(update_fields=["pdf_file", "updated_at"])
        messages.success(request, "Invoice PDF regenerated.")
    except Exception as exc:
        messages.error(request, f"Could not regenerate invoice PDF: {exc}")

    return redirect("invoices:invoice_detail", pk=invoice.pk)

@login_required
def invoice_pdf_download(request: HttpRequest, pk: int) -> HttpResponse:
    """Download PDF.

    - If a frozen PDF exists, serve it as attachment.
    - Otherwise render on-demand and download.
    """
    invoice = get_object_or_404(
        Invoice.objects.filter(business=request.business)
        .select_related("contact", "job")
        .prefetch_related("items"),
        pk=pk,
    )

    if invoice.pdf_file:
        return _invoice_pdf_fileresponse(invoice=invoice, inline=False)

    pdf_bytes = render_invoice_pdf_bytes(invoice=invoice, base_url=request.build_absolute_uri("/"))
    filename = f"{invoice.invoice_number or 'invoice'}.pdf"
    resp = HttpResponse(pdf_bytes, content_type="application/pdf")
    resp["Content-Disposition"] = f'attachment; filename="{filename}"'
    return resp
