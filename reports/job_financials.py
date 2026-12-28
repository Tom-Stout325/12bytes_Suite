"""Read-only job reporting. Billing, receipts and tax deductions are separate measures."""
from collections import defaultdict
from datetime import date
from dataclasses import dataclass, field
from decimal import Decimal

from django.db.models import Count, Prefetch, Q, Sum
from django.urls import reverse
from django.utils import timezone

from invoices.models import Invoice, InvoicePayment
from invoices.services import amount_paid
from ledger.models import SubCategory, Transaction
from ledger.vehicle_tax_choices import VehicleTaxClass
from reports.capital_tax import reconcile_capital_tax
from reports.job_expenses import customized_amounts
from reports.schedule_c import ordinary_expense_deduction
from vehicles.mileage_rates import trip_rates
from vehicles.models import Vehicle, VehicleMiles, VehicleYear
from vehicles.tax_status import configuration_reason, status_text
from vehicles.tax_calculation import COVERED, calculate_vehicle_tax, money

ZERO = Decimal("0.00")


@dataclass
class JobFigures:
    generated: date = field(default_factory=timezone.localdate)
    invoiced: Decimal = ZERO
    outstanding: Decimal = ZERO
    income: Decimal = ZERO
    expenses: Decimal = ZERO
    miles: Decimal = ZERO
    taxable: Decimal = ZERO
    nonvehicle: Decimal = ZERO
    vehicle: Decimal = ZERO
    nondeductible: Decimal = ZERO
    covered_mileage: Decimal = ZERO
    has_covered_mileage: bool = False
    unresolved_expenses: Decimal = ZERO
    posting_warnings: list = field(default_factory=list)
    mileage_deduction: Decimal | None = ZERO
    income_complete: bool = True
    expenses_complete: bool = True
    nonvehicle_complete: bool = True
    actual_vehicle_complete: bool = True
    actual_method_applies: bool = False
    mileage_applies: bool = False
    other_vehicle: Decimal = ZERO
    vehicle_warnings: dict = field(default_factory=dict)
    counts: dict = field(default_factory=dict)
    recent: list = field(default_factory=list)
    breakdown: list = field(default_factory=list)
    rates: list = field(default_factory=list)
    issues: set = field(default_factory=set)

    @property
    def profit(self):
        return self.income - self.expenses

    @property
    def margin(self):
        return money(self.profit * 100 / self.income) if self.income else None

    @property
    def deductible(self):
        return money(self.vehicle + self.nonvehicle + self.other_vehicle)

    @property
    def total_deductions(self):
        if self.expenses_complete and self.mileage_deduction is not None:
            return self.deductible + self.mileage_deduction
        return None

    @property
    def net_taxable(self):
        if self.income_complete and self.total_deductions is not None:
            return self.taxable - self.total_deductions
        return None

    @property
    def taxable_margin(self):
        if self.taxable and self.net_taxable is not None:
            return money(100 * self.net_taxable / self.taxable)
        return None


def invoice_rows(job):
    return list(Invoice.objects.filter(business_id=job.business_id, job=job, contact__business_id=job.business_id)
                .select_related("income_transaction", "contact")
                .annotate(billed=Sum("items__line_total", filter=Q(items__business_id=job.business_id), default=ZERO))
                .prefetch_related(Prefetch("payments", queryset=InvoicePayment.objects.filter(business_id=job.business_id)))
                .order_by("-issue_date", "-pk"))


def linked_postings(job, invoices):
    # Use direct ownership first. Older invoice payments may have only a number and no job.
    ids = [i.income_transaction_id for i in invoices if i.income_transaction_id]
    numbers = [i.invoice_number for i in invoices if i.invoice_number]
    receipts = Q(trans_type=Transaction.TransactionType.INCOME) & (Q(pk__in=ids) | Q(invoice_income_for__isnull=True, invoice_number__in=numbers))
    return Transaction.objects.filter(Q(job=job) | (Q(job__isnull=True) & receipts),
                                      Q(subcategory__business_id=job.business_id) | Q(subcategory__isnull=True),
                                      business_id=job.business_id, category__business_id=job.business_id).select_related(
                                          "category", "subcategory__category").order_by("-date", "-pk")


