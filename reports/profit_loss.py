from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from django.db.models import BooleanField, Case, DecimalField, F, Sum, Value, When

from ledger.models import Category, Transaction
from ledger.reporting_treatment import RETURNS, book_posting_issues, book_postings, latest_book_reviews


SIGNED_AMOUNT = Case(
    When(is_refund=True, then=-F("amount")),
    default=F("amount"),
    output_field=DecimalField(max_digits=12, decimal_places=2),
)


def _date_bounds(year: int) -> tuple[date, date]:
    return date(year, 1, 1), date(year, 12, 31)


def _years_ending(end_year: int, *, count: int = 3) -> list[int]:
    return list(range(end_year - (count - 1), end_year + 1))


@dataclass(frozen=True)
class PLBreakdownRow:
    sub_cat: str
    sub_cat_slug: str
    amount: Decimal


@dataclass(frozen=True)
class PLCategoryRow:
    category: str
    category_slug: str
    category_type: str
    sort_order: int
    amount: Decimal
    breakdown: list[PLBreakdownRow]


@dataclass(frozen=True)
class ProfitLossSingle:
    year: int
    sales: Decimal
    returns_allowances: Decimal
    net_sales: Decimal
    total_expenses: Decimal
    net_profit: Decimal
    income_rows: list[PLCategoryRow]
    expense_rows: list[PLCategoryRow]
    review_count: int = 0


@dataclass(frozen=True)
class PLYoYRow:
    label: str
    totals: dict[int, Decimal]
    totals_list: list[Decimal]


@dataclass(frozen=True)
class ProfitLossYoY:
    years: list[int]
    sales: PLYoYRow
    returns_allowances: PLYoYRow
    net_sales: PLYoYRow
    total_expenses: PLYoYRow
    net_profit: PLYoYRow
    income_rows: list[PLYoYRow]
    expense_rows: list[PLYoYRow]
    review_by_year: dict[int, int]


def _is_returns_category(*, schedule_c_line: str, slug: str, name: str) -> bool:
    if (schedule_c_line or "") == Category.ScheduleCLine.RETURNS_ALLOWANCES:
        return True
    s = (slug or "").lower()
    n = (name or "").lower()
    return ("returns" in s and "allow" in s) or ("returns" in n and "allow" in n)


