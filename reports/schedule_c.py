from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

from django.db.models import Q

from ledger.models import Category, SubCategory, Transaction
from ledger.reporting_treatment import book_posting_issues
from vehicles.tax_calculation import ReviewItem, VehicleTaxResult, calculate_vehicle_tax

from .capital_tax import CapitalTaxResult, reconcile_capital_tax


# Key -> pretty label (PDF/UI)
SCHEDULE_C_LABELS: dict[str, str] = {
    Category.ScheduleCLine.ADVERTISING: "Advertising",
    Category.ScheduleCLine.CAR_TRUCK: "Car and Truck Expenses",
    Category.ScheduleCLine.COMMISSIONS_FEES: "Commissions and Fees",
    Category.ScheduleCLine.CONTRACT_LABOR: "Contract Labor",
    Category.ScheduleCLine.DEPLETION: "Depletion",
    Category.ScheduleCLine.DEPRECIATION: "Depreciation",
    Category.ScheduleCLine.EMPLOYEE_BENEFITS: "Employee Benefit Programs",
    Category.ScheduleCLine.INSURANCE: "Insurance",
    Category.ScheduleCLine.INTEREST_MORTGAGE: "Interest: Mortgage",
    Category.ScheduleCLine.INTEREST_OTHER: "Interest: Other",
    Category.ScheduleCLine.LEGAL_PRO: "Legal and Professional Services",
    Category.ScheduleCLine.OFFICE: "Office Expense",
    Category.ScheduleCLine.PENSION_PROFIT: "Pension and Profit-Sharing Plans",
    Category.ScheduleCLine.RENT_LEASE_VEHICLES: "Rent or Lease: Vehicles, Machinery, Equipment",
    Category.ScheduleCLine.RENT_LEASE_OTHER: "Rent or Lease: Other Business Property",
    Category.ScheduleCLine.REPAIRS: "Repairs and Maintenance",
    Category.ScheduleCLine.SUPPLIES: "Supplies",
    Category.ScheduleCLine.TAXES_LICENSES: "Taxes and Licenses",
    Category.ScheduleCLine.TRAVEL: "Travel & Meals: Travel",
    Category.ScheduleCLine.MEALS: "Travel and Meals: Deductible Meals",
    Category.ScheduleCLine.UTILITIES: "Utilities",
    Category.ScheduleCLine.WAGES: "Wages",
    Category.ScheduleCLine.ENERGY_EFFICIENT: "Other Expenses",
    Category.ScheduleCLine.OTHER_EXPENSES_V: "Other Expenses",
}


def _line_number(key: str) -> str:
    # choices are (value, label) where label is the printed Schedule C line number
    return dict(Category.ScheduleCLine.choices).get(key, "")


def _line_label(key: str) -> str:
    return SCHEDULE_C_LABELS.get(key, "Other")


def _is_gas_like(sc: SubCategory) -> bool:
    slug = (sc.slug or "").lower()
    name = (sc.name or "").lower()
    return ("gas" in slug) or ("fuel" in slug) or ("gas" in name) or ("fuel" in name)


def _is_meals_like(sc: SubCategory) -> bool:
    slug = (sc.slug or "").lower()
    return slug == "meals" or slug.endswith("-meals")


def ordinary_expense_deduction(posting, meals_rate=Decimal("0.50")):
    """Signed tax amount for an ordinary expense after vehicle and capital review."""
    sc = posting.subcategory
    if not sc:
        return None
    if not posting.category.tax_reports or not sc.tax_enabled or sc.deduction_rule == SubCategory.DeductionRule.NONDEDUCTIBLE:
        return Decimal("0.00")
    if not (sc.schedule_c_line or posting.category.schedule_c_line):
        return None
    return ordinary_deductible_portion(sc, posting.effective_amount, meals_rate)


def ordinary_deductible_portion(sc, amount, meals_rate):
    if sc.deduction_rule == SubCategory.DeductionRule.MEALS_50 or _is_meals_like(sc):
        return amount * meals_rate
    return amount