def receipt_totals(result, job, invoices, postings):
    by_number = {i.invoice_number: i.pk for i in invoices if i.invoice_number}
    by_transaction = {i.income_transaction_id: i.pk for i in invoices if i.income_transaction_id}
    grouped = defaultdict(list)
    disputed_income = set()
    for tx in postings:
        if tx.trans_type != "income" or tx.category.category_type != "income":
            continue
        invoice_id = by_transaction.get(tx.pk) or by_number.get(tx.invoice_number)
        if invoice_id:
            grouped[invoice_id].append(tx)
        else:
            result.income += tx.effective_amount

    for invoice in invoices:
        rows = grouped[invoice.pk]
        ledger_cash = sum((t.effective_amount for t in rows), ZERO)
        linked = invoice.income_transaction
        if linked and (linked.business_id != job.business_id or linked.job_id not in (None, job.pk)
                       or linked.pk not in {t.pk for t in rows}):
            result.income_complete = False
            result.issues.add("An invoice payment link needs review before it can be attributed to this job.")
            linked = None
            invoice.income_transaction = None  # in-memory only
        payments = invoice.payments.all()
        received = amount_paid(invoice=invoice, invoice_number_transaction_total=ledger_cash)
        if linked and not payments:
            received = linked.effective_amount
        if payments or linked:
            # An independently posted refund reduces cash unless a payment reversal already records it.
            if not any(p.amount < 0 for p in payments):
                received += sum((t.effective_amount for t in rows if t.is_refund and (not linked or t.pk != linked.pk)), ZERO)
        result.income += received
        if received != ledger_cash:
            result.income_complete = False
            disputed_income.update(t.pk for t in rows)
            result.issues.add("Invoice receipts and classified ledger income differ. Taxability is unavailable for those receipts.")
        if invoice.status == Invoice.Status.PAID and received < invoice.billed:
            result.issues.add("A paid invoice has less recorded cash than its billed total. Review its payment records.")
        if invoice.status in (Invoice.Status.SENT, Invoice.Status.PAID):
            result.invoiced += invoice.billed
            result.outstanding += max(ZERO, invoice.billed - received)
    return disputed_income


def job_figures(job, *, with_tax=False):
    result = JobFigures()
    invoices = invoice_rows(job)
    postings = list(linked_postings(job, invoices))
    direct = [t for t in postings if t.job_id == job.pk]
    trips = VehicleMiles.objects.filter(business_id=job.business_id, job=job, vehicle__business_id=job.business_id)
    result.counts = {"invoices": len(invoices), "transactions": len(direct), "mileage": trips.count()}
    result.miles = trips.filter(mileage_type=VehicleMiles.MileageType.BUSINESS).aggregate(m=Sum("total", default=ZERO))["m"]
    disputed_income = receipt_totals(result, job, invoices, postings)
    expenses = []
    categories = defaultdict(Decimal)
    for tx in direct:
        if (tx.trans_type == "expense" and tx.category.category_type == "expense" and tx.category.book_reports
                and (not tx.subcategory_id or tx.subcategory.book_enabled)):
            expenses.append(tx)
            categories[tx.category.name] += tx.effective_amount
        elif tx.trans_type in ("expense", "income") and tx.trans_type != tx.category.category_type:
            result.income_complete = result.expenses_complete = result.nonvehicle_complete = False
            result.issues.add("Conflicting posting and category types are excluded pending review.")
        elif tx.trans_type == Transaction.TransactionType.JOURNAL:
            result.issues.add("Journal entries do not establish a cash receipt or payout. Review any off-ledger cash movement.")
    result.expenses = sum(categories.values(), ZERO)
    rows = customized_amounts(job.business, expenses) if with_tax else None
    if rows is None:
        rows = sorted(categories.items(), key=lambda item: (-item[1], item[0]))
    result.breakdown = [(label, value, money(100 * value / result.expenses) if result.expenses else None)
                        for label, value in rows]
    recent = [(i.issue_date, i.pk, "Invoice", i.invoice_number, i.get_status_display(), i.billed, False,
               reverse("invoices:invoice_detail", args=[i.pk])) for i in invoices[:5]]
    recent.extend((t.date, t.pk, "Transaction", t.description, t.category.name, t.effective_amount, False,
                   reverse("ledger:transaction_detail", args=[t.pk])) for t in direct[:5])
    recent.extend((m.date, m.pk, "Mileage", m.vehicle.label, m.get_mileage_type_display(), m.total, True,
                   reverse("vehicles:vehicle_miles_detail", args=[m.pk]))
                  for m in trips.select_related("vehicle").order_by("-date", "-pk")[:5])
    result.recent = sorted(recent, reverse=True)[:5]
    if with_tax:
        job_tax(result, job, [t for t in postings if t.pk not in disputed_income], trips)
    return result