def build_profit_loss_single(*, business, year: int, legacy: bool = False) -> ProfitLossSingle:
    """Books (actual) Profit & Loss.

    - Uses signed amounts (refunds reduce totals).
    - Includes only book-visible categories/subcategories.
    - Returns & Allowances are shown under Revenue as a "Less" line.
    """

    date_from, date_to = _date_bounds(year)

    reviews = None
    if legacy:
        base_qs = Transaction.objects.filter(
            business=business, date__range=(date_from, date_to),
            subcategory__book_enabled=True, category__book_reports=True,
        ).annotate(book_side=F("category__category_type"), explicit_return=Value(False))
    else:
        reviews = latest_book_reviews(business=business, date_from=date_from, date_to=date_to)
        base_qs = book_postings(business=business, date_from=date_from, date_to=date_to, reviews=reviews)
        base_qs = base_qs.annotate(explicit_return=Case(
            When(RETURNS, then=Value(True)), default=Value(False), output_field=BooleanField(),
        ))

    grouped = (
        base_qs.values(
            "category_id",
            "category__name",
            "category__slug",
            "book_side",
            "explicit_return",
            "category__sort_order",
            "category__schedule_c_line",
            "subcategory__name",
            "subcategory__slug",
        )
        .annotate(total=Sum(SIGNED_AMOUNT))
        .order_by()
    )

    income_map: dict[int, dict[str, object]] = {}
    expense_map: dict[int, dict[str, object]] = {}

    sales_total = Decimal("0.00")
    returns_total = Decimal("0.00")

    for row in grouped.iterator(chunk_size=2000):
        total: Decimal = row.get("total") or Decimal("0.00")
        if total == 0:
            continue

        cat_id = int(row["category_id"])
        cat_name = str(row.get("category__name") or "")
        cat_slug = str(row.get("category__slug") or "")
        cat_type = str(row["book_side"])
        sort_order = int(row.get("category__sort_order") or 0)
        sched = str(row.get("category__schedule_c_line") or "")

        sub_name = str(row.get("subcategory__name") or "")
        sub_slug = str(row.get("subcategory__slug") or "")

        is_returns = _is_returns_category(schedule_c_line=sched, slug=cat_slug, name=cat_name) if legacy else row["explicit_return"]

        target = income_map if cat_type == Category.CategoryType.INCOME else expense_map
        cat_entry = target.get(cat_id)
        if cat_entry is None:
            target[cat_id] = {
                "name": cat_name,
                "slug": cat_slug,
                "type": cat_type,
                "sort_order": sort_order,
                "total": Decimal("0.00"),
                "breakdown": [],
            }
            cat_entry = target[cat_id]

        cat_entry["total"] = (cat_entry["total"] or Decimal("0.00")) + total
        cat_entry["breakdown"].append(PLBreakdownRow(sub_cat=sub_name, sub_cat_slug=sub_slug, amount=total))

        if cat_type == Category.CategoryType.INCOME:
            if is_returns:
                returns_total += abs(total) if legacy else -total
            else:
                sales_total += total

    def _rows(m: dict[int, dict[str, object]]) -> list[PLCategoryRow]:
        rows: list[PLCategoryRow] = []
        for _cid, data in sorted(
            m.items(),
            key=lambda it: (int(it[1].get("sort_order") or 0), str(it[1].get("name") or "").lower()),
        ):
            breakdown = list(data.get("breakdown") or [])
            breakdown.sort(key=lambda r: (r.sub_cat or "").lower())
            rows.append(
                PLCategoryRow(
                    category=str(data.get("name") or ""),
                    category_slug=str(data.get("slug") or ""),
                    category_type=str(data.get("type") or ""),
                    sort_order=int(data.get("sort_order") or 0),
                    amount=(data.get("total") or Decimal("0.00")),
                    breakdown=breakdown,
                )
            )
        return rows

    income_rows = _rows(income_map)
    expense_rows = _rows(expense_map)

    net_sales = sales_total - returns_total
    total_expenses = sum((r.amount for r in expense_rows), Decimal("0.00"))
    net_profit = net_sales - total_expenses

    return ProfitLossSingle(
        year=year,
        sales=sales_total,
        returns_allowances=returns_total,
        net_sales=net_sales,
        total_expenses=total_expenses,
        net_profit=net_profit,
        income_rows=income_rows,
        expense_rows=expense_rows,
        review_count=0 if legacy else sum(1 for _ in book_posting_issues(business=business, year=year, reviews=reviews)),
    )


def build_profit_loss_yoy(*, business, ending_year: int, years: int = 3) -> ProfitLossYoY:
    yrs = _years_ending(ending_year, count=years)

    annual = {year: build_profit_loss_single(business=business, year=year) for year in yrs}
    zero = Decimal("0.00")

    def row(label, values):
        return PLYoYRow(label, values, [values.get(year, zero) for year in yrs])

    def breakdown(field):
        totals = {}
        for year, report in annual.items():
            for item in getattr(report, field):
                amounts = totals.setdefault(item.category, {yr: zero for yr in yrs})
                amounts[year] += item.amount
        return [row(label, values) for label, values in sorted(totals.items(), key=lambda item: item[0].casefold())]

    return ProfitLossYoY(
        years=yrs,
        sales=row("Sales", {y: report.sales for y, report in annual.items()}),
        returns_allowances=row("Less: Returns & Allowances", {y: report.returns_allowances for y, report in annual.items()}),
        net_sales=row("Net Sales", {y: report.net_sales for y, report in annual.items()}),
        total_expenses=row("Total Expenses", {y: report.total_expenses for y, report in annual.items()}),
        net_profit=row("Net Profit", {y: report.net_profit for y, report in annual.items()}),
        income_rows=breakdown("income_rows"), expense_rows=breakdown("expense_rows"),
        review_by_year={y: report.review_count for y, report in annual.items() if report.review_count},
    )