def _transport_is_rental(t: Transaction) -> bool:
    """Best-effort rental-car detection across enum/string variants."""

    val = (t.transport_type or "").strip()
    if not val:
        return False

    if val in {"rental", "rental_car", "rental-car", "rentalcar"}:
        return True

    try:
        return val == str(Transaction.TransportType.RENTAL_CAR)
    except Exception:
        return False


@dataclass(frozen=True)
class BreakdownRow:
    sub_cat: str
    sub_cat_slug: str
    amount_total: Decimal
    calculated: bool = False

    # Backward-compat for templates that still reference deductible_total
    @property
    def deductible_total(self) -> Decimal:  # pragma: no cover
        return self.amount_total


@dataclass(frozen=True)
class LineRow:
    line: str  # printed line number (e.g., 24a)
    category_label: str
    total: Decimal
    breakdown: list[BreakdownRow]

    # Backward-compat for templates that still reference line_label
    @property
    def line_label(self) -> str:  # pragma: no cover
        return self.line


@dataclass(frozen=True)
class YoYLineRow:
    line: str
    category_label: str
    totals: dict[int, Decimal]


def build_schedule_c_yoy(
    *,
    business,
    ending_year: int,
    meals_rate: Decimal = Decimal("0.50"),
    mode: Literal["tax", "books"] = "tax",
    reports: dict[int, ScheduleCReport] | None = None,
) -> tuple[list[int], list[YoYLineRow], dict[int, Decimal], Decimal]:
    """3-year YoY totals by Schedule C line (Operating Expenses)."""

    years = [ending_year - 2, ending_year - 1, ending_year]

    by_year: dict[int, dict[str, Decimal]] = {}
    line_meta: dict[str, tuple[str, str]] = {}
    year_totals: dict[int, Decimal] = {y: Decimal("0.00") for y in years}

    for y in years:
        report = reports[y] if reports is not None else build_schedule_c_report(
            business=business, year=y, meals_rate=meals_rate, mode=mode,
        )
        lines, grand = report.lines, report.total
        year_totals[y] = grand
        m: dict[str, Decimal] = {}
        for ln in lines:
            # ln.line is printed number; to align across years we use label+number as key.
            # Prefer category_label as stable key, but keep the printed line badge too.
            key = f"{ln.line}::{ln.category_label}".strip(":")
            m[key] = ln.total
            line_meta[key] = (ln.line, ln.category_label)
        by_year[y] = m

    all_keys = sorted(line_meta.keys(), key=lambda k: line_meta[k][0])
    rows: list[YoYLineRow] = []
    for key in all_keys:
        line_no, label = line_meta[key]
        totals = {y: (by_year.get(y, {}).get(key, Decimal("0.00"))) for y in years}
        rows.append(YoYLineRow(line=line_no, category_label=label, totals=totals))

    grand_total = year_totals[ending_year]
    return years, rows, year_totals, grand_total