def job_tax(result, job, postings, trips):
    groups = trips.filter(mileage_type=VehicleMiles.MileageType.BUSINESS).order_by().values(
        "date__year", "vehicle_id", "vehicle__label").annotate(miles=Sum("total"), missing=Count("pk", filter=Q(total__isnull=True)))
    groups = list(groups)
    years = {t.date.year for t in postings} | {g["date__year"] for g in groups}
    annual = {}
    allowances = {}
    capital = {}
    for year in sorted(years):
        vehicles = calculate_vehicle_tax(business=job.business, year=year)
        for v in vehicles:
            annual[(year, v.vehicle_id)] = v
            for p in v.postings:
                allowed = p.allowable_amount
                if p.classification == VehicleTaxClass.INTEREST and v.interest_source not in ("ledger", "ledger_reconciled"):
                    allowed = None
                allowances[p.posting_id] = (allowed, v, p)
        capital_result = reconcile_capital_tax(business=job.business, year=year, vehicle_results=vehicles)
        capital.update(dict.fromkeys(capital_result.excluded_ids))
        for row in capital_result.rows:
            if row["source_posting_id"]:
                capital[row["source_posting_id"]] = row["allowable_amount"]

    vehicle_names = dict(Vehicle.objects.filter(business=job.business, pk__in={vid for _, vid in annual if vid})
                         .values_list("pk", "label"))

    def warn(year, vehicle_id, label, vehicle, code):
        key = (year, vehicle_id, label, code)
        if key in result.vehicle_warnings:
            return
        query = {"report_job": job.pk}
        if vehicle and vehicle.vehicle_year_id:
            route = "vehicles:mileage_rates" if code == "missing_period_rate" else "vehicles:vehicle_year_edit"
            url = reverse(route, args=[vehicle.vehicle_year_id], query=query)
        elif vehicle_id:
            url = reverse("vehicles:vehicle_year_add", query={**query, "vehicle": vehicle_id, "year": year})
        else:
            url = None
        heading, detail = status_text(code)
        result.vehicle_warnings[key] = (year, label, heading, detail, url)

    for tx in postings:
        sc = tx.subcategory
        if not sc:
            if tx.trans_type == "income":
                result.income_complete = False
            elif tx.trans_type == "expense":
                result.expenses_complete = result.nonvehicle_complete = False
            result.issues.add("A posting has no subcategory. Review its tax classification.")
            continue
        amount = tx.effective_amount
        visible = tx.category.tax_reports and sc.tax_enabled and sc.deduction_rule != SubCategory.DeductionRule.NONDEDUCTIBLE
        if tx.trans_type == "income" and tx.category.category_type == "income":
            if visible and tx.pk not in capital and tx.pk not in allowances:
                result.taxable += amount
            elif visible:
                result.income_complete = False
                result.issues.add("A capital or vehicle receipt requires separate tax review.")
            continue
        if tx.pk in capital:
            if capital[tx.pk] is None:
                result.expenses_complete = result.nonvehicle_complete = False
                result.issues.add("Capital or journal posting requires review. No deduction estimated for that posting.")
            else:
                result.nonvehicle += capital[tx.pk]
            continue
        if tx.pk in allowances:
            allowed, vehicle, posting = allowances[tx.pk]
            actual = vehicle.method == VehicleYear.DeductionMethod.ACTUAL_EXPENSES
            result.actual_method_applies |= actual
            name = vehicle_names.get(vehicle.vehicle_id, "Vehicle posting")
            provisional = posting.allocation == "annual" and allowed and vehicle.allocation_source == "provisional_odometer"
            if allowed is None or provisional:
                result.expenses_complete = False
                if actual:
                    result.actual_vehicle_complete = False
                reason = next((r.code for r in vehicle.review if r.posting_id == tx.pk), "")
                annual_issue = reason == "missing_or_unconfirmed_election" or provisional
                if annual_issue and vehicle.vehicle_id:
                    code = configuration_reason(vehicle) or "provisional_business_use"
                    warn(tx.date.year, vehicle.vehicle_id, name, vehicle, code)
                    key = (tx.date.year, vehicle.vehicle_id, name, code)
                    _, _, heading, detail, url = result.vehicle_warnings[key]
                    result.posting_warnings.append({
                        "tx": tx, "vehicle": name, "heading": heading, "detail": detail,
                        "action": "Edit Annual Tax Record", "url": url,
                    })
                else:
                    reason = reason or "unresolved_business_allocation"
                    heading, detail = status_text(reason)
                    url_name, action = "ledger:transaction_vehicle_tax", "Review Tax Classification"
                    if reason in {"missing_vehicle", "missing_transport", "personal_vehicle_method_unknown",
                                  "conflicting_vehicle_asset", "conflicting_rental_attribution"}:
                        url_name, action = "ledger:transaction_update", "Edit Transaction"
                    elif reason == "unresolved_business_allocation":
                        action = "Review Expense Allocation"
                    result.posting_warnings.append({
                        "tx": tx, "vehicle": vehicle_names.get(vehicle.vehicle_id), "heading": heading,
                        "detail": detail, "action": action, "missing_class": reason == "unclassified_vehicle_expense",
                        "url": reverse(url_name, args=[tx.pk], query={"report_job": job.pk}),
                    })
                if tx.trans_type == "expense":
                    result.unresolved_expenses += amount
            else:
                if posting.covered_by_mileage:
                    result.has_covered_mileage = True
                    result.covered_mileage += posting.covered_amount
                    result.nondeductible += amount - posting.covered_amount
                elif vehicle.attribution == "rental":
                    result.nonvehicle += allowed
                elif actual:
                    result.vehicle += allowed
                else:
                    result.other_vehicle += allowed
                if tx.trans_type == "expense" and not posting.covered_by_mileage:
                    result.nondeductible += amount - allowed
            if (vehicle.method == VehicleYear.DeductionMethod.STANDARD_MILEAGE and posting.classification in COVERED
                    and any(r.code == "no_mileage_entries" for r in vehicle.review)):
                result.mileage_applies = True
                result.mileage_deduction = None
                warn(tx.date.year, vehicle.vehicle_id, name, vehicle, "no_mileage_entries")
            continue
        if tx.trans_type != "expense" or tx.category.category_type != "expense":
            continue
        deduction = ordinary_expense_deduction(tx)
        if deduction is None:
            result.expenses_complete = result.nonvehicle_complete = False
            result.issues.add("An expense has no Schedule C line. Its deduction is unavailable.")
        else:
            result.nonvehicle += deduction
            result.nondeductible += amount - deduction

    dated_trips = defaultdict(list)
    scheduled = {vid for (_, vid), v in annual.items() if v.rate_periods}
    if scheduled:
        for vid, day, distance in trips.filter(vehicle_id__in=scheduled, mileage_type=VehicleMiles.MileageType.BUSINESS).values_list("vehicle_id","date","total"):
            dated_trips[(day.year, vid)].append((day, distance))
    for group in sorted(groups, key=lambda g: (g["date__year"], g["vehicle__label"])):
        year, miles = group["date__year"], group["miles"]
        vehicle = annual.get((year, group["vehicle_id"]))
        method = vehicle.method if vehicle else None
        eligible = method == VehicleYear.DeductionMethod.STANDARD_MILEAGE
        rate = vehicle.mileage_rate if eligible else None
        actual = method == VehicleYear.DeductionMethod.ACTUAL_EXPENSES
        result.actual_method_applies |= actual
        result.mileage_applies |= not actual
        if eligible and vehicle.rate_periods:
            rows = trip_rates(dated_trips[(year, group["vehicle_id"])], vehicle.rate_periods, None)
            blocked = next((r.code for r in vehicle.review if r.code in {
                "invalid_annual_mileage", "incompatible_smr_asset_section_179", "no_mileage_entries"
            }), None)
            for period, distance, applied_rate, amount in rows:
                name = f"{group['vehicle__label']} · {period}"
                if blocked:
                    amount = None
                result.rates.append((year, name, method, distance, applied_rate, amount))
                if amount is None:
                    result.mileage_deduction = None
                    warn(year, group["vehicle_id"], name, vehicle, blocked or ("missing_period_rate" if applied_rate is None else "missing_trip_distance"))
                elif result.mileage_deduction is not None:
                    result.mileage_deduction += amount
            continue
        if actual:
            estimate = ZERO
        elif (eligible and not group["missing"] and miles is not None and vehicle.mileage_deduction is not None
              and not any(r.code == "incompatible_smr_asset_section_179" for r in vehicle.review)):
            estimate = money(miles * rate)
        else:
            estimate = None
            reason = configuration_reason(vehicle)
            if not reason:
                reason = next((r.code for r in vehicle.review if r.code in {
                    "invalid_annual_mileage", "incompatible_smr_asset_section_179", "no_mileage_entries"
                }), "missing_trip_distance")
            warn(year, group["vehicle_id"], group["vehicle__label"], vehicle, reason)
        result.rates.append((year, group["vehicle__label"], method, miles, rate, estimate))
        if estimate is None:
            result.mileage_deduction = None
        elif result.mileage_deduction is not None:
            result.mileage_deduction += estimate