def _expense_buckets(
    *,
    business,
    year: int,
    meals_rate: Decimal = Decimal("0.50"),
    mode: Literal["tax", "books"] = "tax",
    excluded_posting_ids=(),
    legacy_fuel: bool = False,
    enforce_integrity: bool = True,
    vehicle_results: tuple[VehicleTaxResult, ...] = (),
    section179_amount: Decimal = Decimal("0.00"),
) -> tuple[list[LineRow], Decimal]:
    """Operating Expenses.

    Modes:
    - mode="tax": deductible Schedule C view
      - meals 50% (by deduction_rule=MEALS_50 *or* slug meals / *-meals)
      - nondeductible subcategories excluded
      - legacy comparison can reproduce the former rental-only fuel heuristic
    - mode="books": actual expenses (no deduction rules)
      - meals 100%
      - gas/fuel included regardless of transport_type
      - nondeductible included (actual spending)
    """

    date_from = date(year, 1, 1)
    date_to = date(year, 12, 31)

    qs = (
        Transaction.objects.filter(
            Q(business=business),
            Q(trans_type=Transaction.TransactionType.EXPENSE),
            Q(date__gte=date_from, date__lte=date_to),
            Q(subcategory__tax_enabled=True),
            Q(category__tax_reports=True),
        )
        .select_related("subcategory", "subcategory__category")
        .only(
            "amount",
            "is_refund",
            "transport_type",
            "subcategory__id",
            "subcategory__name",
            "subcategory__slug",
            "subcategory__deduction_rule",
            "subcategory__schedule_c_line",
            "subcategory__category__schedule_c_line",
        )
    )

    if mode == "tax" and enforce_integrity:
        qs = qs.filter(
            category__business=business, subcategory__business=business,
            category__category_type=Category.CategoryType.EXPENSE,
        )

    # line_key -> subcat_id -> Decimal
    buckets: dict[str, dict[int | str, dict[str, object]]] = {}

    for t in qs.iterator(chunk_size=2000):
        sc: SubCategory = t.subcategory

        # Determine line key (subcat override > category)
        line_key = (sc.schedule_c_line or sc.category.schedule_c_line or "").strip()
        if not line_key:
            continue

        amt = t.effective_amount

        if t.pk in excluded_posting_ids:
            continue

        if mode == "tax":
            if legacy_fuel and _is_gas_like(sc) and not _transport_is_rental(t):
                continue

            rule = (sc.deduction_rule or SubCategory.DeductionRule.FULL)
            if rule == SubCategory.DeductionRule.NONDEDUCTIBLE:
                continue

            amt = ordinary_deductible_portion(sc, amt, meals_rate)

        if amt == 0:
            continue

        per_line = buckets.setdefault(line_key, {})
        entry = per_line.get(sc.id)
        if entry is None:
            per_line[sc.id] = {
                "name": sc.name,
                "slug": (sc.slug or ""),
                "total": Decimal("0.00"),
            }
            entry = per_line[sc.id]

        entry["total"] = (entry["total"] or Decimal("0.00")) + amt

    for result in vehicle_results:
        computed = {
            Category.ScheduleCLine.CAR_TRUCK: ("Standard mileage", result.mileage_deduction or Decimal("0.00")),
            Category.ScheduleCLine.INTEREST_OTHER: (
                "Annual vehicle loan interest", result.eligible_interest if result.interest_source == "manual_paid_interest" else Decimal("0.00"),
            ),
        }
        for line, amount in result.schedule_c_lines.items():
            label, calculated = computed.get(line, ("", Decimal("0.00")))
            for key, name, value, is_calculated in (
                ("vehicle-postings", "Allowable vehicle Ledger expenses", amount - calculated, False),
                (label, label, calculated, True),
            ):
                if value:
                    entry = buckets.setdefault(line, {}).setdefault(
                        key, {"name": name, "slug": "", "total": Decimal("0.00"), "calculated": is_calculated},
                    )
                    entry["total"] += value

    if section179_amount:
        buckets.setdefault(Category.ScheduleCLine.DEPRECIATION, {})["section-179"] = {
            "name": "Reconciled Section 179", "slug": "", "total": section179_amount, "calculated": True,
        }

    # Build ordered LineRow list
    lines: list[LineRow] = []
    grand = Decimal("0.00")

    # Sort by printed line number using existing helper if present; otherwise by label
    def sort_key(k: str):
        try:
            from ledger.reporting_utils import schedule_c_sort_key

            return schedule_c_sort_key(k)
        except Exception:
            return _line_number(k)

    for line_key in sorted(buckets.keys(), key=sort_key):
        sub_map = buckets[line_key]
        breakdown: list[BreakdownRow] = []
        line_total = Decimal("0.00")

        # sort subcats alpha
        for _sid, data in sorted(sub_map.items(), key=lambda it: str(it[1].get("name", "")).lower()):
            total = data.get("total") or Decimal("0.00")
            if total == 0:
                continue
            breakdown.append(
                BreakdownRow(
                    sub_cat=str(data.get("name") or ""),
                    sub_cat_slug=str(data.get("slug") or ""),
                    amount_total=total,
                    calculated=bool(data.get("calculated")),
                )
            )
            line_total += total

        if not breakdown or (not line_total and (mode == "books" or legacy_fuel)):
            continue

        grand += line_total
        lines.append(
            LineRow(
                line=_line_number(line_key),
                category_label=_line_label(line_key),
                total=line_total,
                breakdown=breakdown,
            )
        )

    return lines, grand


@dataclass(frozen=True)
class ScheduleCReport:
    year: int
    lines: list[LineRow]
    total: Decimal
    net_revenue: Decimal | None
    vehicles: tuple[VehicleTaxResult, ...]
    capital: CapitalTaxResult | None = None
    book_issues: tuple[tuple[int | None, ReviewItem], ...] = ()


def _tax_revenue(business, year, excluded_posting_ids, *, enforce_integrity=True):
    lines = Category.ScheduleCLine
    zero = Decimal("0.00")
    total = zero
    incomes = Transaction.objects.filter(
        business=business, date__year=year, trans_type=Transaction.TransactionType.INCOME,
        category__business=business, subcategory__business=business,
        category__tax_reports=True, subcategory__tax_enabled=True,
    ).select_related("category", "subcategory__category")
    if enforce_integrity:
        incomes = incomes.filter(category__category_type=Category.CategoryType.INCOME)
    for tx in incomes.iterator(chunk_size=2000):
        if tx.pk in excluded_posting_ids:
            continue
        if tx.subcategory.deduction_rule == SubCategory.DeductionRule.NONDEDUCTIBLE:
            continue
        line = tx.subcategory.schedule_c_line or tx.subcategory.category.schedule_c_line
        # Ledger stores returns as signed income reversals.
        amount = tx.effective_amount
        total += -amount if not enforce_integrity and line == lines.RETURNS_ALLOWANCES else amount
    return total


def build_schedule_c_report(*, business, year, meals_rate=Decimal("0.50"), mode="tax", reconcile_capital=True):
    vehicles = calculate_vehicle_tax(business=business, year=year) if mode == "tax" and business else ()
    ids = {posting.posting_id for result in vehicles for posting in result.postings}
    capital = reconcile_capital_tax(business=business, year=year, vehicle_results=vehicles) if (
        reconcile_capital and mode == "tax" and business
    ) else None
    if capital:
        ids |= capital.excluded_ids
        accepted = {row["source_posting_id"] for row in capital.rows if row["source_posting_id"]}
        for vehicle in vehicles:
            vehicle.review = [
                item for item in vehicle.review
                if item.code != "depreciation_review" or item.posting_id not in accepted
            ]
    lines, total = _expense_buckets(
        business=business, year=year, meals_rate=meals_rate, mode=mode,
        excluded_posting_ids=ids, vehicle_results=vehicles, enforce_integrity=reconcile_capital,
        section179_amount=capital.allowable_amount if capital else Decimal("0.00"),
    )
    revenue = _tax_revenue(business, year, ids, enforce_integrity=reconcile_capital) if mode == "tax" and business else None
    issues = tuple(book_posting_issues(business=business, year=year)) if capital else ()
    return ScheduleCReport(year, lines, total, revenue, vehicles, capital, issues)


def build_schedule_c_lines(*, business, year, meals_rate=Decimal("0.50"), mode="tax"):
    report = build_schedule_c_report(business=business, year=year, meals_rate=meals_rate, mode=mode)
    return report.lines, report.total


def build_legacy_schedule_c_lines(*, business, year):
    """Read-only historical comparison, with the former fuel heuristic."""
    return _expense_buckets(business=business, year=year, legacy_fuel=True, enforce_integrity=False)
